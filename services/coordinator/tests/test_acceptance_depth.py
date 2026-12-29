"""T09–T11, T21, T35. Independent advice never supplies missing evidence or a vote."""
from __future__ import annotations

import unittest
from copy import deepcopy
from unittest.mock import patch

from ..acceptance import attempts, review
from ..acceptance.boundary import loads
from ..acceptance.depth import review_depth, review_questions
from ..acceptance.evaluation import EvaluationError, evaluate
from ..service import TaskService
from ..service.types import Forbidden, Principal, SequenceIdGenerator, ServiceError
from ..sops import canonical_json, sha256_digest
from ..store import SqliteStore
from .acceptance_fixture import creation, heartbeat, project, request
from .helpers import FakeClock
from .test_acceptance_evaluation import observation, transcript


def _review(args):
    report = evaluate(**args)
    original = deepcopy(report)
    advice = review_depth(sample=args["sample"], catalog=args["catalog"], report=report)
    assert report == original
    return report, advice


class DepthReviewTests(unittest.TestCase):
    def test_target_mutations_and_real_candidate_frames_are_separate(self):
        for name in ("wheel", "pagination", "paid-export"):
            with self.subTest(name=name):
                args = transcript(name)
                before = deepcopy(args)
                report, advice = _review(args)
                self.assertEqual(args, before)
                self.assertEqual(advice["counterexamples"]["counts"]["DETECTED"], len(report["controls"]))
                self.assertTrue(advice["advisoryOnly"])
                self.assertEqual(advice["externalModelCalls"], 0)
                self.assertEqual(advice["humanQuestionIds"], [])
                if name == "wheel":
                    candidate = {ref for t in report["methodTrace"] if t["workspaceRev"] == "W1"
                                 for ref in t["evidenceIds"]}
                    self.assertEqual(len(advice["visual"]), 6)
                    for frame in advice["visual"]:
                        self.assertEqual(frame["viewport"], [390, 844])
                        self.assertTrue(frame["frameIds"])
                        self.assertLess(set(frame["frameIds"]), candidate)
                    self.assertEqual(advice["visual"][-1]["edgeDistanceDeg"], 30)
                    self.assertEqual(advice["visual"][-1]["sourceRef"], "req:wheel:1#p1")

    def test_timeout_unrelated_failure_and_equivalent_mutation_never_qualify(self):
        for change, category in (
            ({"reasonCode": "NO_MOTION"}, "UNDETECTED"),
            ({"value": None, "reasonCode": "STEP_TIMEOUT", "status": "UNKNOWN"}, "UNAVAILABLE"),
            ({"value": {"rotation": 210, "display": "月亮"}}, "EQUIVALENT"),
        ):
            with self.subTest(category=category):
                args = transcript("wheel")
                args["bundle"]["controlDetails"]["wheel.pointer.agrees"]["negative"].update(change)
                report, advice = _review(args)
                self.assertFalse(report["eligible"])
                self.assertIn("SELF_CHECK_FAILED", report["blockers"])
                self.assertEqual(advice["counterexamples"]["counts"][category], 1)
                self.assertEqual(advice["counterexamples"]["counts"]["DETECTED"], 1)

    def test_mixed_failure_and_gap_keep_both_causes_but_advisory_cannot_veto(self):
        fault = observation("wheel.pointer.agrees", {"rotation": 210, "display": "太阳"}, "FAIL", "PRIZE_MISMATCH")
        args = transcript("wheel", overrides={("wheel.pointer.agrees", "W1"): fault})
        missing = args["bundle"]["checks"].pop(0)
        report, advice = _review(args)
        self.assertEqual(report["outcome"], "FAIL")
        self.assertFalse(report["eligible"])
        self.assertEqual(report["summary"]["unknown"], ["wheel.motion/trial-1"])
        self.assertTrue(advice["semantic"][0]["uncertain"])
        self.assertFalse(advice["visual"][-1]["agrees"])
        self.assertFalse(advice["semantic"][0]["evidenceIds"])
        self.assertEqual(advice["visual"][0]["observation"], "FRAME_UNAVAILABLE")
        args["bundle"]["checks"].insert(0, missing)
        args["sample"]["contract"]["criteria"][1]["required"] = False
        report, advice = _review(args)
        self.assertTrue(report["eligible"])
        self.assertEqual(report["summary"]["required"]["passed"], 1)
        self.assertEqual(report["summary"]["advisory"]["failed"], 1)
        self.assertEqual(advice["semantic"][-1]["candidate"], "FAIL")

    def test_duplicate_and_model_submissions_rejected_before_depth_review(self):
        for code in ("DUPLICATE_CHECK", "UNTRUSTED_SOURCE"):
            args = transcript("wheel")
            checks = args["bundle"]["checks"]
            if code == "DUPLICATE_CHECK":
                checks.append(checks[0])
            else:
                checks[0]["source"] = "MODEL"
            with self.assertRaises(EvaluationError) as error:
                _review(args)
            self.assertEqual(error.exception.code, code)

    def test_local_semantic_disagreement_freezes_human_questions(self):
        args = transcript("wheel")
        sample = args["sample"]
        sample["requirement"] = "转盘指针指向的文案应美观，动效要流畅。\n批量写入之前不得导出。"
        contract = sample["contract"]
        question = {"id": "existing", "sourceRef": "req:wheel:1#p1", "requiresHuman": True, "text": "请确认。"}
        with patch("socket.socket.connect", side_effect=AssertionError("network call")):
            questions = review_questions(sample["requirement"], contract, {"reviewQuestions": [question]})
            self.assertEqual(questions[0], question)
            self.assertTrue(all(q["requiresHuman"] for q in questions))
            contract["reviewQuestions"] = questions
            _, advice = _review(args)
        self.assertEqual({r["code"] for r in advice["risks"]},
                         {"SUBJECTIVE", "IMPACT", "DISPUTE", "UNCOVERED"})
        self.assertEqual(advice["risks"][-1]["sourceRef"], "req:wheel:1#p2")
        self.assertEqual(advice["humanQuestionIds"], [q["id"] for q in questions])


