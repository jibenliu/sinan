"""Stage 9A adapter developer package conformance tests.

Checks the strict capability manifest contract, the built-in Codex/Claude
declarations, the stdlib validator CLI, and the test-only reference adapter.
These are contract/conformance tests: they make no model, network or vendor
CLI calls and never change production ``--harness`` choices.
"""

from __future__ import annotations

import contextlib
import copy
import importlib
import inspect
import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from jsonschema import Draft202012Validator, FormatChecker

from node.adapters import capabilities as cap
from node.adapters.claude.harness import ClaudeCliHarnessAdapter
from node.adapters.codex.harness import CodexHarnessAdapter
from node.adapters.reference import (
    MinimalReferenceHarnessAdapter,
    ReferenceHarnessAdapter,
)
from node.core.application.guard import (
    GuardUnsupportedError,
    PathRule,
    WritePolicy,
    validate_guard_profile,
)
from node.core.ports.harness import (
    STEER_APPLIED,
    STEER_ERROR,
    STEER_STALE,
    STEER_UNSUPPORTED,
    HarnessGuardProfile,
    harness_has_active_turn,
    harness_supports_native_cancel,
    harness_supports_native_steer,
    interrupt_harness_turn,
    steer_harness_turn,
)
from node.runner import _build_harness, build_parser

ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = ROOT / "contracts/harness/v1/capability-manifest.schema.json"
CODEX_PATH = ROOT / "node/adapters/codex/capability.json"
CLAUDE_PATH = ROOT / "node/adapters/claude/capability.json"
REFERENCE_PATH = ROOT / "node/adapters/reference/capability.json"


def _load_all():
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return (
        schema,
        json.loads(CODEX_PATH.read_text(encoding="utf-8")),
        json.loads(CLAUDE_PATH.read_text(encoding="utf-8")),
        json.loads(REFERENCE_PATH.read_text(encoding="utf-8")),
    )


def _schema_errors(schema, manifest):
    return [
        f"{'/'.join(str(part) for part in error.absolute_path) or '$'}: "
        f"{error.message}"
        for error in Draft202012Validator(
            schema, format_checker=FormatChecker()
        ).iter_errors(manifest)
    ]


