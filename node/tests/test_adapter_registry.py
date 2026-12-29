"""Stage 12A Adapter Registry v0 tests.

Covers the explicit manifest registry, factory/entrypoint contract, fail-closed
negatives, CLI list/check/json, and the minimal runner integration. No real
model, network, subprocess or production service is started.
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from node.adapters import registry as registry_module
from node.adapters.claude import ClaudeCliHarnessAdapter
from node.adapters.codex import CodexHarnessAdapter
from node.adapters.registry import (
    CONTEXT_KEYS,
    AdapterRegistry,
    RegistryError,
    manifest_paths_from_cli,
    manifest_paths_from_env,
)
from node.adapters.reference import ReferenceHarnessAdapter
from node.core.ports.harness import HarnessGuardProfile
from node import runner as runner_module
from node.runner import _build_harness, build_parser
from node.tests import registry_factories as factories

ROOT = Path(__file__).resolve().parents[2]
REFERENCE_MANIFEST = ROOT / "node/adapters/reference/capability.json"
CODEX_MANIFEST = ROOT / "node/adapters/codex/capability.json"
CLAUDE_MANIFEST = ROOT / "node/adapters/claude/capability.json"
RECORDING = "node.tests.registry_factories:recording_factory"
EXPLODING = "node.tests.registry_factories:exploding_factory"
WRONG_PORT = "node.tests.registry_factories:wrong_port_factory"
WRONG_GUARD = "node.tests.registry_factories:wrong_guard_factory"
UNSUPPORTED_STEER = "node.tests.registry_factories:unsupported_steer_factory"


def _runner_args(harness: str, tmp: Path) -> SimpleNamespace:
    return SimpleNamespace(
        harness=harness,
        workspace_root=str(tmp),
        model=None,
        codex_approval_policy="never",
        codex_sandbox="workspace-write",
        turn_timeout=30.0,
        claude_permission_mode="plan",
    )


class AdapterRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._saved_env = os.environ.pop("AC_HARNESS_MANIFESTS", None)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.tmp = Path(self.temp.name)

    def tearDown(self) -> None:
        os.environ.pop("AC_HARNESS_MANIFESTS", None)
        if self._saved_env is not None:
            os.environ["AC_HARNESS_MANIFESTS"] = self._saved_env

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _manifest(
        self,
        name: str,
        *,
        source: Path = REFERENCE_MANIFEST,
        entrypoint: str | None = None,
        mutate=None,
    ) -> Path:
        data = json.loads(source.read_text(encoding="utf-8"))
        if entrypoint is not None:
            data["adapter"]["entrypoint"] = entrypoint
        if mutate is not None:
            mutate(data)
        path = self.tmp / f"{name}.json"
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return path

    def _runner_argv(self, harness: str = "reference") -> list[str]:
        return [
            "--source",
            str(self.tmp),
            "--assertion-pack",
            "pack.json",
            "--harness",
            harness,
        ]

    # ------------------------------------------------------------------
    # default registry / CLI
    # ------------------------------------------------------------------
    def test_default_registry_is_builtins_only_and_cli_list_json(self):
        registry = AdapterRegistry.load()
        self.assertEqual(registry.harnesses, ("codex", "claude"))
        self.assertEqual(registry.external_harnesses, ())
        self.assertNotIn("reference", registry.harnesses)
        code, report, text = registry_module.run(["--list", "--json"])
        self.assertEqual(code, 0, text)
        self.assertTrue(report["ok"])
        self.assertEqual(report["externalHarnesses"], [])
        self.assertEqual(
            [item["harness"] for item in report["entries"]],
            ["codex", "claude"],
        )
        self.assertTrue(
            all(item["source"] == "builtin" for item in report["entries"])
        )
        self.assertNotIn("reference", text)
        self.assertIn("source", report["entries"][0])
        self.assertEqual(
            report["entries"][0]["capabilities"]["steer"], "native"
        )

    def test_default_check_ok_and_builtins_not_dry_instantiated(self):
        code, report, text = registry_module.run(["--check", "--json"])
        self.assertEqual(code, 0, text)
        self.assertTrue(report["ok"])
        self.assertEqual(report["check"]["summary"]["checked"], 2)
        self.assertEqual(report["check"]["summary"]["dryInstantiated"], 0)
        for item in report["check"]["checks"]:
            self.assertTrue(item["valid"], item)
            self.assertTrue(item["checks"]["entrypointResolved"])
            self.assertFalse(item["checks"]["dryInstantiated"])
        self.assertNotIn("reference", [item["harness"] for item in report["entries"]])

    def test_explicit_reference_manifest_check_and_list(self):
        registry = AdapterRegistry.load([REFERENCE_MANIFEST])
        self.assertEqual(registry.harnesses, ("codex", "claude", "reference"))
        self.assertEqual(registry.external_harnesses, ("reference",))
        entry = registry.get("reference")
        self.assertIsNotNone(entry)
        self.assertEqual(entry.source, "external")
        code, report, text = registry_module.run(
            ["--check", "--list", "--json", "--manifest", str(REFERENCE_MANIFEST)]
        )
        self.assertEqual(code, 0, text)
        self.assertTrue(report["ok"])
        self.assertEqual(report["externalHarnesses"], ["reference"])
        refs = [
            item
            for item in report["check"]["checks"]
            if item["harness"] == "reference"
        ]
        self.assertEqual(len(refs), 1)
        self.assertTrue(refs[0]["valid"], refs[0])
        self.assertTrue(refs[0]["checks"]["dryInstantiated"])
        self.assertTrue(
            any(
                item["harness"] == "reference"
                and item["capabilities"]["cancel"] == "native"
                for item in report["entries"]
            )
        )
        # Explicit registration alone does not make reference a builtin.
        self.assertEqual(
            [item["harness"] for item in registry_module.run(["--list", "--json"])[1]["entries"]],
            ["codex", "claude"],
        )

    def test_environment_manifests_are_explicit_and_cli_overrides_env(self):
        with mock.patch.dict(
            os.environ, {"AC_HARNESS_MANIFESTS": str(REFERENCE_MANIFEST)}
        ):
            self.assertEqual(
                manifest_paths_from_env(), [REFERENCE_MANIFEST]
            )
            self.assertEqual(
                manifest_paths_from_cli(["--harness", "reference"]),
                [REFERENCE_MANIFEST],
            )
            code, report, _ = registry_module.run(["--list", "--json"])
            self.assertEqual(code, 0)
            self.assertIn("reference", report["externalHarnesses"])
            # The runner parser also sees the explicit env registry.
            action = next(
                item
                for item in build_parser()._actions
                if item.dest == "harness"
            )
            self.assertIn("reference", action.choices)
        # CLI --manifest overrides a broken env value for both helpers/CLI.
        with mock.patch.dict(
            os.environ, {"AC_HARNESS_MANIFESTS": str(self.tmp / "missing.json")}
        ):
            self.assertEqual(
                manifest_paths_from_cli(
                    ["--manifest", str(REFERENCE_MANIFEST)]
                ),
                [REFERENCE_MANIFEST],
            )
            code, report, _ = registry_module.run(
                ["--check", "--json", "--manifest", str(REFERENCE_MANIFEST)]
            )
            self.assertEqual(code, 0, report)
            self.assertTrue(report["ok"])

    def test_list_does_not_import_external_entrypoint_but_check_does(self):
        manifest = self._manifest(
            "unimportable-list",
            entrypoint="node.tests.no_such_registry_module:factory",
        )
        code, report, _ = registry_module.run(
            ["--list", "--json", "--manifest", str(manifest)]
        )
        self.assertEqual(code, 0, report)
        self.assertTrue(report["ok"])
        self.assertIn("reference", report["externalHarnesses"])
        code, report, _ = registry_module.run(
            ["--check", "--json", "--manifest", str(manifest)]
        )
        self.assertEqual(code, 1)
        self.assertFalse(report["ok"])
        errors = " ".join(
            error
            for item in report["check"]["checks"]
            for error in item["errors"]
        )
        self.assertIn("cannot import adapter entrypoint", errors)

    def test_invalid_manifest_fails_closed_json(self):
        bad = self._manifest(
            "bad-enum",
            mutate=lambda data: data["capabilities"].__setitem__(
                "steer", "maybe"
            ),
        )
        code, report, text = registry_module.run(
            ["--check", "--json", "--manifest", str(bad)]
        )
        self.assertEqual(code, 1)
        self.assertFalse(report["ok"])
        self.assertIn("invalid adapter manifest", report["error"])
        self.assertIn("steer", report["error"])
        # main --json output is pure JSON and non-zero.
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main_code = registry_module.main(
                ["--check", "--json", "--manifest", str(bad)]
            )
        self.assertEqual(main_code, 1)
        parsed = json.loads(out.getvalue())
        self.assertFalse(parsed["ok"])
        self.assertTrue(parsed["errors"])
        # Missing file also fails closed.
        code, report, _ = registry_module.run(
            ["--check", "--json", "--manifest", str(self.tmp / "absent.json")]
        )
        self.assertEqual(code, 1)
        self.assertFalse(report["ok"])

    def test_duplicate_and_builtin_conflict_rejected(self):
        with self.assertRaises(RegistryError) as duplicate:
            AdapterRegistry.load([REFERENCE_MANIFEST, REFERENCE_MANIFEST])
        self.assertIn("duplicate harness", str(duplicate.exception))
        conflict = self._manifest(
            "conflict-codex",
            source=CODEX_MANIFEST,
            mutate=lambda data: data.__setitem__("harness", "codex"),
        )
        with self.assertRaises(RegistryError) as builtin:
            AdapterRegistry.load([conflict])
        self.assertIn("override built-in harness", str(builtin.exception))

    # ------------------------------------------------------------------
    # entrypoint/factory fail-closed cases
    # ------------------------------------------------------------------
    def test_unimportable_missing_and_noncallable_entrypoints_fail_closed(self):
        missing = self._manifest(
            "missing-entrypoint",
            entrypoint="node.tests.registry_factories:not_defined_here",
        )
        registry = AdapterRegistry.load([missing])
        result = registry.check()
        self.assertFalse(result["ok"])
        self.assertIn("not found in module", result["checks"][2]["errors"][0])
        with self.assertRaises(RegistryError):
            registry.create_external("reference", {})

        noncallable = self._manifest(
            "noncallable-entrypoint",
            entrypoint="node.tests.registry_factories:LAST_CONTEXT",
        )
        reg2 = AdapterRegistry.load([noncallable])
        result2 = reg2.check()
        self.assertFalse(result2["ok"])
        self.assertIn("not callable/class", result2["checks"][2]["errors"][0])

    def test_factory_error_and_wrong_port_fail_closed(self):
        exploding = self._manifest("exploding", entrypoint=EXPLODING)
        registry = AdapterRegistry.load([exploding])
        result = registry.check()
        self.assertFalse(result["ok"])
        self.assertIn("factory boom", result["checks"][2]["errors"][0])
        with self.assertRaises(RegistryError) as raised:
            registry.create_external("reference", {})
        self.assertIn("factory boom", str(raised.exception))

        wrong = self._manifest("wrong-port", entrypoint=WRONG_PORT)
        reg2 = AdapterRegistry.load([wrong])
        result2 = reg2.check()
        self.assertFalse(result2["ok"])
        joined = " ".join(result2["checks"][2]["errors"])
        self.assertIn("execute", joined)
        self.assertIn("guard_profile", joined)
        with self.assertRaises(RegistryError):
            reg2.create_external("reference", {})

    def test_capability_and_guard_mismatch_rejected(self):
        wrong_steer = self._manifest(
            "wrong-steer",
            mutate=lambda data: (
                data["capabilities"].__setitem__("steer", "unsupported"),
                data["evidence"]["capabilities"]["steer"].__setitem__(
                    "provenance", ["C", "T"]
                ),
            ),
        )
        reg = AdapterRegistry.load([wrong_steer])
        result = reg.check()
        self.assertFalse(result["ok"])
        self.assertTrue(
            any(
                "manifest steer" in error
                for error in result["checks"][2]["errors"]
            ),
            result["checks"][2]["errors"],
        )
        with self.assertRaises(RegistryError):
            reg.create_external("reference", {})

        guard = self._manifest("wrong-guard", entrypoint=WRONG_GUARD)
        reg2 = AdapterRegistry.load([guard])
        result2 = reg2.check()
        self.assertFalse(result2["ok"])
        self.assertTrue(
            any(
                "guard_profile().harness" in error
                for error in result2["checks"][2]["errors"]
            ),
            result2["checks"][2]["errors"],
        )
        with self.assertRaises(RegistryError):
            reg2.create_external("reference", {})

    # ------------------------------------------------------------------
    # runner integration
    # ------------------------------------------------------------------
    def test_runner_default_parser_and_build_unchanged_without_registry(self):
        parser = build_parser()
        action = next(item for item in parser._actions if item.dest == "harness")
        self.assertEqual(list(action.choices), ["codex", "claude"])
        self.assertTrue(action.required)
        help_text = parser.format_help()
        self.assertIn(
            "required; no implicit default", " ".join(help_text.split())
        )
        self.assertIn("--adapter-manifest", help_text)
        self.assertNotIn("reference", help_text)
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            with self.assertRaises(SystemExit) as caught:
                parser.parse_args(self._runner_argv("reference"))
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("invalid choice", stderr.getvalue())
        with self.assertRaises(ValueError) as raised:
            _build_harness(SimpleNamespace(harness="reference"), None, None)
        self.assertIn("unsupported or missing harness", str(raised.exception))
        self.assertIn("--harness codex", str(raised.exception))
        self.assertIn("--harness claude", str(raised.exception))

    def test_runner_parser_accepts_external_only_when_registered(self):
        parser = build_parser(extra_harnesses=("reference",))
        action = next(item for item in parser._actions if item.dest == "harness")
        self.assertEqual(list(action.choices), ["codex", "claude", "reference"])
        parsed = parser.parse_args(self._runner_argv("reference"))
        self.assertEqual(parsed.harness, "reference")
        self.assertIn("reference", parser.format_help())
        # No registry → builtin-only / invalid choice (checked above).
        default_action = next(
            item for item in build_parser()._actions if item.dest == "harness"
        )
        self.assertNotIn("reference", default_action.choices)

    def test_runner_builds_external_factory_with_context_and_executes(self):
        manifest = self._manifest(
            "recording", entrypoint=RECORDING
        )
        registry = AdapterRegistry.load([manifest])
        args = _runner_args("reference", self.tmp)
        coordinator = object()
        store = object()
        try:
            harness = _build_harness(
                args, coordinator, store, registry=registry
            )
            self.assertIsInstance(harness, ReferenceHarnessAdapter)
            self.assertEqual(set(factories.LAST_CONTEXT), set(CONTEXT_KEYS))
            self.assertIs(factories.LAST_CONTEXT["coordinator"], coordinator)
            self.assertIs(factories.LAST_CONTEXT["store"], store)
            self.assertEqual(
                factories.LAST_CONTEXT["workspace_root"], str(self.tmp)
            )
            self.assertEqual(factories.LAST_CONTEXT["model"], None)
            self.assertIs(factories.LAST_CONTEXT["args"], args)
            self.assertEqual(factories.LAST_CONTEXT["harness"], "reference")
            self.assertIs(factories.LAST_CONTEXT["registry"], registry)
            self.assertFalse(factories.LAST_CONTEXT["dry_run"])
            self.assertTrue(callable(factories.LAST_CONTEXT["instruction_provider"]))
            result = harness.execute(
                command={"kind": "START_RUN"},
                claim={"runId": "run-registry"},
                workspace=None,
                prompt="registry test prompt",
            )
            self.assertEqual(result.status, "APPLIED")
            self.assertEqual(harness.guard_profile().harness, "reference")
            self.assertEqual(harness.last_prompt, "registry test prompt")
        finally:
            factories.LAST_CONTEXT.clear()

    def test_runner_builds_shipped_reference_manifest_via_class_entrypoint(self):
        registry = AdapterRegistry.load([REFERENCE_MANIFEST])
        harness = _build_harness(
            _runner_args("reference", self.tmp), None, None, registry=registry
        )
        try:
            self.assertIsInstance(harness, ReferenceHarnessAdapter)
            self.assertEqual(harness.guard_profile().harness, "reference")
        finally:
            harness.close()

    def test_runner_external_failure_has_no_fallback_and_unknown_rejected(self):
        manifest = self._manifest("boom-runner", entrypoint=EXPLODING)
        registry = AdapterRegistry.load([manifest])
        with self.assertRaises(ValueError) as caught:
            _build_harness(
                _runner_args("reference", self.tmp), None, None, registry=registry
            )
        message = str(caught.exception)
        self.assertIn("external adapter", message)
        self.assertIn("factory boom", message)
        self.assertIn("unsupported or missing harness", message)
        # Unknown external even with a registry: no fallback to codex/claude.
        with self.assertRaises(ValueError) as unknown:
            _build_harness(
                _runner_args("no-such-harness", self.tmp),
                None,
                None,
                registry=registry,
            )
        self.assertIn("not registered", str(unknown.exception))
        self.assertIn("unsupported or missing harness", str(unknown.exception))

    def test_runner_builtin_branches_unchanged_with_external_registry(self):
        registry = AdapterRegistry.load([REFERENCE_MANIFEST])
        codex = _build_harness(
            _runner_args("codex", self.tmp), None, None, registry=registry
        )
        self.assertIsInstance(codex, CodexHarnessAdapter)
        close = getattr(codex, "close", None)
        if callable(close):
            close()
        claude = _build_harness(
            _runner_args("claude", self.tmp), None, None, registry=registry
        )
        self.assertIsInstance(claude, ClaudeCliHarnessAdapter)
        close = getattr(claude, "close", None)
        if callable(close):
            close()

    def test_factory_may_declare_only_the_context_keys_it_needs(self):
        manifest = self._manifest(
            "subset-factory",
            entrypoint="node.tests.registry_factories:subset_factory",
        )
        registry = AdapterRegistry.load([manifest])
        result = registry.check()
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["checks"][2]["checks"]["dryInstantiated"])
        harness = _build_harness(
            _runner_args("reference", self.tmp), None, None, registry=registry
        )
        try:
            self.assertIsInstance(harness, ReferenceHarnessAdapter)
        finally:
            harness.close()

    def test_runner_factory_manifest_entrypoint_works(self):
        manifest = self._manifest(
            "reference-factory",
            entrypoint="node.adapters.reference.harness:reference_adapter_factory",
        )
        registry = AdapterRegistry.load([manifest])
        result = registry.check()
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["checks"][2]["checks"]["dryInstantiated"])
        harness = _build_harness(
            _runner_args("reference", self.tmp), None, None, registry=registry
        )
        try:
            self.assertIsInstance(harness, ReferenceHarnessAdapter)
        finally:
            harness.close()

    def test_runner_main_accepts_external_manifest_via_cli_and_env(self):
        manifest = self._manifest(
            "main-factory",
            entrypoint="node.adapters.reference.harness:reference_adapter_factory",
        )
        assertion_pack = ROOT / "examples/demo/ac01.json"
        captured: dict = {}

        class StubRunner:
            def __init__(self, **kwargs):
                captured.update(kwargs)

            def run(self, *, once=False):
                captured["once"] = once

            def close(self):
                captured["closed"] = True

        def invoke(extra_args: list[str]) -> dict:
            captured.clear()
            with mock.patch.object(runner_module, "NodeRunner", StubRunner):
                runner_module.main(
                    [
                        "--source",
                        str(self.tmp),
                        "--assertion-pack",
                        str(assertion_pack),
                        "--workspace-root",
                        str(self.tmp / "workspaces"),
                        "--store",
                        str(self.tmp / "node.sqlite3"),
                        "--harness",
                        "reference",
                        "--once",
                        "--log-level",
                        "CRITICAL",
                        *extra_args,
                    ]
                )
            return dict(captured)

        cli = invoke(["--adapter-manifest", str(manifest)])
        self.assertIsInstance(cli["harness"], ReferenceHarnessAdapter)
        self.assertEqual(cli["harness_name"], "reference")
        self.assertTrue(cli["once"])
        self.assertTrue(cli["closed"])

        with mock.patch.dict(
            os.environ, {"AC_HARNESS_MANIFESTS": str(manifest)}
        ):
            env = invoke([])
        self.assertIsInstance(env["harness"], ReferenceHarnessAdapter)
        self.assertEqual(env["harness_name"], "reference")
        self.assertTrue(env["closed"])

        # Without an explicit manifest the same CLI is rejected before any
        # runner construction (argparse invalid choice; no implicit reference).
        with self.assertRaises(SystemExit) as caught, contextlib.redirect_stderr(
            io.StringIO()
        ):
            invoke([])
        self.assertEqual(caught.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