class HumanReviewTests(unittest.TestCase):
    def test_questions_are_mandatory_for_each_independent_human_vote(self):
        db = SqliteStore()
        self.addCleanup(db.close)
        args = transcript("paid-export")
        sample = args["sample"]
        config = project()
        config["effectivePolicy"]["requiredApprovals"] = 2
        config["reviewQuestions"] = review_questions(sample["requirement"], sample["contract"],
                                                     {"requireDepthReview": True})
        service = TaskService(db, clock=FakeClock(), ids=SequenceIdGenerator(), acceptance_projects={"P9": config})
        service.heartbeat("N3", device_version="demo@1", capabilities=heartbeat(config)["capabilities"],
                          current_lease={}, last_cursor="0", project_id="P9", harness="codex", capability_ref="K1")
        api, author = service.acceptance, Principal("alice")
        preview = api.preview(author, {**request(), "criteria": sample["contract"]["criteria"],
                                       "requirementRef": sample["contract"]["requirementRef"],
                                       "methodProposal": sample["methodProposal"]})
        task = api.create(author, creation(preview), "create")
        service.claim_command("cmd-1", node_id="N3", capability_ref="K1")
        service.submit_receipt("cmd-1", run_id="run-1", epoch=1, receipt_seq="1", status="APPLIED")
        registration = {
            "goalVersion": "1", "planRef": "S1", "activationRef": "cmd-1", "epoch": 1,
            "contractDigest": task["contractDigest"], "baselineDigest": sha256_digest("baseline"),
            "candidateDigest": sha256_digest("candidate"), "artifactRef": "sealed", "workspaceRev": "W1",
        }
        attempt = attempts.register(api, "N3", "run-1", {**registration, "expectedTaskRev": 3,
                                                        "methodProposal": preview["methodProposal"]}, "register")
        bundle = loads(canonical_json(args["bundle"]).replace("va-7:", attempt["attemptId"] + ":"))
        result = attempts.settle(api, "verify-local", "run-1", {
            **registration, **bundle, "attemptId": attempt["attemptId"],
            "verificationPlanDigest": attempt["verificationPlanDigest"],
        }, "verify")
        approval_id = result["approvalId"]
        ticket = service.get_approval(approval_id)
        vote = {
            "choice": "ACCEPT", "boundDigest": ticket["boundDigest"], "expectedTaskRev": int(ticket["taskRev"]),
            "expectedApprovalRev": int(ticket["approvalRev"]), "attemptId": attempt["attemptId"],
            "contractDigest": task["contractDigest"], "reportDigest": result["reportDigest"],
        }
        for reviewer in (Principal("bob"), Principal("carol")):
            with self.assertRaises(ServiceError) as missing:
                review.decide(api, reviewer, approval_id, vote, "no-answer")
            self.assertEqual(missing.exception.code, "REVIEW_REQUIRED")
            complete = {**vote, "reviewAnswers": [{"id": q["id"], "answer": True}
                                                 for q in preview["contract"]["reviewQuestions"]]}
            with self.assertRaises(Forbidden):
                review.decide(api, author, approval_id, complete, "self")
            signed = review.decide(api, reviewer, approval_id, complete, "vote")
            vote["expectedApprovalRev"] = int(signed["approvalRev"])
            if reviewer.subject == "bob":
                self.assertEqual(signed["approvalsRemaining"], 1)
        self.assertEqual(signed["taskPhase"], "DONE")
        self.assertEqual([r["origin"] for r in db.query_all("SELECT origin FROM acceptance_decision_details")],
                         ["HUMAN", "HUMAN"])

        receipt = {
            "taskId": task["taskId"], "projectId": "P9", "status": "EXPORTED", "reasonCode": "EXPORTED",
            "manifestDigest": registration["candidateDigest"], "baselineDigest": registration["baselineDigest"],
            "markerDigest": sha256_digest("local marker"), "fileCount": 1, "deletedCount": 0,
        }
        for field in ("baselineDigest", "manifestDigest"):
            with self.subTest(field=field), self.assertRaises(ServiceError) as mismatch:
                service.record_output_receipt("N3", "run-1", {**receipt, field: sha256_digest("unverified")})
            self.assertEqual(mismatch.exception.code, "OUTPUT_CANDIDATE_MISMATCH")
        self.assertNotIn("outputReceipt", service.get_task(task["taskId"]))
        accepted = service.record_output_receipt("N3", "run-1", receipt)
        self.assertEqual(service.get_task(task["taskId"])["outputReceipt"], accepted)
