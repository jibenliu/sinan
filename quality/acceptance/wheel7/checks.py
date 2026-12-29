"""Planning and local self-check regressions without a browser."""

import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from node.verification.probes import _qualify
from services.coordinator.acceptance.evaluation.comparison import compare
from services.coordinator.acceptance_planning.controls import control_examples, validate_controls

from . import TRACE, settings


class RegisteredTrace(unittest.TestCase):
    def setUp(self):
        config, request = settings()
        self.catalog = config["catalog"]
        self.controls = config["controls"]
        self.contract = {"criteria": request["criteria"]}
        self.check = self.contract["criteria"][-1]["checks"][0]
        self.fixture = self.catalog["fixtures"][self.check["inputs"]["fixture"]]
        self.pair = self.controls[self.check["id"]]

    def test_unrelated_negative_is_not_a_valid_self_check(self):
        negative = deepcopy(self.pair["positive"])
        negative[1]["hit"] = False
        self.pair["negative"] = negative
        gaps = validate_controls(self.contract, self.catalog, self.controls)
        self.assertEqual(gaps, [{"code": "CONTROL_MISMATCH", "checkId": self.check["id"], "control": "negative"}])
        case = {"check": self.check, "fixture": self.fixture, "job": {}}
        observations = [{"trace": [{"evidence": {
            "navigation": {}, "interactionTrail": value, "screenshot": "PNG",
        }}]} for value in self.pair.values()]
        with patch("node.verification.probes.execute", return_value=observations):
            control = _qualify([case], Path("."), True)[self.check["id"]]
        self.assertEqual(control["negative"]["reasonCode"], "INTERACTION_MISMATCH")
        self.assertFalse(control["qualified"])
        self.assertEqual(control["control"]["negative"], "UNDETECTED")

    def test_strict_observations_and_independent_examples(self):
        example = control_examples(TRACE, self.fixture)
        example["positive"][1]["hit"] = 1
        self.assertIs(self.fixture["allowedEvents"][1][0]["hit"], True)
        self.assertIs(example["negative"][1]["hit"], True)
        for value, status in [
            (example["positive"], "FAIL"),
            (self.pair["positive"][:-1], "UNKNOWN"),
            (list(reversed(self.pair["positive"])), "UNKNOWN"),
        ]:
            with self.subTest(status=status):
                result = compare(self.check, self.fixture, {"status": "PASS", "value": value})
                self.assertEqual(result["status"], status)
