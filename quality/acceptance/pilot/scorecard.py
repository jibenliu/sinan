"""Synthetic, offline E1–E4 review. Decisions are advisory and never change configuration."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from math import ceil
from statistics import median

from services.coordinator.acceptance.boundary import freeze
from services.coordinator.sops import sha256_digest
from services.coordinator.tests.acceptance_fixture import example, project


@dataclass(frozen=True)
class Effort:
    delivery_s: int
    human_s: int
    interventions: int
    setup_s: int
    clarifications: int


@dataclass(frozen=True)
class Audit:
    reviewer: str
    requirement_ref: str
    reproduction_ref: str
    meets_requirement: bool


@dataclass(frozen=True)
class Attempt:
    queue_ms: int
    verification_ms: int
    model_calls: int
    material_bytes: int


@dataclass(frozen=True)
class Trial:
    task_id: str
    contract_digest: str
    candidate_digest: str
    task_type: str
    method_origin: str
    version: str
    baseline: Effort
    pilot: Effort
    required: tuple[tuple[str, str], ...]
    attempts: tuple[Attempt, ...]
    first: str
    accepted: bool
    audit: Audit | None = None
    complaints: int = 0
    checked_fails: int = 0
    false_rejects: int = 0
    automatic_reworks: int = 0
    eligible_in_budget: bool = False
    new_regressions: int = 0
    handoff: bool = False
    unfamiliar: bool = False
    added_template: bool = False

    @property
    def stratum(self):
        return self.task_type, self.method_origin, self.version


def ratio(numerator, denominator):
    return {'numerator': numerator, 'denominator': denominator,
            'value': numerator / denominator if denominator else None}


def distribution(values):
    ordered = sorted(values)
    return {'n': len(ordered), 'median': median(ordered) if ordered else None,
            'p95': ordered[ceil(.95 * len(ordered)) - 1] if ordered else None}


def unique_trials(rows):
    unique = {}
    for row in rows:
        key = row.task_id, row.contract_digest, row.candidate_digest
        if not all(key + row.stratum) or unique.setdefault(key, row) != row:
            raise ValueError('missing binding or conflicting duplicate observation')
        if row.first not in {'NOT_STARTED', 'RUNNING', 'CANCELLED', 'ELIGIBLE', 'INELIGIBLE'}:
            raise ValueError('invalid first attempt')
        if bool(row.attempts) != (row.first != 'NOT_STARTED'):
            raise ValueError('first attempt status does not match recorded attempts')
        if not row.required or len(dict(row.required)) != len(row.required) or any(
            not name or status not in {'PASS', 'FAIL', 'UNKNOWN'} for name, status in row.required
        ):
            raise ValueError('invalid required items')
        if not 0 <= row.false_rejects <= row.checked_fails:
            raise ValueError('invalid false rejection count')
        if row.audit and (not all((row.audit.reviewer, row.audit.requirement_ref, row.audit.reproduction_ref))
                          or type(row.audit.meets_requirement) is not bool):
            raise ValueError('audit needs a reviewer, requirement, reproduction and finding')
        if not row.accepted and row.audit:
            raise ValueError('acceptance audits only apply to accepted tasks')
        if row.eligible_in_budget and not row.automatic_reworks:
            raise ValueError('no automatic rework authorization consumed')
        counts = [row.complaints, row.automatic_reworks, row.new_regressions, row.checked_fails, row.false_rejects]
        for effort in (row.baseline, row.pilot, *row.attempts):
            counts.extend(asdict(effort).values())
        if any(type(n) is not int or n < 0 for n in counts):
            raise ValueError('invalid cost or count')
    return list(unique.values())


def metrics(rows):
    required = [status for row in rows for _, status in row.required]
    audits = [row.audit for row in rows if row.audit]
    reworked = [row for row in rows if row.automatic_reworks]
    unfamiliar = [row for row in rows if row.unfamiliar]
    attempts = [attempt for row in rows for attempt in row.attempts]
    return {
        'tasks': len(rows),
        'coverage': ratio(sum(s in {'PASS', 'FAIL'} for s in required), len(required)),
        'first_eligible': ratio(sum(r.first == 'ELIGIBLE' for r in rows),
                                sum(r.first != 'NOT_STARTED' for r in rows)),
        'in_progress': sum(r.first == 'RUNNING' for r in rows),
        'cancelled': sum(r.first == 'CANCELLED' for r in rows),
        'accepted': sum(r.accepted for r in rows),
        'false_acceptance': ratio(sum(not a.meets_requirement for a in audits), len(audits)),
        'complaints': sum(r.complaints for r in rows),
        'false_rejection': ratio(sum(r.false_rejects for r in rows), sum(r.checked_fails for r in rows)),
        'effective_rework': ratio(sum(r.eligible_in_budget for r in reworked), len(reworked)),
        'mean_reworks': ratio(sum(r.automatic_reworks for r in reworked), len(reworked)),
        'new_regressions': sum(r.new_regressions for r in rows),
        'handoffs': sum(r.handoff for r in rows),
        'unfamiliar_verified': ratio(sum(bool(r.audit and r.audit.meets_requirement and
                                              not r.added_template) for r in unfamiliar), len(unfamiliar)),
        'resources': {field: distribution(getattr(a, field) for a in attempts)
                      for field in Attempt.__annotations__},
        'paired_change': {field: distribution(getattr(r.pilot, field) - getattr(r.baseline, field)
                                            for r in rows) for field in Effort.__annotations__},
    }


PROJECT_STOPS = {'WRONG_AUTO_FINAL', 'UNAUTHORIZED', 'DUPLICATE_WRITE', 'CROSS_CANDIDATE',
                 'EVIDENCE_LEAK', 'UNKNOWN_EFFECT'}


def pauses(events):
    """Replay one project's observations in time order. A triggered stop stays latched."""
    stops, methods, streaks = set(), set(), {}
    for method, reason in events:
        if reason in PROJECT_STOPS:
            stops.add(reason)
        elif reason in {'PASS', 'FAIL', 'OTHER_UNKNOWN', 'ENV_UNKNOWN'} and method:
            streaks[method] = streaks.get(method, 0) + 1 if reason == 'ENV_UNKNOWN' else 0
            if streaks[method] >= 3:
                methods.add(method)
        else:
            raise ValueError('unknown incident or missing method')
    return {'pause_project_automation': sorted(stops), 'pause_methods_and_alert': sorted(methods)}


