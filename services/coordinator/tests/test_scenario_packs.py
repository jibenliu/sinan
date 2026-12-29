"""Tests for Scenario Pack registry, catalog API and task origin (task-92)."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from services.coordinator.api import CoordinatorApp
from services.coordinator.audit_export import (
    compute_bundle_digest,
    export_audit_bundle,
    verify_bundle_digest,
)
from services.coordinator.goal_compiler import _validate_goal_value
from services.coordinator.identity import trusted_header_actor_resolver
from services.coordinator.scenario_packs import (
    BUILTIN_PACK_IDS,
    MAX_REGISTRY_BYTES,
    ScenarioPackError,
    load_scenario_packs,
    load_registry_from_env,
    scenario_pack_origin_from_row,
    validate_scenario_pack,
)
from services.coordinator.service import (
    Conflict,
    Forbidden,
    NotFound,
    Principal,
    SequenceIdGenerator,
    TaskService,
    ValidationError,
)
from services.coordinator.store import SqliteStore
from services.coordinator.tests.helpers import (
    FakeClock,
    make_service,
    p2_request,
)


def custom_instruction(pack_id: str = "custom-audit") -> str:
    return f"Custom instruction for {pack_id}."


def custom_goal_template(
    pack_id: str = "custom-audit",
    version: str = "1.0.0",
    *,
    instruction: str | None = None,
) -> dict:
    instruction_text = (
        instruction if instruction is not None else custom_instruction(pack_id)
    )
    return {
        "instructionRef": instruction_text,
        "allow": [
            {
                "clauseId": "C-ALLOW-1",
                "sourceRef": f"scenario:{pack_id}@{version}#goalTemplate",
                "subject": "DEVELOPMENT",
                "polarity": "ALLOW",
                "objectRef": "path:src/a.py",
                "action": "write",
                "phase": "IMPLEMENT",
                "conditions": ["only inside the isolated workspace"],
                "exceptions": [],
                "verification": "AC01",
            }
        ],
        "deny": [],
        "acceptanceRefs": ["AC01"],
        "sourceRefs": [{"ref": f"scenario:{pack_id}@{version}", "locator": "goalTemplate"}],
    }


def custom_pack(
    *,
    pack_id: str = "custom-audit",
    version: str = "1.0.0",
    **overrides,
) -> dict:
    instruction_text = overrides.get(
        "defaultInstruction",
        custom_instruction(pack_id),
    )
    goal_template = overrides.get(
        "goalTemplate",
        custom_goal_template(
            pack_id,
            version,
            instruction=instruction_text,
        ),
    )
    pack = {
        "schemaVersion": "1",
        "id": pack_id,
        "version": version,
        "name": f"Custom pack {pack_id}",
        "description": "A custom validated scenario pack for tests.",
        "riskLevel": "MEDIUM",
        "tags": ["custom", "test"],
        "defaultInstruction": instruction_text,
        "goalTemplate": goal_template,
        "approvalPolicy": {"correction": "required", "final": "required"},
        "acceptanceNote": "AC01 is a deployment placeholder; bind it to a deployment verifier pack.",
    }
    pack.update(
        {
            key: value
            for key, value in overrides.items()
            if key not in {"defaultInstruction", "goalTemplate"}
        }
    )
    return pack


def write_pack(directory: Path, filename: str, pack: dict) -> Path:
    path = directory / filename
    path.write_text(json.dumps(pack, ensure_ascii=False), encoding="utf-8")
    return path


def task_body(**overrides) -> dict:
    body = copy.deepcopy(p2_request())
    body.update(overrides)
    return body


class ScenarioPackRegistryTests(unittest.TestCase):
    def test_builtin_packs_content_validation_and_digests(self):
        registry = load_scenario_packs()
        status = registry.status()
        self.assertEqual(status["schemaVersion"], "1")
        self.assertEqual(status["count"], 4)
        self.assertEqual(status["builtinCount"], 4)
        self.assertEqual(status["customCount"], 0)
        self.assertEqual(status["warnings"], [])
        packs = registry.list_packs()
        self.assertEqual(
            [pack["id"] for pack in packs],
            ["controlled-fix", "dual-approval", "frontend-change", "read-only-query"],
        )
        self.assertEqual(set(BUILTIN_PACK_IDS), {pack["id"] for pack in packs})
        by_id = {pack["id"]: pack for pack in packs}
        for pack in packs:
            self.assertEqual(pack["schemaVersion"], "1")
            self.assertEqual(pack["version"], "1.0.0")
            self.assertIn(pack["riskLevel"], {"LOW", "MEDIUM", "HIGH"})
            self.assertTrue(pack["name"])
            self.assertTrue(pack["description"])
            self.assertTrue(pack["tags"])
            self.assertTrue(pack["defaultInstruction"])
            self.assertEqual(
                pack["approvalPolicy"],
                {
                    "correction": "required",
                    "final": "required",
                    "makerChecker": pack["id"] in {"controlled-fix", "dual-approval"},
                    "requiredApprovals": (
                        2 if pack["id"] == "dual-approval" else 1
                    ),
                },
            )
            self.assertIn("placeholder", pack["acceptanceNote"])
            self.assertIn("bind", pack["acceptanceNote"])
            self.assertIn("verifier", pack["acceptanceNote"])
            self.assertIn("AC01", pack["defaultInstruction"])
            self.assertNotIn("digest", pack["goalTemplate"])
            self.assertNotIn("sopRef", pack["goalTemplate"])
            # The instructionRef carries the runnable requirement text that
            # node P0 hands to the agent; placeholder scenario refs are not
            # accepted in built-ins.
            self.assertEqual(
                pack["goalTemplate"]["instructionRef"],
                pack["defaultInstruction"],
            )
            self.assertFalse(
                pack["goalTemplate"]["instructionRef"].startswith("scenario:")
            )
            _validate_goal_value(
                pack["goalTemplate"],
                label=f"{pack['id']}.goalTemplate",
                allow_digest=False,
            )
            expected_digest = "sha256:" + hashlib.sha256(
                json.dumps(
                    pack["goalTemplate"],
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                ).encode("utf-8")
            ).hexdigest()
            self.assertEqual(pack["templateDigest"], expected_digest)
            for forbidden in (
                "exec",
                "script",
                "command",
                "shell",
                "prompt",
                "promptTemplate",
                "tools",
                "permissions",
                "hooks",
            ):
                self.assertNotIn(forbidden, pack)
            # No executable/injection-looking fields inside the template.
            for key in pack["goalTemplate"]:
                self.assertIn(
                    key,
                    {
                        "instructionRef",
                        "allow",
                        "deny",
                        "acceptanceRefs",
                        "sourceRefs",
                        "sopRef",
                    },
                )

        frontend = by_id["frontend-change"]
        self.assertFalse(frontend["approvalPolicy"]["makerChecker"])
        self.assertEqual(frontend["riskLevel"], "MEDIUM")
        self.assertEqual(
            [clause["objectRef"] for clause in frontend["goalTemplate"]["allow"]],
            ["path:web/index.html"],
        )
        self.assertEqual(
            [clause["objectRef"] for clause in frontend["goalTemplate"]["deny"]],
            ["path:ac/store.py"],
        )
        self.assertEqual(frontend["goalTemplate"]["acceptanceRefs"], ["AC01"])
        self.assertIn("AC01", frontend["defaultInstruction"])
        self.assertIn("web/index.html", frontend["defaultInstruction"])
        self.assertIn("ac/store.py", frontend["defaultInstruction"])

        read_only = by_id["read-only-query"]
        self.assertFalse(read_only["approvalPolicy"]["makerChecker"])
        self.assertIn(read_only["riskLevel"], {"LOW", "MEDIUM"})
        self.assertEqual(read_only["goalTemplate"]["allow"], [])
        self.assertTrue(read_only["goalTemplate"]["deny"])
        for deny_clause in read_only["goalTemplate"]["deny"]:
            self.assertEqual(deny_clause["subject"], "RUNTIME")
            self.assertEqual(deny_clause["objectRef"], "datastore:business-rows")
            self.assertIn("writeback", " ".join(deny_clause["conditions"]))
        self.assertEqual(read_only["goalTemplate"]["acceptanceRefs"], ["AC01"])

        controlled_fix = by_id["controlled-fix"]
        self.assertTrue(controlled_fix["approvalPolicy"]["makerChecker"])
        self.assertIn(controlled_fix["riskLevel"], {"HIGH", "MEDIUM"})
        allow_paths = {
            clause["objectRef"] for clause in controlled_fix["goalTemplate"]["allow"]
        }
        self.assertTrue(allow_paths)
        self.assertTrue(
            all(path.startswith("path:") for path in allow_paths)
        )
        deny_paths = {
            clause["objectRef"] for clause in controlled_fix["goalTemplate"]["deny"]
        }
        self.assertIn("path:ac/store.py", deny_paths)
        self.assertIn("path:ac/engine.py", deny_paths)
        self.assertEqual(
            controlled_fix["goalTemplate"]["acceptanceRefs"],
            ["AC01", "AC02"],
        )
        self.assertIn("AC01", controlled_fix["defaultInstruction"])
        self.assertIn("AC02", controlled_fix["defaultInstruction"])

        dual = by_id["dual-approval"]
        self.assertEqual(dual["version"], "1.0.0")
        self.assertEqual(dual["riskLevel"], "HIGH")
        self.assertTrue(dual["approvalPolicy"]["makerChecker"])
        self.assertEqual(dual["approvalPolicy"]["requiredApprovals"], 2)
        self.assertEqual(
            [clause["objectRef"] for clause in dual["goalTemplate"]["allow"]],
            ["path:web/index.html"],
        )
        self.assertEqual(
            [clause["objectRef"] for clause in dual["goalTemplate"]["deny"]],
            ["path:ac/store.py"],
        )
        self.assertEqual(dual["goalTemplate"]["acceptanceRefs"], ["AC01"])
        self.assertIn("AC01", dual["defaultInstruction"])
        self.assertEqual(
            dual["goalTemplate"]["instructionRef"],
            dual["defaultInstruction"],
        )

        # Returned copies cannot mutate the registry.
        mutated = registry.get("frontend-change")
        mutated["name"] = "changed"
        self.assertEqual(
            registry.get("frontend-change")["name"],
            "Controlled frontend change",
        )
        self.assertIsNone(registry.get("missing-pack"))
        self.assertFalse(registry.has("missing-pack"))

    def test_custom_directory_validation_duplicates_and_malformed_packs(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            # Valid custom pack.
            write_pack(directory, "01-valid.json", custom_pack(pack_id="zeta-pack"))
            # Duplicate of a built-in id: built-in wins, warning.
            write_pack(
                directory,
                "02-builtin-dup.json",
                custom_pack(
                    pack_id="frontend-change",
                    version="9.9.9",
                    name="Attempted override",
                ),
            )
            # Duplicate custom id: first sorted file wins.
            write_pack(
                directory,
                "03-valid-dup.json",
                custom_pack(pack_id="zeta-pack", version="2.0.0"),
            )
            # Malformed JSON.
            (directory / "04-bad-json.json").write_text(
                "{not valid json",
                encoding="utf-8",
            )
            # Invalid schema variants.
            write_pack(
                directory,
                "05-bad-risk.json",
                custom_pack(pack_id="bad-risk", riskLevel="CRITICAL"),
            )
            write_pack(
                directory,
                "06-empty-ac.json",
                custom_pack(
                    pack_id="bad-ac",
                    goalTemplate={
                        **custom_goal_template("bad-ac"),
                        "acceptanceRefs": [],
                    },
                ),
            )
            write_pack(
                directory,
                "07-exec-field.json",
                custom_pack(pack_id="bad-exec", script="rm -rf /"),
            )
            write_pack(
                directory,
                "08-bad-approval.json",
                custom_pack(
                    pack_id="bad-approval",
                    approvalPolicy={"correction": "optional", "final": "required"},
                ),
            )
            write_pack(
                directory,
                "09-bad-goal.json",
                custom_pack(
                    pack_id="bad-goal",
                    goalTemplate={
                        **custom_goal_template("bad-goal"),
                        "allow": [
                            {
                                "clauseId": "C1",
                                "sourceRef": "s",
                                "subject": "DEVELOPMENT",
                                "polarity": "ALLOW",
                                "objectRef": "path:a",
                                "action": "write",
                                "command": "echo pwned",
                            }
                        ],
                    },
                ),
            )
            write_pack(
                directory,
                "10-bad-id.json",
                custom_pack(pack_id="Bad_ID"),
            )
            write_pack(
                directory,
                "11-bad-version.json",
                custom_pack(pack_id="bad-version", version="v1"),
            )
            write_pack(
                directory,
                "12-long-instruction.json",
                custom_pack(
                    pack_id="long-instruction",
                    defaultInstruction="x" * 8001,
                ),
            )
            write_pack(
                directory,
                "13-scenario-ref.json",
                custom_pack(
                    pack_id="scenario-ref",
                    defaultInstruction="Run the real task.",
                    goalTemplate={
                        **custom_goal_template(
                            "scenario-ref",
                            instruction="Run the real task.",
                        ),
                        "instructionRef": "scenario:scenario-ref@1.0.0:instruction",
                    },
                ),
            )
            write_pack(
                directory,
                "14-other-ref.json",
                custom_pack(
                    pack_id="other-ref",
                    defaultInstruction="Run the real task.",
                    goalTemplate={
                        **custom_goal_template(
                            "other-ref",
                            instruction="Run the real task.",
                        ),
                        "instructionRef": "message:ref-1",
                    },
                ),
            )
            registry = load_scenario_packs(directory)
            status = registry.status()
            self.assertEqual(status["builtinCount"], 4)
            self.assertEqual(status["customCount"], 1)
            self.assertEqual(status["count"], 5)
            self.assertEqual(
                [pack["id"] for pack in registry.list_packs()],
                [
                    "controlled-fix",
                    "dual-approval",
                    "frontend-change",
                    "read-only-query",
                    "zeta-pack",
                ],
            )
            loaded = registry.get("zeta-pack")
            self.assertEqual(loaded["version"], "1.0.0")
            self.assertEqual(loaded["name"], "Custom pack zeta-pack")
            # Built-in was not overridden.
            self.assertEqual(registry.get("frontend-change")["version"], "1.0.0")
            joined = "\n".join(status["warnings"])
            self.assertIn("02-builtin-dup.json", joined)
            self.assertIn("built-in wins", joined)
            self.assertIn("03-valid-dup.json", joined)
            self.assertIn("duplicate scenario pack id", joined)
            self.assertIn("04-bad-json.json", joined)
            for bad_name in (
                "05-bad-risk.json",
                "06-empty-ac.json",
                "07-exec-field.json",
                "08-bad-approval.json",
                "09-bad-goal.json",
                "10-bad-id.json",
                "11-bad-version.json",
                "12-long-instruction.json",
                "13-scenario-ref.json",
                "14-other-ref.json",
            ):
                self.assertIn(bad_name, joined)
            self.assertIn("scenario:* placeholder refs", joined)
            self.assertIn("instructionRef must equal", joined)
            for bad_id in (
                "bad-risk",
                "bad-ac",
                "bad-exec",
                "bad-approval",
                "bad-goal",
                "Bad_ID",
                "bad-version",
                "long-instruction",
                "scenario-ref",
                "other-ref",
            ):
                self.assertIsNone(registry.get(bad_id))
            # No custom executable field leaked into any pack.
            self.assertNotIn("script", loaded)
            # Missing custom directory: built-ins still load with a warning.
            missing = load_scenario_packs(directory / "does-not-exist")
            self.assertEqual(missing.status()["count"], 4)
            self.assertTrue(
                any(
                    "not found or not a directory" in warning
                    for warning in missing.warnings
                )
            )
            # Empty custom directory warns but keeps built-ins.
            with tempfile.TemporaryDirectory() as empty_tmp:
                empty = load_scenario_packs(empty_tmp)
                self.assertEqual(empty.status()["count"], 4)
                self.assertTrue(
                    any(
                        "contains no *.json files" in warning
                        for warning in empty.warnings
                    )
                )

    def test_validate_scenario_pack_rejects_bad_shapes_and_accepts_string_refs(self):
        pack = validate_scenario_pack(custom_pack())
        self.assertRegex(pack["templateDigest"], r"^sha256:[0-9a-f]{64}$")
        for mutate in (
            lambda data: data.pop("name"),
            lambda data: data.update(schemaVersion="2"),
            lambda data: data.update(tags="not-a-list"),
            lambda data: data.update(tags=["x"] * 17),
            lambda data: data.update(defaultInstruction="   "),
            lambda data: data.update(description=""),
            lambda data: data.update(acceptanceNote=""),
            lambda data: data.update(goalTemplate="not-object"),
            lambda data: data.update(
                goalTemplate={**data["goalTemplate"], "digest": "owned"}
            ),
            lambda data: data["goalTemplate"].update(
                instructionRef="scenario:custom-audit@1.0.0:instruction"
            ),
            lambda data: data["goalTemplate"].update(
                instructionRef="message:ref-1"
            ),
            lambda data: data.update(
                approvalPolicy={
                    "correction": "required",
                    "final": "required",
                    "makerChecker": "yes",
                }
            ),
            lambda data: data.update(
                approvalPolicy={
                    "correction": "required",
                    "final": "required",
                    "extra": True,
                }
            ),
            lambda data: data.update(
                approvalPolicy={
                    "correction": "required",
                    "final": "required",
                    "makerChecker": True,
                    "requiredApprovals": True,
                }
            ),
            lambda data: data.update(
                approvalPolicy={
                    "correction": "required",
                    "final": "required",
                    "makerChecker": True,
                    "requiredApprovals": 0,
                }
            ),
            lambda data: data.update(
                approvalPolicy={
                    "correction": "required",
                    "final": "required",
                    "makerChecker": True,
                    "requiredApprovals": 6,
                }
            ),
            lambda data: data.update(
                approvalPolicy={
                    "correction": "required",
                    "final": "required",
                    "makerChecker": False,
                    "requiredApprovals": 2,
                }
            ),
            lambda data: data.update(extraField=True),
        ):
            with self.subTest(mutate=mutate):
                data = custom_pack()
                mutate(data)
                with self.assertRaises(ScenarioPackError):
                    validate_scenario_pack(data)
        shorthand_goal = {
            **custom_goal_template("custom-audit"),
            "sourceRefs": ["user-message:custom"],
        }
        shorthand = custom_pack(goalTemplate=shorthand_goal)
        normalized = validate_scenario_pack(shorthand)
        self.assertEqual(
            normalized["goalTemplate"]["sourceRefs"],
            [{"ref": "user-message:custom"}],
        )
        # API-output roundtrip: a matching derived templateDigest is accepted;
        # a mismatching or malformed one is rejected.
        roundtrip = validate_scenario_pack(
            {**shorthand, "templateDigest": normalized["templateDigest"]}
        )
        self.assertEqual(roundtrip["templateDigest"], normalized["templateDigest"])
        for bad_digest in ("sha256:" + "0" * 64, "not-a-digest", 5):
            with self.subTest(bad_digest=bad_digest):
                with self.assertRaises(ScenarioPackError):
                    validate_scenario_pack(
                        {**custom_pack(), "templateDigest": bad_digest}
                    )
        # Semver-ish 2-segment versions are accepted for custom packs.
        legacy_policy = validate_scenario_pack(
            custom_pack(
                approvalPolicy={"correction": "required", "final": "required"}
            )
        )
        self.assertFalse(legacy_policy["approvalPolicy"]["makerChecker"])
        self.assertEqual(
            legacy_policy["approvalPolicy"]["requiredApprovals"],
            1,
        )
        enabled_policy = validate_scenario_pack(
            custom_pack(
                approvalPolicy={
                    "correction": "required",
                    "final": "required",
                    "makerChecker": True,
                }
            )
        )
        self.assertTrue(enabled_policy["approvalPolicy"]["makerChecker"])
        self.assertEqual(
            enabled_policy["approvalPolicy"]["requiredApprovals"],
            1,
        )
        quorum_policy = validate_scenario_pack(
            custom_pack(
                approvalPolicy={
                    "correction": "required",
                    "final": "required",
                    "makerChecker": True,
                    "requiredApprovals": 3,
                }
            )
        )
        self.assertEqual(
            quorum_policy["approvalPolicy"]["requiredApprovals"],
            3,
        )
        short_version = validate_scenario_pack(
            custom_pack(pack_id="short-version", version="1.2")
        )
        self.assertEqual(short_version["version"], "1.2")
        # Instruction text that literally starts with "scenario:" is still
        # runnable when instructionRef equals defaultInstruction.
        literal = validate_scenario_pack(
            custom_pack(
                pack_id="literal-scenario",
                defaultInstruction="scenario: literal instruction text",
            )
        )
        self.assertEqual(
            literal["goalTemplate"]["instructionRef"],
            "scenario: literal instruction text",
        )

    def test_registry_caps_keep_list_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            # Several large (but individually valid) custom packs.
            for index in range(16):
                write_pack(
                    directory,
                    f"pack-{index:02d}.json",
                    custom_pack(
                        pack_id=f"large-pack-{index:02d}",
                        defaultInstruction=("x" * 7800) + f" {index}",
                    ),
                )
            registry = load_scenario_packs(directory)
            packs = registry.list_packs()
            self.assertGreater(len(packs), 4)
            self.assertLessEqual(len(packs), 32)
            serialized = json.dumps(
                {"schemaVersion": "1", "packs": packs},
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
            self.assertLessEqual(len(serialized), 128 * 1024)
            self.assertLessEqual(
                sum(
                    len(
                        json.dumps(
                            pack,
                            sort_keys=True,
                            separators=(",", ":"),
                            ensure_ascii=False,
                        ).encode("utf-8")
                    )
                    for pack in packs
                ),
                MAX_REGISTRY_BYTES,
            )
            self.assertTrue(
                any(
                    "size cap" in warning or "count cap" in warning
                    for warning in registry.warnings
                )
            )

    def test_env_custom_dir_loaded_by_service_and_health(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            write_pack(directory, "custom.json", custom_pack(pack_id="env-pack"))
            with mock.patch.dict(
                os.environ,
                {"AC_SCENARIO_PACKS_DIR": str(directory)},
            ):
                registry = load_registry_from_env()
                self.assertTrue(registry.has("env-pack"))
                store, service, _ = make_service()
                self.addCleanup(store.close)
                self.assertTrue(service.scenario_pack_registry.has("env-pack"))
                self.assertEqual(
                    service.scenario_pack_status()["customCount"],
                    1,
                )
                app = CoordinatorApp(service)
                status, health = app.handle(
                    "GET",
                    "/v1/health",
                    {},
                    b"",
                )
                self.assertEqual(status, 200)
                # A custom directory makes the health extension visible even
                # without a user identity so operators can see load warnings.
                self.assertIn("scenarioPacks", health)
                self.assertEqual(
                    health["scenarioPacks"]["customCount"],
                    1,
                )
                status, packs = app.handle(
                    "GET",
                    "/v1/scenario-packs",
                    {"X-Actor": "actor:U7"},
                    b"",
                )
                self.assertEqual(status, 200)
                self.assertIn(
                    "env-pack",
                    [pack["id"] for pack in packs["packs"]],
                )


class ScenarioPackApiTests(unittest.TestCase):
    def setUp(self) -> None:
        store, service, clock = make_service()
        self.addCleanup(store.close)
        self.store = store
        self.service = service
        self.clock = clock
        self.app = CoordinatorApp(service)

    def db_fingerprint(self) -> dict:
        tables = [
            row["name"]
            for row in self.store.query_all(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        ]
        return {
            table: [
                tuple(sorted(dict(row).items()))
                for row in self.store.query_all(f"SELECT * FROM {table}")
            ]
            for table in sorted(tables)
        }

    def test_catalog_api_auth_read_only_bounds_and_errors(self):
        before = self.db_fingerprint()
        status, listing = self.app.handle(
            "GET",
            "/v1/scenario-packs",
            {"X-Actor": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 200, listing)
        self.assertEqual(set(listing), {"schemaVersion", "packs"})
        self.assertEqual(listing["schemaVersion"], "1")
        self.assertEqual(
            [pack["id"] for pack in listing["packs"]],
            ["controlled-fix", "dual-approval", "frontend-change", "read-only-query"],
        )
        for pack in listing["packs"]:
            for key in (
                "schemaVersion",
                "id",
                "version",
                "name",
                "description",
                "riskLevel",
                "tags",
                "defaultInstruction",
                "goalTemplate",
                "approvalPolicy",
                "acceptanceNote",
                "templateDigest",
            ):
                self.assertIn(key, pack)
        self.assertLessEqual(
            len(
                json.dumps(listing, ensure_ascii=False, separators=(",", ":")).encode(
                    "utf-8"
                )
            ),
            128 * 1024,
        )
        status, detail = self.app.handle(
            "GET",
            "/v1/scenario-packs/frontend-change",
            {"X-Actor": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 200, detail)
        self.assertEqual(
            detail,
            next(
                pack
                for pack in listing["packs"]
                if pack["id"] == "frontend-change"
            ),
        )
        # Trusted identity works for catalog reads; no project claims needed.
        trusted = CoordinatorApp(
            self.service,
            actor_resolver=trusted_header_actor_resolver(),
        )
        status, trusted_list = trusted.handle(
            "GET",
            "/v1/scenario-packs",
            {"X-Authenticated-Subject": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(trusted_list["packs"]), 4)
        status, trusted_detail = trusted.handle(
            "GET",
            "/v1/scenario-packs/read-only-query",
            {"X-Authenticated-Subject": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(trusted_detail["id"], "read-only-query")

        status, error = self.app.handle(
            "GET",
            "/v1/scenario-packs/missing-pack",
            {"X-Actor": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 404)
        self.assertEqual(error["code"], "NOT_FOUND")
        for path in (
            "/v1/scenario-packs/frontend-change/extra",
            "/v1/scenario-packs/a/b/c",
        ):
            status, error = self.app.handle(
                "GET",
                path,
                {"X-Actor": "actor:U7"},
                b"",
            )
            self.assertEqual(status, 404)
        # Authentication / node-marker rejection.
        status, error = self.app.handle(
            "GET", "/v1/scenario-packs", {}, b""
        )
        self.assertEqual(status, 401)
        self.assertEqual(error["code"], "UNAUTHENTICATED")
        status, error = trusted.handle(
            "GET", "/v1/scenario-packs", {}, b""
        )
        self.assertEqual(status, 401)
        for headers in (
            {"X-Node-Id": "N3"},
            {"X-Node-Token": "tok"},
            {"X-Node-Id": "N3", "X-Node-Token": "tok"},
            {
                "X-Actor": "actor:U7",
                "X-Node-Id": "N3",
                "X-Node-Token": "tok",
            },
        ):
            with self.subTest(headers=headers):
                for path in (
                    "/v1/scenario-packs",
                    "/v1/scenario-packs/frontend-change",
                ):
                    status, error = self.app.handle("GET", path, headers, b"")
                    self.assertEqual(status, 403)
                    self.assertEqual(error["code"], "NODE_FORBIDDEN")
        # Per-node token mode still rejects node-marked catalog requests.
        per_node = CoordinatorApp(
            self.service,
            node_token_map={"N3": "tok-n3"},
        )
        for headers in (
            {"X-Node-Id": "N3"},
            {"X-Node-Token": "tok-n3"},
            {"X-Node-Id": "N3", "X-Node-Token": "tok-n3"},
        ):
            status, error = per_node.handle(
                "GET",
                "/v1/scenario-packs",
                headers,
                b"",
            )
            self.assertEqual(status, 403)
            self.assertEqual(error["code"], "NODE_FORBIDDEN")
        # No browser writes: POST/PUT/PATCH/DELETE -> 405.
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            for path in (
                "/v1/scenario-packs",
                "/v1/scenario-packs/frontend-change",
            ):
                with self.subTest(method=method, path=path):
                    status, error = self.app.handle(
                        method,
                        path,
                        {"X-Actor": "actor:U7"},
                        b"{}",
                    )
                    self.assertEqual(status, 405)
                    self.assertEqual(error["code"], "METHOD_NOT_ALLOWED")
        self.assertEqual(self.db_fingerprint(), before)

    def test_health_legacy_body_and_scenario_extension(self):
        status, health = self.app.handle("GET", "/v1/health", {}, b"")
        self.assertEqual(status, 200)
        self.assertEqual(health, {"status": "ok"})
        status, health = self.app.handle(
            "GET",
            "/v1/health",
            {"X-Actor": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(health["status"], "ok")
        self.assertEqual(
            health["scenarioPacks"],
            {
                "schemaVersion": "1",
                "count": 4,
                "builtinCount": 4,
                "customCount": 0,
                "warnings": [],
            },
        )
        status, queried = self.app.handle(
            "GET",
            "/v1/health?scenarioPacks=1",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(queried["scenarioPacks"]["count"], 4)
        trusted = CoordinatorApp(
            self.service,
            actor_resolver=trusted_header_actor_resolver(),
        )
        status, trusted_health = trusted.handle(
            "GET",
            "/v1/health",
            {"X-Authenticated-Subject": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertIn("scenarioPacks", trusted_health)
        # Node-marked health remains the compact legacy shape.
        status, node_health = self.app.handle(
            "GET",
            "/v1/health",
            {"X-Node-Id": "N3"},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(node_health, {"status": "ok"})

    def test_task_creation_with_pack_origin_p3_list_and_idempotency(self):
        body = task_body(
            scenarioPackId="frontend-change",
            scenarioPackVersion="1.0.0",
        )
        status, created = self.app.handle(
            "POST",
            "/v1/tasks",
            {"X-Actor": "actor:U7", "Idempotency-Key": "scenario-task-1"},
            json.dumps(body).encode(),
        )
        self.assertEqual(status, 201, created)
        self.assertEqual(
            set(created),
            {"taskId", "goalVersion", "taskRev", "phase", "commandId"},
        )
        self.assertEqual(created["taskId"], "task-1")
        pack = self.service.get_scenario_pack("frontend-change")
        status, task = self.app.handle(
            "GET",
            "/v1/tasks/task-1",
            {"X-Actor": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            task["scenarioPack"],
            {
                "id": "frontend-change",
                "version": "1.0.0",
                "name": pack["name"],
                "riskLevel": pack["riskLevel"],
                "templateDigest": pack["templateDigest"],
            },
        )
        self.assertNotIn("scenarioPack", created)
        row = self.store.query_one(
            "SELECT * FROM tasks WHERE task_id='task-1'"
        )
        self.assertEqual(row["scenario_pack_id"], "frontend-change")
        self.assertEqual(row["scenario_pack_version"], "1.0.0")
        self.assertEqual(row["scenario_pack_name"], pack["name"])
        self.assertEqual(row["scenario_pack_risk_level"], pack["riskLevel"])
        self.assertEqual(row["scenario_pack_template_digest"], pack["templateDigest"])
        # Task list exposes bounded id/version only.
        status, listing = self.app.handle(
            "GET",
            "/v1/tasks",
            {"X-Actor": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 200)
        item = listing["items"][0]
        self.assertEqual(item["scenarioPackId"], "frontend-change")
        self.assertEqual(item["scenarioPackVersion"], "1.0.0")
        self.assertNotIn("scenarioPack", item)
        # TaskCreated outbox event carries the origin id/version.
        event = self.store.query_one(
            "SELECT payload_json FROM outbox WHERE event_type='TaskCreated' "
            "AND task_id='task-1'"
        )
        payload = json.loads(event["payload_json"])
        self.assertEqual(payload["scenarioPackId"], "frontend-change")
        self.assertEqual(payload["scenarioPackVersion"], "1.0.0")
        # Goal is not forced to equal the template.
        self.assertEqual(
            task["goal"]["instructionRef"],
            p2_request()["goal"]["instructionRef"],
        )
        # Replay with same key/body -> cached 201.
        status, replay = self.app.handle(
            "POST",
            "/v1/tasks",
            {"X-Actor": "actor:U7", "Idempotency-Key": "scenario-task-1"},
            json.dumps(body).encode(),
        )
        self.assertEqual(status, 201)
        self.assertEqual(replay, created)
        # Explicit current version and omitted version share the same digest.
        omitted = task_body(
            clientTaskId="scenario-task-omitted",
            scenarioPackId="frontend-change",
        )
        status, created2 = self.app.handle(
            "POST",
            "/v1/tasks",
            {"X-Actor": "actor:U7", "Idempotency-Key": "scenario-task-2"},
            json.dumps(omitted).encode(),
        )
        self.assertEqual(status, 201, created2)
        status, task2 = self.app.handle(
            "GET",
            "/v1/tasks/task-2",
            {"X-Actor": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(task2["scenarioPack"]["id"], "frontend-change")
        self.assertEqual(task2["scenarioPack"]["version"], "1.0.0")
        # Same key changed pack -> KEY_REUSED.
        changed = task_body(
            scenarioPackId="controlled-fix",
            scenarioPackVersion="1.0.0",
        )
        status, error = self.app.handle(
            "POST",
            "/v1/tasks",
            {"X-Actor": "actor:U7", "Idempotency-Key": "scenario-task-1"},
            json.dumps(changed).encode(),
        )
        self.assertEqual(status, 409)
        self.assertEqual(error["code"], "KEY_REUSED")
        # Move the task to a safe phase so P3 is allowed, then revise the
        # goal: the scenario origin remains unchanged.
        claim = self.service.claim_command(
            created["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        self.service.submit_receipt(
            created["commandId"],
            run_id=claim.run_id,
            epoch=claim.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        self.service.hold_task(
            "task-1",
            expected_rev=3,
            actor="actor:U7",
            idempotency_key="scenario-hold-for-p3",
        )
        status, revised = self.app.handle(
            "POST",
            "/v1/tasks/task-1/goals",
            {
                "X-Actor": "actor:U7",
                "Idempotency-Key": "scenario-p3",
            },
            json.dumps(
                {
                    "expectedTaskRev": "4",
                    "parentGoalVersion": "1",
                    "goal": copy.deepcopy(p2_request()["goal"]),
                    "reason": "replace template with edited goal",
                }
            ).encode(),
        )
        self.assertEqual(status, 202, revised)
        status, revised_task = self.app.handle(
            "GET",
            "/v1/tasks/task-1",
            {"X-Actor": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(revised_task["goalVersion"], "2")
        self.assertEqual(revised_task["scenarioPack"], task["scenarioPack"])
        # A task created without a pack is unchanged: null origin, no fields.
        plain = task_body(clientTaskId="plain-task")
        status, created3 = self.app.handle(
            "POST",
            "/v1/tasks",
            {"X-Actor": "actor:U7", "Idempotency-Key": "plain-task"},
            json.dumps(plain).encode(),
        )
        self.assertEqual(status, 201, created3)
        status, plain_task = self.app.handle(
            "GET",
            "/v1/tasks/task-3",
            {"X-Actor": "actor:U7"},
            b"",
        )
        self.assertIsNone(plain_task["scenarioPack"])
        status, plain_list = self.app.handle(
            "GET",
            "/v1/tasks",
            {"X-Actor": "actor:U7"},
            b"",
        )
        plain_item = next(
            item for item in plain_list["items"] if item["taskId"] == "task-3"
        )
        self.assertIsNone(plain_item["scenarioPackId"])
        self.assertIsNone(plain_item["scenarioPackVersion"])
        event = self.store.query_one(
            "SELECT payload_json FROM outbox WHERE event_type='TaskCreated' "
            "AND task_id='task-3'"
        )
        self.assertNotIn("scenarioPackId", json.loads(event["payload_json"]))
        # The prefilled template goal (instructionRef == defaultInstruction)
        # is a valid P2 goal and reaches Q1/P0 as runnable instruction text.
        template_goal = copy.deepcopy(pack["goalTemplate"])
        status, created4 = self.app.handle(
            "POST",
            "/v1/tasks",
            {"X-Actor": "actor:U7", "Idempotency-Key": "template-goal-task"},
            json.dumps(
                task_body(
                    clientTaskId="template-goal-task",
                    goal=template_goal,
                    scenarioPackId="frontend-change",
                    scenarioPackVersion="1.0.0",
                )
            ).encode(),
        )
        self.assertEqual(status, 201, created4)
        status, template_task = self.app.handle(
            "GET",
            f"/v1/tasks/{created4['taskId']}",
            {"X-Actor": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            template_task["goal"]["instructionRef"],
            pack["defaultInstruction"],
        )
        self.assertEqual(
            template_task["goal"]["instructionRef"],
            pack["goalTemplate"]["instructionRef"],
        )
        self.assertFalse(
            template_task["goal"]["instructionRef"].startswith("scenario:")
        )

    def test_task_creation_pack_errors_and_version_validation(self):
        before = self.db_fingerprint()
        cases = [
            (
                {"scenarioPackId": "missing-pack"},
                404,
                "NOT_FOUND",
            ),
            (
                {"scenarioPackId": "frontend-change", "scenarioPackVersion": "2.0.0"},
                409,
                "SCENARIO_PACK_VERSION_MISMATCH",
            ),
            (
                {"scenarioPackId": "frontend-change", "scenarioPackVersion": "bad"},
                409,
                "SCENARIO_PACK_VERSION_MISMATCH",
            ),
            (
                {"scenarioPackVersion": "1.0.0"},
                400,
                "INVALID_REQUEST",
            ),
            ({"scenarioPackId": ""}, 400, "INVALID_REQUEST"),
            ({"scenarioPackId": "   "}, 400, "INVALID_REQUEST"),
            ({"scenarioPackId": 5}, 400, "INVALID_REQUEST"),
            ({"scenarioPackId": "frontend-change", "scenarioPackVersion": 5}, 400, "INVALID_REQUEST"),
            ({"scenarioPackId": "frontend-change", "scenarioPackVersion": ""}, 400, "INVALID_REQUEST"),
            ({"scenarioPackId": "x" * 65}, 400, "INVALID_REQUEST"),
            ({"scenarioPackId": "frontend-change", "scenarioPackVersion": "x" * 65}, 400, "INVALID_REQUEST"),
            ({"scenarioPackId": "bad\x00id"}, 400, "INVALID_REQUEST"),
        ]
        for index, (extra, expected_status, expected_code) in enumerate(cases):
            with self.subTest(extra=extra):
                body = task_body(clientTaskId=f"bad-pack-{index}")
                body.update(extra)
                status, error = self.app.handle(
                    "POST",
                    "/v1/tasks",
                    {
                        "X-Actor": "actor:U7",
                        "Idempotency-Key": f"bad-pack-key-{index}",
                    },
                    json.dumps(body).encode(),
                )
                self.assertEqual(status, expected_status, error)
                self.assertEqual(error["code"], expected_code)
        self.assertEqual(self.db_fingerprint(), before)
        # Version mismatch through the service also raises the clear code.
        with self.assertRaises(Conflict) as mismatch:
            self.service.create_task(
                project_id="P9",
                creator="actor:U7",
                client_task_id="direct-mismatch",
                goal=p2_request()["goal"],
                node_id="N3",
                harness="codex",
                mode="MANAGED_WRITE",
                capability_ref="K1",
                sop_ref="timeline-change@1",
                idempotency_key="direct-mismatch",
                scenario_pack_id="frontend-change",
                scenario_pack_version="9.0.0",
            )
        self.assertEqual(mismatch.exception.code, "SCENARIO_PACK_VERSION_MISMATCH")
        self.assertEqual(mismatch.exception.status, 409)
        with self.assertRaises(NotFound):
            self.service.create_task(
                project_id="P9",
                creator="actor:U7",
                client_task_id="direct-missing",
                goal=p2_request()["goal"],
                node_id="N3",
                harness="codex",
                mode="MANAGED_WRITE",
                capability_ref="K1",
                sop_ref="timeline-change@1",
                idempotency_key="direct-missing",
                scenario_pack_id="missing-pack",
            )
        with self.assertRaises(ValidationError):
            self.service.create_task(
                project_id="P9",
                creator="actor:U7",
                client_task_id="direct-version-only",
                goal=p2_request()["goal"],
                node_id="N3",
                harness="codex",
                mode="MANAGED_WRITE",
                capability_ref="K1",
                sop_ref="timeline-change@1",
                idempotency_key="direct-version-only",
                scenario_pack_version="1.0.0",
            )
        # Explicit current version + same key as an omitted-version request?
        # Different keys here; both resolve the same stored version.
        status, created = self.app.handle(
            "POST",
            "/v1/tasks",
            {"X-Actor": "actor:U7", "Idempotency-Key": "explicit-version"},
            json.dumps(
                task_body(
                    clientTaskId="explicit-version",
                    scenarioPackId="read-only-query",
                    scenarioPackVersion="1.0.0",
                )
            ).encode(),
        )
        self.assertEqual(status, 201, created)
        status, task = self.app.handle(
            "GET",
            "/v1/tasks/task-1",
            {"X-Actor": "actor:U7"},
            b"",
        )
        self.assertEqual(task["scenarioPack"]["id"], "read-only-query")
        self.assertEqual(task["scenarioPack"]["version"], "1.0.0")

    def test_custom_pack_origin_snapshot_stable_and_version_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            write_pack(
                directory,
                "custom.json",
                custom_pack(pack_id="custom-pack", version="1.0.0"),
            )
            db_path = Path(tmp) / "coordinator.sqlite"
            store = SqliteStore(str(db_path))
            clock = FakeClock()
            service = TaskService(
                store,
                clock=clock,
                ids=SequenceIdGenerator(),
                scenario_packs_dir=directory,
            )
            status, created = CoordinatorApp(service).handle(
                "POST",
                "/v1/tasks",
                {"X-Actor": "actor:U7", "Idempotency-Key": "custom-origin"},
                json.dumps(
                    task_body(
                        clientTaskId="custom-origin",
                        scenarioPackId="custom-pack",
                    )
                ).encode(),
            )
            self.assertEqual(status, 201, created)
            old_pack = service.get_scenario_pack("custom-pack")
            task1 = service.get_task("task-1")
            self.assertEqual(
                task1["scenarioPack"],
                {
                    "id": "custom-pack",
                    "version": "1.0.0",
                    "name": old_pack["name"],
                    "riskLevel": old_pack["riskLevel"],
                    "templateDigest": old_pack["templateDigest"],
                },
            )
            store.close()

            # Deploy a new pack version and reload the service on the same DB.
            write_pack(
                directory,
                "custom.json",
                custom_pack(
                    pack_id="custom-pack",
                    version="2.0.0",
                    name="Custom pack v2",
                    riskLevel="HIGH",
                    goalTemplate=custom_goal_template("custom-pack", "2.0.0"),
                ),
            )
            store2 = SqliteStore(str(db_path))
            self.addCleanup(store2.close)
            service2 = TaskService(
                store2,
                clock=clock,
                scenario_packs_dir=directory,
            )
            app2 = CoordinatorApp(service2)
            old_task = service2.get_task("task-1")
            # Origin snapshot stays at the version/template used at creation.
            self.assertEqual(
                old_task["scenarioPack"],
                task1["scenarioPack"],
            )
            # Requesting the old version now mismatches the loaded version.
            status, error = app2.handle(
                "POST",
                "/v1/tasks",
                {"X-Actor": "actor:U7", "Idempotency-Key": "custom-old-version"},
                json.dumps(
                    task_body(
                        clientTaskId="custom-old-version",
                        scenarioPackId="custom-pack",
                        scenarioPackVersion="1.0.0",
                    )
                ).encode(),
            )
            self.assertEqual(status, 409)
            self.assertEqual(error["code"], "SCENARIO_PACK_VERSION_MISMATCH")
            # Omitting version resolves the newly loaded version.
            status, new_created = app2.handle(
                "POST",
                "/v1/tasks",
                {"X-Actor": "actor:U7", "Idempotency-Key": "custom-new-version"},
                json.dumps(
                    task_body(
                        clientTaskId="custom-new-version",
                        scenarioPackId="custom-pack",
                    )
                ).encode(),
            )
            self.assertEqual(status, 201, new_created)
            new_task = service2.get_task(new_created["taskId"])
            self.assertEqual(
                new_task["scenarioPack"]["version"],
                "2.0.0",
            )
            self.assertEqual(
                new_task["scenarioPack"]["name"],
                "Custom pack v2",
            )
            self.assertNotEqual(
                new_task["scenarioPack"]["templateDigest"],
                old_task["scenarioPack"]["templateDigest"],
            )

    def test_audit_export_includes_scenario_pack_origin(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "coordinator.sqlite"
            store = SqliteStore(str(db_path))
            clock = FakeClock()
            service = TaskService(
                store,
                clock=clock,
                ids=SequenceIdGenerator(),
            )
            app = CoordinatorApp(service)
            status, created = app.handle(
                "POST",
                "/v1/tasks",
                {"X-Actor": "actor:U7", "Idempotency-Key": "audit-scenario"},
                json.dumps(
                    task_body(
                        clientTaskId="audit-scenario",
                        scenarioPackId="controlled-fix",
                    )
                ).encode(),
            )
            self.assertEqual(status, 201, created)
            pack = service.get_scenario_pack("controlled-fix")
            store.close()
            bundle = export_audit_bundle(str(db_path))
            self.assertTrue(verify_bundle_digest(bundle))
            self.assertEqual(
                bundle["bundleDigest"],
                compute_bundle_digest(bundle),
            )
            task_bundle = bundle["tasks"][0]
            self.assertEqual(
                task_bundle["task"]["scenarioPack"],
                {
                    "id": "controlled-fix",
                    "version": "1.0.0",
                    "name": pack["name"],
                    "riskLevel": pack["riskLevel"],
                    "templateDigest": pack["templateDigest"],
                },
            )
            created_events = [
                event
                for event in task_bundle["taskEvents"]
                if event["eventType"] == "TaskCreated"
            ]
            self.assertEqual(len(created_events), 1)
            self.assertEqual(
                created_events[0]["payload"]["scenarioPackId"],
                "controlled-fix",
            )
            self.assertEqual(
                created_events[0]["payload"]["scenarioPackVersion"],
                "1.0.0",
            )

    def test_migration_014_columns_and_upgrade(self):
        columns = {
            row["name"]
            for row in self.store.query_all("PRAGMA table_info(tasks)")
        }
        for column in (
            "scenario_pack_id",
            "scenario_pack_version",
            "scenario_pack_name",
            "scenario_pack_risk_level",
            "scenario_pack_template_digest",
        ):
            self.assertIn(column, columns)
        self.assertEqual(
            self.store.query_one(
                "SELECT version FROM schema_migrations WHERE version = 14"
            )["version"],
            14,
        )
        # Upgrade an existing 001-013 database.
        import sqlite3

        migrations = Path(__file__).resolve().parents[1] / "migrations"
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "old.sqlite"
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            for index in range(1, 14):
                migration = next(migrations.glob(f"{index:03d}_*.sql"))
                conn.executescript(migration.read_text())
                conn.execute(
                    "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                    (index, "2026-01-01T00:00:00Z"),
                )
            conn.commit()
            conn.close()
            upgraded = SqliteStore(str(db_path))
            self.addCleanup(upgraded.close)
            self.assertIn(
                "scenario_pack_id",
                {
                    row["name"]
                    for row in upgraded.query_all("PRAGMA table_info(tasks)")
                },
            )
            self.assertEqual(
                upgraded.query_one(
                    "SELECT version FROM schema_migrations WHERE version = 14"
                )["version"],
                14,
            )


if __name__ == "__main__":
    unittest.main()
