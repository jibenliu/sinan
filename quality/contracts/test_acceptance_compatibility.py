"""A-1 / T23 design checks. Runtime enforcement follows in A-2 and B."""

import json
import unittest
from pathlib import Path
from urllib.parse import urlsplit

import yaml


CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"


class AcceptanceCompatibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.matrix = json.loads((CONTRACTS / "acceptance/v1/compatibility.json").read_text())
        cls.routes = cls.matrix["legacyTaskRoutes"]
        cls.creation = cls.matrix["creation"]
        cls.api = yaml.safe_load((CONTRACTS / "api/v1/openapi.yaml").read_text())
        cls.schemas = cls.api["components"]["schemas"]

    def test_legacy_operations_match_the_coordinator_contract(self):
        prefix = urlsplit(self.api["servers"][0]["url"]).path
        routes = {"P1": self.matrix["nodeDiscovery"], **self.routes}
        routes.update({key: self.creation[key] for key in ("P2", "GH1")})
        for code, row in routes.items():
            with self.subTest(operation=code):
                method, path = row["request"].split()
                self.assertTrue(path.startswith(prefix + "/"))
                op = self.api["paths"][path.removeprefix(prefix)][method.lower()]
                self.assertEqual(op["operationId"].split("_")[0], code)

    def test_only_upgraded_peers_can_use_acceptance_routes(self):
        self.assertEqual(self.matrix["status"], "PROPOSED")
        self.assertEqual(self.matrix["contractVersion"], "acceptance/v1")
        servers = self.matrix["routesByServer"]
        for server in ("LEGACY", "ACCEPTANCE_V1"):
            self.assertEqual(servers[server]["legacyClient"], ["legacy"])
        self.assertEqual(servers["LEGACY"]["acceptanceClient"], ["legacy"])
        self.assertEqual(servers["ACCEPTANCE_V1"]["acceptanceClient"], ["legacy", "acceptance"])
        self.assertIs(self.matrix["acceptanceIntent"]["fallbackToLegacy"], False)
        self.assertIs(self.matrix["acceptanceIntent"]["legacyServerMayTakeOver"], False)

    def test_creation_cannot_bypass_required_policy_or_silently_downgrade(self):
        self.assertEqual(self.matrix["defaultProjectMode"], "OFF")
        self.assertEqual(set(self.creation), {"P2", "GH1", "acceptance"})
        for mode in ("OFF", "OPTIONAL", "REQUIRED"):
            with self.subTest(project=mode):
                for old in ("P2", "GH1"):
                    expected = "REJECT" if mode == "REQUIRED" else "LEGACY"
                    self.assertEqual(self.creation[old][mode], expected)
                expected = "REJECT" if mode == "OFF" else "ACCEPTANCE_V1"
                self.assertEqual(self.creation["acceptance"][mode], expected)
        self.assertEqual(self.matrix["requiredP2Error"], {
            "status": 409, "code": "ACCEPTANCE_CONTRACT_REQUIRED"
        })

    def test_missing_draft_is_distinct_from_missing_verification(self):
        nodes = self.matrix["nodeDiscovery"]
        old = nodes["missingAcceptanceCapabilities"]
        self.assertEqual(old["nodeMode"], "LEGACY")
        self.assertIs(old["dispatchAcceptance"], False)
        self.assertCountEqual(nodes["draftUnavailable"]["visible"], ["AVAILABLE_TEMPLATES", "MANUAL_ENTRY"])
        self.assertIs(nodes["dedicatedTemplateRequired"], False)
        self.assertIs(nodes["uncoveredRequiredCheck"]["canCreate"], False)
        self.assertEqual(nodes["uncoveredRequiredCheck"]["createStatus"], 422)

    def test_stored_contract_controls_existing_tasks_independently_of_project_mode(self):
        mode = self.matrix["taskMode"]
        self.assertEqual(mode["missingReadField"], "LEGACY")
        self.assertEqual(mode["noContractHistory"], "LEGACY")
        self.assertEqual(mode["currentContract"], "ACCEPTANCE_V1")
        self.assertEqual(mode["missingCurrentWithHistory"], "BLOCK_AND_ALERT")
        for key, row in self.routes.items():
            self.assertEqual(row["LEGACY"], "UNCHANGED", key)

    def test_acceptance_writes_are_separate_and_old_writes_blocked(self):
        writes = {"P2": self.creation["acceptance"]["request"], **self.matrix["acceptanceWrites"]}
        self.assertEqual(set(writes), {"P2", "P3", "E2", "A3"})
        for code, new in writes.items():
            with self.subTest(operation=code):
                if code == "P2":
                    old = self.creation[code]["request"]
                else:
                    self.assertEqual(self.routes[code]["ACCEPTANCE_V1"], "REJECT")
                    old = self.routes[code]["request"]
                self.assertEqual(new, old.replace("POST /v1/", "POST /v1/acceptance/"))
        self.assertEqual(self.routes["P6"]["ACCEPTANCE_V1"]["CROSS_NODE"], "REJECT")

    def test_control_commands_still_require_an_applied_receipt(self):
        commands = self.routes["P4"]["ACCEPTANCE_V1"]
        supported = self.schemas["TaskCommandRequest"]["properties"]["kind"]["enum"]
        self.assertLessEqual(set(commands), set(supported))
        self.assertEqual(commands, {"REQUEST_STOP": "STOPPING", "CANCEL_RUN": "STOPPING"})
        cancel = self.matrix["cancellation"]
        statuses = self.schemas["ControlNativeReceipt"]["properties"]["status"]["enum"]
        self.assertIn(cancel["requiredControlReceipt"], statuses)
        self.assertEqual(cancel["requiredControlReceipt"], "APPLIED")
        self.assertEqual(cancel["confirmedPhase"], "CANCELLED")

    def test_correction_and_manual_open_cannot_bypass_final_approval(self):
        opening = self.routes["A1"]["ACCEPTANCE_V1"]
        kinds = self.schemas["ApprovalOpenRequest"]["properties"]["kind"]["enum"]
        self.assertCountEqual(opening, kinds)
        self.assertEqual(opening["CORRECTION"], "CORRECTION_ONLY")
        self.assertEqual(opening["FINAL"], "REJECT")
        final = self.matrix["finalApproval"]
        self.assertIs(final["requiresEligibleVerifierReport"], True)
        self.assertIs(final["correctionMayComplete"], False)
        self.assertIs(final["initialAutoAccept"], False)
        self.assertIs(final["reviewAnswersWhenRequired"], True)
        self.assertCountEqual(final["additionalDecisionFields"], [
            "attemptId", "contractDigest", "reportDigest"
        ])

    def test_summary_reads_preserve_parent_ids_and_unknown_evidence(self):
        self.assertEqual(self.routes["Q1"]["ACCEPTANCE_V1"], "MODE_AND_REPORT_REF")
        self.assertEqual(self.routes["Q9"]["ACCEPTANCE_V1"], "S60_S70_AND_REPORT_REF")
        self.assertEqual(self.routes["Q10"]["ACCEPTANCE_V1"], "PAGED_REQUIRED_PARENTS")
        projection = self.matrix["evidenceProjection"]
        schema = json.loads((CONTRACTS / "evidence/v1/bundle.schema.json").read_text())
        item = schema["properties"]["assertionResults"]["items"]
        self.assertIn("assertionId", item["required"])
        self.assertEqual(projection["assertionId"], "EXACT_REQUIRED_PARENT_ID")
        self.assertIn(projection["missingOrUnverifiable"], item["properties"]["status"]["enum"])
        self.assertEqual(projection["missingOrUnverifiable"], "UNKNOWN")
        self.assertIs(projection["includeChildren"], False)
        self.assertIs(projection["includeRecommendations"], False)