def _run_main(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cap.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def _ref_exists(ref):
    path = ref.split("#", 1)[0].split("::", 1)[0]
    return (ROOT / path).exists()


def _wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


class CapabilityManifestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema, cls.codex, cls.claude, cls.reference = _load_all()

    def test_manifest_schema_is_valid_draft_2020_12(self):
        Draft202012Validator.check_schema(self.schema)
        self.assertEqual(
            self.schema["$id"],
            "https://agentconsistency.local/contracts/harness/v1/"
            "capability-manifest.schema.json",
        )
        self.assertFalse(self.schema["additionalProperties"])
        self.assertEqual(
            set(self.schema["properties"]["capabilities"]["required"]),
            set(cap.CAPABILITY_KEYS),
        )

    def test_builtin_manifests_validate_with_schema_and_stdlib(self):
        schema_validator = Draft202012Validator(self.schema)
        for label, manifest in (
            ("codex", self.codex),
            ("claude", self.claude),
        ):
            with self.subTest(label=label):
                self.assertEqual(list(schema_validator.iter_errors(manifest)), [])
                self.assertEqual(cap.validate_manifest(manifest), [])
                # Round-trip from disk through the public loader.
                path = CODEX_PATH if label == "codex" else CLAUDE_PATH
                loaded = cap.load_manifest(path)
                self.assertEqual(loaded, manifest)
                self.assertEqual(cap.validate_manifest_file(path)[1], [])
        self.assertEqual(cap.validate_manifest(self.reference), [])
        self.assertEqual(
            list(schema_validator.iter_errors(self.reference)), []
        )

    def test_builtin_capabilities_match_approved_matrix(self):
        expected_codex = {
            "steer": "native",
            "cancel": "native",
            "writeBoundary": "native-sandbox",
            "hooks": False,
            "nativeApproval": "fail-closed-deny",
            "resume": "durable",
            "toolEvents": False,
            "streaming": False,
            "usage": False,
        }
        expected_claude = {
            "steer": "unsupported",
            "cancel": "native",
            "writeBoundary": "guard-only",
            "hooks": False,
            "nativeApproval": "none",
            "resume": "none",
            "toolEvents": False,
            "streaming": False,
            "usage": False,
        }
        self.assertEqual(self.codex["capabilities"], expected_codex)
        self.assertEqual(self.claude["capabilities"], expected_claude)
        self.assertEqual(self.codex["harness"], "codex")
        self.assertEqual(self.claude["harness"], "claude")
        self.assertEqual(
            self.codex["adapter"]["entrypoint"],
            "node.adapters.codex.harness:CodexHarnessAdapter",
        )
        self.assertEqual(
            self.claude["adapter"]["entrypoint"],
            "node.adapters.claude.harness:ClaudeCliHarnessAdapter",
        )
        self.assertEqual(self.codex["evidence"]["reviewedAt"], "2026-12-25")
        self.assertEqual(self.claude["evidence"]["reviewedAt"], "2026-12-25")

    def test_builtin_provenance_stays_honest(self):
        codex_cancel = self.codex["evidence"]["capabilities"]["cancel"]
        claude_cancel = self.claude["evidence"]["capabilities"]["cancel"]
        self.assertIn("U", codex_cancel["provenance"])
        self.assertIn("U", claude_cancel["provenance"])
        self.assertIn("R", codex_cancel["provenance"])
        self.assertIn("R", claude_cancel["provenance"])
        self.assertIn("E", codex_cancel["provenance"])
        self.assertIn("E", claude_cancel["provenance"])
        self.assertTrue(
            any(
                ref == "docs/adapters.md#deployed-cancellation"
                for ref in codex_cancel["refs"]
            ),
            "Codex cancel evidence must link the deployed host-node P4 E2E",
        )
        self.assertIn(
            "2.1.358",
            {item["version"] for item in self.claude["testedVersions"]},
            "Claude 2.1.358 real-cancel probe must be a tested version",
        )
        for entry in (codex_cancel, claude_cancel):
            self.assertIn("real", entry["note"].lower())
            self.assertTrue(entry["note"].strip())
        # Claude steer is unsupported; its evidence is the recorded real probe.
        claude_steer = self.claude["evidence"]["capabilities"]["steer"]
        self.assertIn("R", claude_steer["provenance"])
        self.assertIn("UNSUPPORTED", claude_steer["note"])
        self.assertIn("queued", claude_steer["note"])
        # Absent capabilities stay false in both built-ins (matrix 30).
        for manifest in (self.codex, self.claude):
            caps = manifest["capabilities"]
            for key in ("hooks", "toolEvents", "streaming", "usage"):
                self.assertIs(caps[key], False, f"{manifest['harness']}.{key}")
            self.assertTrue(manifest["limitations"])
        self.assertTrue(
            any(
                "in-flight cancellation" in item.lower()
                and "end-to-end" in item.lower()
                and "not verified" in item.lower()
                for item in self.codex["limitations"]
            ),
            "Codex limitations must scope real cancel to client+adapter "
            "and leave the end-to-end P4 flow unverified",
        )
        self.assertTrue(
            any(
                "in-flight cancellation" in item.lower()
                and "end-to-end" in item.lower()
                and "not verified" in item.lower()
                for item in self.claude["limitations"]
            ),
            "Claude limitations must scope real cancel to client+adapter "
            "and leave the end-to-end P4 flow unverified",
        )

    def test_all_builtin_and_reference_refs_point_to_existing_files(self):
        for label, manifest in (
            ("codex", self.codex),
            ("claude", self.claude),
            ("reference", self.reference),
        ):
            with self.subTest(label=label):
                self.assertTrue(_ref_exists(manifest["evidence"]["matrix"]))
                for key, entry in manifest["evidence"]["capabilities"].items():
                    for ref in entry["refs"]:
                        self.assertTrue(
                            _ref_exists(ref),
                            f"{label}.{key}: missing evidence ref {ref}",
                        )
                for item in manifest["testedVersions"]:
                    self.assertTrue(
                        _ref_exists(item["evidence"]),
                        f"{label}: missing testedVersions evidence "
                        f"{item['evidence']}",
                    )
                for item in manifest["platforms"]:
                    if "evidence" in item:
                        self.assertTrue(
                            _ref_exists(item["evidence"]),
                            f"{label}: missing platform evidence "
                            f"{item['evidence']}",
                        )
                # Every capability has a note, and U entries state the gap.
                self.assertEqual(
                    set(manifest["evidence"]["capabilities"]),
                    set(manifest["capabilities"]),
                )
                for key, entry in manifest["evidence"]["capabilities"].items():
                    self.assertTrue(entry["note"].strip(), f"{label}.{key}")
                    if "U" in entry["provenance"]:
                        self.assertIn("U", entry["note"], f"{label}.{key}")

    def test_reference_manifest_is_explicitly_test_only(self):
        manifest = self.reference
        self.assertEqual(manifest["harness"], "reference")
        self.assertEqual(manifest["adapter"]["packaging"], "in-tree")
        self.assertEqual(
            manifest["adapter"]["entrypoint"],
            "node.adapters.reference.harness:ReferenceHarnessAdapter",
        )
        self.assertEqual(manifest["capabilities"]["writeBoundary"], "none")
        self.assertEqual(manifest["capabilities"]["steer"], "native")
        self.assertEqual(manifest["capabilities"]["cancel"], "native")
        for key in ("hooks", "toolEvents", "streaming", "usage"):
            self.assertIs(manifest["capabilities"][key], False)
        joined = " ".join(manifest["limitations"]).lower()
        self.assertIn("test-only", joined)
        self.assertIn("not selectable", joined)
        self.assertIn("simulated", joined)
        self.assertIn("no model", joined)
        self.assertEqual(manifest["platforms"][0]["os"], "any")

    def test_schema_and_enum_negative_cases_are_rejected(self):
        base = self.codex

        def mutate(fn):
            value = copy.deepcopy(base)
            fn(value)
            return value

        cases = {
            "missing capability key": mutate(
                lambda m: m["capabilities"].pop("usage")
            ),
            "unknown capability key": mutate(
                lambda m: m["capabilities"].__setitem__("telepathy", True)
            ),
            "bad steer enum": mutate(
                lambda m: m["capabilities"].__setitem__("steer", "maybe")
            ),
            "bad cancel enum": mutate(
                lambda m: m["capabilities"].__setitem__("cancel", "sigkill")
            ),
            "bad writeBoundary enum": mutate(
                lambda m: m["capabilities"].__setitem__(
                    "writeBoundary", "bubblewrap"
                )
            ),
            "bad nativeApproval enum": mutate(
                lambda m: m["capabilities"].__setitem__(
                    "nativeApproval", "approve-all"
                )
            ),
            "bad resume enum": mutate(
                lambda m: m["capabilities"].__setitem__("resume", "maybe")
            ),
            "non-boolean hooks": mutate(
                lambda m: m["capabilities"].__setitem__("hooks", "none")
            ),
            "bad schemaVersion": mutate(
                lambda m: m.__setitem__("schemaVersion", "2")
            ),
            "missing top-level evidence": mutate(
                lambda m: m.pop("evidence")
            ),
            "unknown top-level property": mutate(
                lambda m: m.__setitem__("defaultHarness", "codex")
            ),
            "empty testedVersions": mutate(
                lambda m: m.__setitem__("testedVersions", [])
            ),
            "empty platforms": mutate(
                lambda m: m.__setitem__("platforms", [])
            ),
            "empty limitations": mutate(
                lambda m: m.__setitem__("limitations", [])
            ),
            "bad entrypoint": mutate(
                lambda m: m["adapter"].__setitem__("entrypoint", "not-an-entrypoint")
            ),
            "bad adapter version": mutate(
                lambda m: m["adapter"].__setitem__("version", "v1")
            ),
            "bad reviewedAt date": mutate(
                lambda m: m["evidence"].__setitem__("reviewedAt", "2026/12/25")
            ),
            "impossible reviewedAt date": mutate(
                lambda m: m["evidence"].__setitem__("reviewedAt", "2026-13-99")
            ),
            "duplicate provenance tag": mutate(
                lambda m: m["evidence"]["capabilities"]["steer"].__setitem__(
                    "provenance", ["C", "C"]
                )
            ),
            "unknown provenance tag": mutate(
                lambda m: m["evidence"]["capabilities"]["steer"].__setitem__(
                    "provenance", ["C", "X"]
                )
            ),
            "empty refs": mutate(
                lambda m: m["evidence"]["capabilities"]["steer"].__setitem__(
                    "refs", []
                )
            ),
            "empty evidence note": mutate(
                lambda m: m["evidence"]["capabilities"]["steer"].__setitem__(
                    "note", ""
                )
            ),
            "missing provenance for capability": mutate(
                lambda m: m["evidence"]["capabilities"].pop("usage")
            ),
            "extra provenance capability": mutate(
                lambda m: m["evidence"]["capabilities"].__setitem__(
                    "telepathy",
                    {"provenance": ["C"], "refs": ["node/README.md"],
                     "note": "x"},
                )
            ),
        }
        for label, manifest in cases.items():
            with self.subTest(case=label):
                errors = cap.validate_manifest(manifest)
                self.assertTrue(errors, f"{label}: stdlib validator accepted")
                schema_errors = _schema_errors(self.schema, manifest)
                self.assertTrue(
                    schema_errors, f"{label}: jsonschema accepted"
                )

    def test_provenance_honesty_is_enforced(self):
        for label, mutate in {
            "U without note": lambda m: m["evidence"]["capabilities"][
                "cancel"
            ].__setitem__("note", ""),
            "U without limitations": lambda m: m.__setitem__("limitations", []),
            "R without refs": lambda m: m["evidence"]["capabilities"][
                "steer"
            ].__setitem__("refs", []),
            "hooks true without real evidence": lambda m: m["capabilities"].__setitem__(
                "hooks", True
            ),
            "toolEvents true without real evidence": lambda m: m["capabilities"].__setitem__(
                "toolEvents", True
            ),
        }.items():
            with self.subTest(case=label):
                manifest = copy.deepcopy(self.codex)
                mutate(manifest)
                errors = cap.validate_manifest(manifest)
                self.assertTrue(errors, f"{label}: accepted")
                joined = " ".join(errors).lower()
                self.assertTrue(
                    "cancel" in joined
                    or "limitations" in joined
                    or "refs" in joined
                    or "hooks" in joined
                    or "toolevents" in joined,
                    f"{label}: unclear errors {errors}",
                )

    def test_cli_check_json_and_negative_manifest(self):
        code, out, err = _run_main(["--check"])
        self.assertEqual(code, 0, out + err)
        self.assertIn("capability manifests: 2 checked, 2 valid", out)
        self.assertIn("[ok] codex", out)
        self.assertIn("[ok] claude", out)
        self.assertNotIn("reference", out)
        self.assertEqual(err, "")

        code, out, err = _run_main(["--json"])
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertTrue(report["ok"])
        self.assertEqual(report["summary"], {"checked": 2, "valid": 2, "invalid": 0})
        self.assertEqual(
            [item["harness"] for item in report["manifests"]],
            ["codex", "claude"],
        )
        self.assertEqual(
            report["manifests"][0]["capabilities"]["steer"], "native"
        )
        self.assertEqual(
            report["manifests"][1]["capabilities"]["steer"], "unsupported"
        )

        code, out, err = _run_main(
            ["--check", "--manifest", str(REFERENCE_PATH)]
        )
        self.assertEqual(code, 0, out + err)
        self.assertIn("3 checked, 3 valid", out)
        self.assertIn("[ok] reference", out)

        bad = copy.deepcopy(self.codex)
        bad["capabilities"]["steer"] = "maybe"
        with tempfile.TemporaryDirectory() as temporary:
            bad_path = Path(temporary) / "bad-capability.json"
            bad_path.write_text(json.dumps(bad), encoding="utf-8")
            code, out, err = _run_main(
                ["--check", "--manifest", str(bad_path)]
            )
            self.assertEqual(code, 1, out + err)
            self.assertIn("[fail]", out)
            self.assertIn("steer", out)
            code, out, err = _run_main(
                ["--json", "--manifest", str(bad_path)]
            )
            self.assertEqual(code, 1)
            report = json.loads(out)
            self.assertFalse(report["ok"])
            self.assertEqual(report["summary"]["invalid"], 1)
            self.assertTrue(
                any(item["path"].endswith("bad-capability.json")
                    for item in report["manifests"] if not item["valid"])
            )

    def test_cli_rejects_missing_and_malformed_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            bad_json = Path(temporary) / "broken.json"
            bad_json.write_text("{not-json", encoding="utf-8")
            missing = Path(temporary) / "absent.json"
            for label, path in (("malformed", bad_json), ("missing", missing)):
                with self.subTest(label=label):
                    code, out, _err = _run_main(
                        ["--check", "--manifest", str(path)]
                    )
                    self.assertEqual(code, 1, out)
                    self.assertIn("[fail]", out)
                    code, out, _err = _run_main(
                        ["--json", "--manifest", str(path)]
                    )
                    self.assertEqual(code, 1)
                    report = json.loads(out)
                    self.assertFalse(report["ok"])
                    invalid = [
                        item for item in report["manifests"] if not item["valid"]
                    ]
                    self.assertEqual(len(invalid), 1)
                    self.assertTrue(invalid[0]["errors"])

    def test_empty_and_non_object_manifest_rejected(self):
        self.assertTrue(cap.validate_manifest([]))
        self.assertTrue(cap.validate_manifest("not an object"))
        self.assertTrue(cap.validate_manifest({}))


class CapabilityConsistencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.codex = json.loads(CODEX_PATH.read_text(encoding="utf-8"))
        cls.claude = json.loads(CLAUDE_PATH.read_text(encoding="utf-8"))
        cls.reference = json.loads(REFERENCE_PATH.read_text(encoding="utf-8"))
        cls.schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))

    @staticmethod
    def _resolve_entrypoint(manifest):
        module_name, class_name = manifest["adapter"]["entrypoint"].split(":")
        module = importlib.import_module(module_name)
        return getattr(module, class_name)

    @staticmethod
    def _instance(manifest):
        cls = CapabilityConsistencyTests._resolve_entrypoint(manifest)
        if manifest["harness"] == "codex":
            # The constructor only stores the client; capability/guard methods
            # do not call it. No process or model is started.
            return cls(SimpleNamespace())
        if manifest["harness"] == "claude":
            return cls(permission_mode="acceptEdits")
        return cls(hold_seconds=0.0)

    def test_entrypoints_resolve_and_declared_methods_match(self):
        for label, manifest in (
            ("codex", self.codex),
            ("claude", self.claude),
            ("reference", self.reference),
        ):
            with self.subTest(harness=label):
                cls = self._resolve_entrypoint(manifest)
                self.assertIsInstance(cls, type)
                self.assertTrue(callable(getattr(cls, "execute", None)))
                self.assertTrue(callable(getattr(cls, "guard_profile", None)))
                instance = self._instance(manifest)
                caps = manifest["capabilities"]
                steer_native = caps["steer"] == "native"
                self.assertEqual(
                    harness_supports_native_steer(instance), steer_native
                )
                self.assertEqual(
                    callable(getattr(instance, "steer_current_turn", None)),
                    steer_native,
                )
                if steer_native:
                    self.assertIn("active_turn_info", dir(instance))
                cancel_native = caps["cancel"] == "native"
                self.assertEqual(
                    harness_supports_native_cancel(instance), cancel_native
                )
                self.assertEqual(
                    callable(getattr(instance, "interrupt_current_turn", None)),
                    cancel_native,
                )
                # Durable resume is represented by the thread_store hook.
                parameters = inspect.signature(cls.__init__).parameters
                self.assertEqual(
                    "thread_store" in parameters, caps["resume"] == "durable"
                )
                # Manifest writeBoundary matches the declared guard mode.
                profile = instance.guard_profile()
                self.assertTrue(profile.supported)
                self.assertEqual(profile.harness, manifest["harness"])
                if caps["writeBoundary"] == "native-sandbox":
                    self.assertEqual(profile.write_mode, "workspace-write")
                    self.assertTrue(profile.write_capable)
                elif caps["writeBoundary"] == "guard-only":
                    self.assertEqual(profile.write_mode, "acceptEdits")
                    self.assertTrue(profile.write_capable)
                else:
                    self.assertFalse(profile.write_capable)
                # No built-in/reference manifest claims a capability it lacks.
                for key in ("hooks", "toolEvents", "streaming", "usage"):
                    self.assertIs(caps[key], False, f"{label}.{key}")

    def test_claude_steer_is_explicitly_unsupported(self):
        adapter = ClaudeCliHarnessAdapter(permission_mode="acceptEdits")
        self.assertFalse(adapter.supports_native_steer())
        self.assertFalse(harness_supports_native_steer(adapter))
        self.assertFalse(callable(getattr(adapter, "steer_current_turn", None)))
        result = steer_harness_turn(adapter, "focus on the boundary test only")
        self.assertEqual(result.status, STEER_UNSUPPORTED)
        self.assertNotEqual(result.status, STEER_APPLIED)
        self.assertIn("not supported", result.reason or "")
        self.assertEqual(self.claude["capabilities"]["steer"], "unsupported")

    def test_reference_adapter_is_deterministic_and_read_only(self):
        adapter = ReferenceHarnessAdapter(hold_seconds=0.0)
        profile = adapter.guard_profile()
        self.assertTrue(profile.supported)
        self.assertEqual(profile.harness, "reference")
        self.assertFalse(profile.write_capable)
        self.assertEqual(profile.write_mode, "reference-read-only")
        self.assertNotIn(profile.write_mode.lower(), {
            "danger-full-access", "bypasspermissions", "bypass", "unrestricted",
        })
        # Read-only policy: the profile is valid. Managed-write goals must fail
        # closed because the reference cannot write.
        validate_guard_profile(profile, WritePolicy())
        with self.assertRaises(GuardUnsupportedError) as caught:
            validate_guard_profile(
                profile, WritePolicy(allowed=(PathRule("web/index.html"),))
            )
        self.assertIn("cannot perform managed writes", str(caught.exception))
        # The adapter never writes or calls a model; execute is deterministic.
        result = adapter.execute(
            command={"kind": "START_RUN"},
            claim={"runId": "run-ref"},
            workspace=None,
            prompt="P0 prompt text",
        )
        self.assertEqual(result.status, "APPLIED")
        self.assertTrue((result.native_ref or "").startswith("reference"))
        self.assertEqual(adapter.last_prompt, "P0 prompt text")
        self.assertIn("no model call", result.reason or "")
        self.assertEqual(len(adapter.executions), 1)
        # A direct CANCEL_RUN is not a turn; unknown commands are UNKNOWN.
        direct = adapter.execute(
            command={"kind": "CANCEL_RUN"},
            claim={"runId": "run-ref"},
            workspace=None,
        )
        self.assertEqual(direct.status, "UNKNOWN")
        unknown = adapter.execute(
            command={"kind": "TELEPORT"}, claim={"runId": "run-ref"}, workspace=None
        )
        self.assertEqual(unknown.status, "UNKNOWN")
        no_claim = adapter.execute(
            command={"kind": "START_RUN"}, claim={}, workspace=None
        )
        self.assertEqual(no_claim.status, "UNKNOWN")

    def test_guard_profile_fail_closed_for_unsafe_or_unsupported_profiles(self):
        for profile in (
            HarnessGuardProfile(
                harness="reference",
                write_mode="danger-full-access",
                write_capable=True,
                supported=True,
            ),
            HarnessGuardProfile(
                harness="reference",
                write_mode="reference-read-only",
                write_capable=False,
                supported=False,
                reason="no boundary declared",
            ),
            HarnessGuardProfile(
                harness="codex",
                write_mode="danger-full-access",
                write_capable=True,
                supported=True,
            ),
        ):
            with self.subTest(profile=profile):
                with self.assertRaises(GuardUnsupportedError):
                    validate_guard_profile(profile, WritePolicy())
        # A valid read-only reference profile only passes for a read-only goal.
        valid = ReferenceHarnessAdapter().guard_profile()
        validate_guard_profile(valid, WritePolicy())
        with self.assertRaises(GuardUnsupportedError):
            validate_guard_profile(
                valid, WritePolicy(allowed=(PathRule("src/app.py"),))
            )

    def test_reference_native_cancel_never_false_applied(self):
        adapter = ReferenceHarnessAdapter(hold_seconds=5.0)
        result_holder = {}
        thread = threading.Thread(
            target=lambda: result_holder.setdefault(
                "result",
                adapter.execute(
                    command={"kind": "START_RUN"},
                    claim={"runId": "run-cancel"},
                    workspace=None,
                    prompt="hold this reference turn",
                ),
            ),
            daemon=True,
        )
        thread.start()
        try:
            self.assertTrue(
                _wait_for(adapter.has_active_turn),
                "reference turn did not become active",
            )
            info = adapter.active_turn_info()
            self.assertIsNotNone(info)
            self.assertIn("reference-turn-", info.turn_id)
            self.assertTrue(harness_has_active_turn(adapter))
            self.assertTrue(adapter.interrupt_current_turn())
            thread.join(3.0)
            self.assertFalse(thread.is_alive(), "reference turn did not wake")
            result = result_holder["result"]
            self.assertEqual(result.status, "REJECTED")
            self.assertNotEqual(result.status, "APPLIED")
            self.assertIn("interrupted", result.reason or "")
            self.assertEqual(result.native_ref, info.turn_id)
        finally:
            if thread.is_alive():
                adapter.interrupt_current_turn()
                thread.join(3.0)
        self.assertIsNone(adapter.active_turn_info())
        self.assertFalse(adapter.has_active_turn())
        self.assertFalse(adapter.interrupt_current_turn())
        self.assertFalse(interrupt_harness_turn(adapter))

    def test_reference_native_steer_only_active_turn_and_stale_otherwise(self):
        adapter = ReferenceHarnessAdapter(hold_seconds=5.0)
        # Before any turn: never APPLIED and nothing queued for later.
        before = steer_harness_turn(adapter, "focus only on the active turn")
        self.assertEqual(before.status, STEER_STALE)
        self.assertNotEqual(before.status, STEER_APPLIED)
        result_holder = {}
        thread = threading.Thread(
            target=lambda: result_holder.setdefault(
                "result",
                adapter.execute(
                    command={"kind": "CORRECT"},
                    claim={"runId": "run-steer"},
                    workspace=None,
                    prompt="reference active turn",
                ),
            ),
            daemon=True,
        )
        thread.start()
        try:
            self.assertTrue(_wait_for(adapter.has_active_turn))
            info = adapter.active_turn_info()
            delivered = steer_harness_turn(
                adapter, "focus only on the active turn"
            )
            self.assertEqual(delivered.status, STEER_APPLIED)
            self.assertEqual(delivered.turn_id, info.turn_id)
            empty = adapter.steer_current_turn("   ")
            self.assertEqual(empty.status, STEER_ERROR)
            self.assertNotEqual(empty.status, STEER_APPLIED)
            self.assertTrue(adapter.interrupt_current_turn())
            thread.join(3.0)
            self.assertEqual(result_holder["result"].status, "REJECTED")
        finally:
            if thread.is_alive():
                adapter.interrupt_current_turn()
                thread.join(3.0)
        after = steer_harness_turn(adapter, "late steer must not be queued")
        self.assertEqual(after.status, STEER_STALE)
        self.assertNotEqual(after.status, STEER_APPLIED)

    def test_minimal_reference_uses_degraded_unsupported_paths(self):
        adapter = MinimalReferenceHarnessAdapter()
        self.assertFalse(harness_supports_native_steer(adapter))
        self.assertFalse(harness_supports_native_cancel(adapter))
        self.assertFalse(callable(getattr(adapter, "steer_current_turn", None)))
        self.assertFalse(
            callable(getattr(adapter, "interrupt_current_turn", None))
        )
        self.assertIsNone(harness_has_active_turn(adapter))
        self.assertFalse(interrupt_harness_turn(adapter))
        result = steer_harness_turn(adapter, "focus")
        self.assertEqual(result.status, STEER_UNSUPPORTED)
        self.assertNotEqual(result.status, STEER_APPLIED)
        # The minimal reference still returns a truthful terminal result; a
        # direct CANCEL_RUN is not a turn.
        started = adapter.execute(
            command={"kind": "START_RUN"},
            claim={"runId": "run-min"},
            workspace=None,
            prompt="minimal reference prompt",
        )
        self.assertEqual(started.status, "APPLIED")
        self.assertIn("no model call", started.reason or "")
        cancelled = adapter.execute(
            command={"kind": "CANCEL_RUN"},
            claim={"runId": "run-min"},
            workspace=None,
        )
        self.assertEqual(cancelled.status, "UNKNOWN")

    def test_reference_adapter_is_not_a_production_harness_choice(self):
        parser = build_parser()
        action = next(
            item for item in parser._actions if item.dest == "harness"
        )
        self.assertEqual(list(action.choices), ["codex", "claude"])
        self.assertTrue(action.required)
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as caught:
                parser.parse_args(
                    [
                        "--source",
                        "repo",
                        "--assertion-pack",
                        "pack.json",
                        "--harness",
                        "reference",
                    ]
                )
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("invalid choice", stderr.getvalue())
        with self.assertRaises(ValueError) as raised:
            _build_harness(SimpleNamespace(harness="reference"), None, None)
        self.assertIn("unsupported or missing harness", str(raised.exception))
        builtin_harnesses = [
            json.loads(path.read_text(encoding="utf-8"))["harness"]
            for path in cap.BUILTIN_MANIFESTS
        ]
        self.assertEqual(builtin_harnesses, ["codex", "claude"])
        self.assertNotIn(REFERENCE_PATH, cap.BUILTIN_MANIFESTS)


if __name__ == "__main__":
    unittest.main()