PREREQUISITES = {
    'E1': {'B4', 'REFERENCE_DEPLOYMENT', 'ONE_PROJECT_AUTHORIZED'},
    'E2': {'E1', 'C3', 'SAME_SCOPE', 'REWORK_AUTHORIZED'},
    'E3': {'E1', 'C', 'D', 'T21', 'T22', 'T24', 'T25', 'T26', 'T36', 'PERSONAL_AUTHORIZED',
           'POLICY_TRACEABLE', 'REVOCABLE', 'NO_HUMAN_QUESTION', 'NO_TEAM_QUORUM', 'CRITICAL_CLOSED'},
    'E4': {'E1', 'RISK_REVIEW', 'ALL_CREATION_ROUTES', 'GITHUB_IMPORT'},
}


def decisions(summary, verified, alerts):
    """Conservative review criteria for this fixture, never an enable or resume action."""
    results = {}
    for step, needs in PREREQUISITES.items():
        gaps = needs.difference(verified)
        audit = summary['false_acceptance']
        if step != 'E1':
            if not audit['denominator']:
                gaps.add('INDEPENDENT_AUDIT')
            if audit['numerator'] or summary['new_regressions'] or summary['coverage']['value'] != 1:
                gaps.add('QUALITY_REVIEW')
        if step == 'E2' and not summary['effective_rework']['numerator']:
            gaps.add('REWORK_IMPROVEMENT')
        if step in {'E2', 'E4'}:
            changes = [v['median'] for v in summary['paired_change'].values()]
            if not summary['tasks'] or max(changes) > 0 or min(changes) >= 0:
                gaps.add('PAIRED_BENEFIT')
        if step != 'E1' and alerts['pause_methods_and_alert']:
            gaps.add('METHOD_REVIEW')
        if step != 'E1' and alerts['pause_project_automation']:
            state = 'PAUSE_AND_RECONCILE'
        elif gaps:
            state = 'ISOLATED_ONLY' if step == 'E1' else 'KEEP_MANUAL'
        else:
            state = 'REVIEW_ONLY'
        results[step] = {'state': state, 'missing': sorted(gaps)}
    return results


def scorecard(rows, *, project_id, window, verified=frozenset(), events=()):
    """One project, one window. Each row compares the same task before and after."""
    rows = unique_trials(rows)
    groups = {}
    for row in rows:
        groups.setdefault(row.stratum, []).append(row)
    alerts = pauses(events)
    totals = metrics(rows)
    strata = [{'type': kind, 'origin': origin, 'version': version, **metrics(group)}
              for (kind, origin, version), group in groups.items()]
    # A strong method cannot supply missing evidence or offset a slower method.
    decisions_by_step = decisions(totals, verified, alerts)
    for group in strata:
        for step, local in decisions(group, verified, alerts).items():
            project_step = decisions_by_step[step]
            if local['state'] == 'KEEP_MANUAL':
                project_step['state'] = 'KEEP_MANUAL'
                project_step['missing'] = sorted(set(project_step['missing'] + local['missing']))
    return {
        'source': 'synthetic-example', 'project': project_id, 'window': window,
        'observations': [asdict(row) for row in rows],
        'strata': strata, 'totals': totals, 'alerts': alerts, 'decisions': decisions_by_step,
    }


def samples():
    """Illustrative inputs for arithmetic tests. None of the timings are measurements."""
    fixtures = (
        ('wheel', Effort(600, 150, 3, 25, 1), Effort(470, 115, 2, 15, 1)),
        ('pagination', Effort(650, 160, 4, 35, 2), Effort(590, 135, 3, 35, 2)),
        ('paid-export', Effort(810, 180, 4, 90, 2), Effort(680, 125, 2, 50, 1)),
    )
    for index, (name, before, after) in enumerate(fixtures):
        sample = example(name)
        contract = sample['contract']
        frozen = freeze(sample, project(name)['catalog'])
        audit = Audit('fixture-reviewer', contract['requirementRef'], 'synthetic/' + name, True)
        yield Trial(
            'demo-' + name, frozen.contract_digest, sha256_digest({'synthetic': name}), name,
            sample['methodProposal']['origin'], contract['catalogVersion'], before, after,
            tuple((item['id'], 'PASS') for item in contract['criteria'] if item['required']),
            (Attempt(25 + index, 600 + index * 40, 0, 2048 + index),), 'ELIGIBLE', True,
            audit=audit if index != 2 else None, unfamiliar=name == 'paid-export',
        )


def example_card():
    return scorecard(samples(), project_id='P9', window='2026-12-22T09:00Z/2026-12-22T10:00Z')


if __name__ == '__main__':
    print(json.dumps(example_card(), ensure_ascii=False, indent=2))
