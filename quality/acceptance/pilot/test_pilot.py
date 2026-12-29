"""Fast offline checks. The Chrome and SQLite integration check is the package entry point."""
import hashlib
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from quality.acceptance.pilot.drill import check_materials
from quality.acceptance.pilot.scorecard import (
    PREREQUISITES, PROJECT_STOPS, Attempt, distribution, pauses, samples, scorecard,
)


def card(rows, **kwargs):
    return scorecard(rows, project_id='P9', window='synthetic-hour', **kwargs)


class MetricsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.wheel, cls.page, cls.export = samples()

    def test_audit_and_denominators(self):
        bad = replace(self.page, audit=replace(self.page.audit, meets_requirement=False))
        unchecked = replace(self.export, complaints=2)
        result = card([self.wheel, bad, bad, unchecked])
        totals = result['totals']
        self.assertEqual(totals['accepted'], 3)
        self.assertEqual(totals['false_acceptance'], {'numerator': 1, 'denominator': 2, 'value': .5})
        self.assertEqual(totals['complaints'], 2)
        self.assertIsNone(result['strata'][-1]['false_acceptance']['value'])
        self.assertIn('INDEPENDENT_AUDIT', result['decisions']['E3']['missing'])
        self.assertIn('QUALITY_REVIEW', result['decisions']['E3']['missing'])
        self.assertEqual(card([bad, replace(bad, candidate_digest='different')])['totals']['tasks'], 2)

    def test_no_samples_and_invalid_input(self):
        blank = card([])
        self.assertIsNone(blank['totals']['coverage']['value'])
        self.assertIsNone(blank['totals']['resources']['queue_ms']['median'])
        for invalid in (replace(self.wheel, complaints=1),
                        replace(self.page, audit=replace(self.page.audit, reproduction_ref='')),
                        replace(self.export, eligible_in_budget=True),
                        replace(self.export, attempts=(Attempt(0, 1, -1, 0),))):
            with self.subTest(task=invalid.task_id), self.assertRaises(ValueError):
                card([self.wheel, invalid])

    def test_unknown_fail_and_cancelled(self):
        failed = replace(self.wheel, required=(('A', 'FAIL'), ('B', 'UNKNOWN')), checked_fails=1,
                         false_rejects=1, accepted=False, audit=None, first='INELIGIBLE')
        cancelled = replace(self.page, first='CANCELLED', accepted=False, audit=None)
        running = replace(self.export, first='RUNNING', accepted=False)
        result = card([failed, running, cancelled])['totals']
        self.assertEqual(result['coverage'], {'numerator': 4, 'denominator': 5, 'value': .8})
        self.assertEqual(result['first_eligible']['denominator'], 3)
        self.assertEqual((result['in_progress'], result['cancelled']), (1, 1))
        self.assertEqual(result['false_rejection']['value'], 1)
        self.assertIsNone(result['false_acceptance']['value'])

    def test_rework_and_paired_cost(self):
        improved = replace(self.wheel, automatic_reworks=2, eligible_in_budget=True, first='INELIGIBLE')
        stalled = replace(self.page, automatic_reworks=1, handoff=True, new_regressions=1, first='INELIGIBLE')
        totals = card([improved, stalled])['totals']
        self.assertEqual(totals['effective_rework']['value'], .5)
        self.assertEqual(totals['mean_reworks']['value'], 1.5)
        self.assertEqual((totals['new_regressions'], totals['handoffs']), (1, 1))
        self.assertEqual(totals['paired_change']['delivery_s']['median'], -95)
        self.assertEqual(distribution(range(1, 21)), {'n': 20, 'median': 10.5, 'p95': 19})

    def test_review_only_even_with_all_prerequisites(self):
        all_proofs = set.union(*PREREQUISITES.values())
        improved = replace(self.wheel, automatic_reworks=1, eligible_in_budget=True, first='INELIGIBLE')
        result = card([improved], verified=all_proofs)['decisions']
        self.assertEqual({d['state'] for d in result.values()}, {'REVIEW_ONLY'})
        for step, proof in (('E1', 'REFERENCE_DEPLOYMENT'), ('E2', 'C3'), ('E3', 'REVOCABLE'),
                            ('E3', 'NO_TEAM_QUORUM'), ('E3', 'NO_HUMAN_QUESTION'), ('E3', 'PERSONAL_AUTHORIZED'),
                            ('E3', 'T36'), ('E4', 'GITHUB_IMPORT')):
            with self.subTest(proof=proof):
                gate = card([improved], verified=all_proofs - {proof})['decisions'][step]
                self.assertIn(proof, gate['missing'])
                self.assertNotEqual(gate['state'], 'REVIEW_ONLY')
        no_gain = replace(improved, pilot=improved.baseline)
        self.assertIn('PAIRED_BENEFIT', card([no_gain], verified=all_proofs)['decisions']['E2']['missing'])

    def test_incidents_immediately_pause_project(self):
        for stop in PROJECT_STOPS:
            with self.subTest(stop=stop):
                result = card([self.wheel], events=[('wheel', stop), ('wheel', 'PASS')])
                self.assertEqual(result['alerts']['pause_project_automation'], [stop])
                for step in ('E2', 'E3', 'E4'):
                    self.assertEqual(result['decisions'][step]['state'], 'PAUSE_AND_RECONCILE')

    def test_unknown_streaks_are_per_method_and_latched(self):
        failure = ('wheel@1', 'ENV_UNKNOWN')
        history = [failure, failure, ('wheel@1', 'OTHER_UNKNOWN'), failure, ('wheel@2', 'ENV_UNKNOWN'), failure]
        self.assertEqual(pauses(history)['pause_methods_and_alert'], [])
        alerts = pauses(history + [failure, ('wheel@1', 'PASS')])
        self.assertEqual(alerts['pause_methods_and_alert'], ['wheel@1'])
        self.assertEqual(alerts['pause_project_automation'], [])


class MaterialTests(unittest.TestCase):
    def test_missing_or_altered_material_is_not_available(self):
        with tempfile.TemporaryDirectory() as tmp:
            live = Path(tmp)
            folder = live / 'materials' / 'a1'
            (folder / 'proof').mkdir(parents=True)
            binding = dict(attemptId='a1', contractDigest='c1', candidateDigest='w1', verificationPlanDigest='p')
            (folder / 'submission.json').write_text(json.dumps(binding))
            item = dict(evidenceId='a1:0', byteSize=2, digest='sha256:' + hashlib.sha256(b'ok').hexdigest())
            report = dict(binding, evidence=[item])
            with self.assertRaisesRegex(AssertionError, 'unavailable'):
                check_materials(live, report)
            proof = folder / 'proof' / '0'
            proof.write_bytes(b'no')
            with self.assertRaisesRegex(AssertionError, 'altered'):
                check_materials(live, report)
            proof.write_bytes(b'ok')
            with self.assertRaisesRegex(AssertionError, 'candidateDigest'):
                check_materials(live, dict(report, candidateDigest='w2'))
