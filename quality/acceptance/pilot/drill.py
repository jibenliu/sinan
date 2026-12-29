"""T25/T26. All services, identities, paths and tasks are local to a single replay."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from urllib.parse import quote

from clients.web.server import create_web_server
from clients.web.tests.web_cases.fixtures import http_request
from node.adapters.sync.http import CoordinatorHttpClient
from node.exploration import ProjectExplorer
from node.export_result import export_accepted_result
from node.runner import NodeRunner
from node.storage.sqlite.store import LocalNodeStore
from quality.acceptance.independent import FixtureWriter
from quality.acceptance.journeys import AUTHOR, REVIEWER
from quality.acceptance.live import ROOT, serve
from quality.acceptance.probes import write_fixture
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.audit_export import export_audit_bundle, verify_bundle_digest
from services.coordinator.identity import trusted_header_actor_resolver
from services.coordinator.operations import bundles, leases
from services.coordinator.operations.outbox import _insert_outbox
from services.coordinator.service import SequenceIdGenerator, TaskService
from services.coordinator.service.values import _iso
from services.coordinator.sops import sha256_digest
from services.coordinator.store import SqliteStore
from services.coordinator.tests.acceptance_fixture import creation, project, request
from services.coordinator.tests.helpers import FakeClock, create_task
from services.coordinator.tests.test_workspace_preview import all_pass_assertions


def check(ok, message):
    if not ok:
        raise AssertionError(message)


def source_digest():
    # HEAD can describe an older checkout. Record the actual local implementation.
    files = sorted(
        path
        for path in (ROOT / 'node' / 'export_result').rglob('*.py')
        if '__pycache__' not in path.parts
    )
    files.extend(sorted(
        path
        for path in (ROOT / 'clients/web/server').rglob('*.py')
        if '__pycache__' not in path.parts
    ))
    for directory in ('services/coordinator', 'node/verification', 'quality/acceptance/probes'):
        files.extend(p for p in (ROOT / directory).rglob('*') if 'tests' not in p.parts
                     and p.suffix in {'.py', '.mjs', '.sql', '.html', '.json'})
    return sha256_digest({str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files})


def seed_020(root, ids):
    """Use the legacy lease and E2 operations. The new service wrappers query 021."""
    with SqliteStore(root / '020.db', initialize=False) as db:
        for path in sorted((ROOT / 'services/coordinator/migrations').glob('*.sql')):
            version = int(path.name.partition('_')[0])
            if version > 20:
                break
            db.conn.executescript(path.read_text())
            db.conn.execute("INSERT OR IGNORE INTO schema_migrations VALUES (?, 'old')", (version,))
        check(db.query_one('SELECT max(version) v FROM schema_migrations')['v'] == 20, 'need schema 020')
        service = TaskService(db, clock=FakeClock(), ids=ids)
        created = create_task(service)
        now = service.clock.now()
        args = dict(ids=ids, write_outbox=_insert_outbox, now=now, now_text=_iso(now))
        with db.transaction() as conn:
            claim = leases.claim_command(
                conn, clock=service.clock, command_id=created.command_id, node_id='N3',
                capability_ref='K1', expected_epoch=None, **args,
            )
        service.submit_receipt(created.command_id, run_id=claim.run_id, epoch=claim.epoch,
                               receipt_seq='1', status='APPLIED')
        bundle = bundles.prepare_submit_bundle(
            run_id=claim.run_id, workspace_rev='W1', goal_version='1', plan_ref='S1',
            bundle_ref='B1', assertion_results=all_pass_assertions(), artifact_ref='artifact:W1',
            idempotency_key='legacy', workspace_preview=None,
        )
        with db.transaction() as conn:
            result = bundle.apply(conn, **args)
        approval = service.get_approval(result['approvalId'])
        check(approval['state'] == 'PENDING' and approval['kind'] == 'FINAL', 'legacy FINAL')
        with closing(sqlite3.connect(root / 'live/coordinator.db')) as copy:
            db.conn.backup(copy)
        return approval


def vote(approval, choice='ACCEPT'):
    return dict(choice=choice, boundDigest=approval['boundDigest'],
                expectedTaskRev=int(approval['taskRev']), expectedApprovalRev=int(approval['approvalRev']))


def web_call(web, path, body=None, *, actor=AUTHOR, key='sample', expected=200):
    headers = {**actor, 'Content-Type': 'application/json'}
    if body is not None:
        headers['Idempotency-Key'] = key
    status, _, raw = http_request(web, 'GET' if body is None else 'POST', '/api/v1/' + path,
                                  headers=headers, body=body)
    result = json.loads(raw)
    check(status == expected, f"{path} expected {expected}, received {status} ({result.get('code')})")
    return result


@contextmanager
def deployment(live, ids, settings):
    node, verifier = secrets.token_urlsafe(), secrets.token_urlsafe()
    with ExitStack() as stack:
        store = stack.enter_context(SqliteStore(live / 'coordinator.db'))
        api = TaskService(store, clock=FakeClock(), ids=ids, enforce_device_scope=True,
                          acceptance_projects={'P9': settings})
        app = CoordinatorApp(api, node_token_map={'N3': node}, verifier_token_map={'verify-local': verifier},
                             actor_resolver=trusted_header_actor_resolver())
        url = stack.enter_context(serve(create_server(app, host='127.0.0.1', port=0)))
        web = stack.enter_context(serve(create_web_server(
            url, host='127.0.0.1', port=0, identity_mode='trusted-header',
        )))
        yield api, url, web, node, verifier


def verify(live, url, verifier, attempt):
    """The verifier identity is outside the backed-up tree and absent from argv."""
    with tempfile.TemporaryDirectory(dir=live.parent) as tmp:
        identity = Path(tmp) / 'identity'
        identity.write_text(verifier)
        identity.chmod(0o600)
        process = subprocess.run(
            [sys.executable, '-B', '-m', 'node.verification.worker', '--attempt-id', attempt,
             '--coordinator', url, '--token-file', identity, '--store', live / 'node.db',
             '--workspace-root', live / 'work', '--output-root', live / 'materials'],
            env={'HOME': tmp, 'TMPDIR': tmp, 'PYTHONNOUSERSITE': '1', 'PATH': os.environ['PATH']},
            cwd=ROOT, check=True, text=True, stdout=subprocess.PIPE, timeout=100,
        )
        result = json.loads(process.stdout)
        check(result['eligible'] and result['outcome'] == 'PASS', f"verification {result['blockingReasons']}")
        return result


def prepare(live, settings, api, url, web, node, verifier):
    source = live / 'source'
    write_fixture(source, 'first-only')
    with ExitStack() as stack:
        local = stack.enter_context(closing(LocalNodeStore(live / 'node.db')))
        runner = stack.enter_context(closing(NodeRunner(
            coordinator=CoordinatorHttpClient(url, node_id='N3', node_token=node),
            node_id='N3', capability_ref='K1', project_id='P9', harness_name='codex',
            workspace_source=str(source), workspace_root=str(live / 'work'), store=local,
            harness=FixtureWriter(), clock=api.clock.now, poll_seconds=0, assertion_specs=[],
            project_explorer=ProjectExplorer(root=source, project_id='P9', version='docs@1',
                                            capabilities=settings['effectivePolicy']['allowedActions']),
        )))
        runner.runtime.heartbeat()
        status, headers, html = http_request(web, 'GET', '/', headers=AUTHOR)
        check(status == 200 and headers['content-type'].startswith('text/html') and html, 'Web entry')
        web_call(web, 'acceptance/preview', request(), actor={}, expected=401)
        web_call(web, 'acceptance/preview', request(), actor={**AUTHOR, 'X-Authenticated-Projects': 'P8'},
                 expected=403)
        body = creation(web_call(web, 'acceptance/preview', request()))
        created = web_call(web, 'acceptance/tasks', body, expected=201)
        path = 'tasks/' + created['taskId']
        runner.step()
        pending = web_call(web, path)
        check(pending['phase'] == 'WAITING_DECISION' and pending['creator'] == 'author', 'correction')
        correction, = pending['approvals']
        web_call(web, 'acceptance/approvals/' + correction['approvalId'] + '/decisions',
                 vote(correction, 'CORRECT'), actor=REVIEWER)
        runner.step()
        task = web_call(web, path)
        check(task['phase'] == 'VERIFYING', 'expected VERIFYING')
        run = 'acceptance/runs/' + task['currentRunId']
        for endpoint in ('attempts', 'bundles'):
            web_call(web, run + '/' + endpoint, {}, expected=403)
        verdict = verify(live, url, verifier, task['activeAttempt']['attemptId'])
        approval = web_call(web, 'approvals/' + verdict['approvalId'], actor=REVIEWER)
        check(approval['state'] == 'PENDING' and approval['kind'] == 'FINAL', 'manual FINAL required')
        check(approval['boundFacts']['contractDigest'] == created['contractDigest'], 'contract changed')
        return body, approval


def fingerprint(directory):
    return {str(p.relative_to(directory)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in directory.rglob('*') if p.is_file()}


def restore(root):
    """All writers have exited. Keep the original tree, restore into an empty location."""
    live, backup = root / 'live', root / 'backup'
    before = fingerprint(live)
    shutil.copytree(live, backup)
    check(fingerprint(backup) == before, 'incomplete backup')
    live.rename(root / 'prior')
    shutil.copytree(backup, live)
    check(fingerprint(live) == before, 'incomplete restore')
    for db in ('coordinator.db', 'node.db'):
        uri = (live / db).resolve().as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            check(conn.execute('PRAGMA integrity_check').fetchall() == [('ok',)], f'{db} integrity')
            check(not conn.execute('PRAGMA foreign_key_check').fetchall(), f'{db} foreign keys')


def check_materials(live, report):
    attempt = report['attemptId']
    directory = live / 'materials' / attempt
    submission = json.loads((directory / 'submission.json').read_text())
    for field in ('attemptId', 'contractDigest', 'candidateDigest', 'verificationPlanDigest'):
        check(submission[field] == report[field], f'material binding {field}')
    check(report['evidence'], 'no restored evidence')
    for item in report['evidence']:
        ref, _, index = item['evidenceId'].partition(':')
        check(ref == attempt and index.isdecimal(), 'evidence id')
        proof = directory / 'proof' / index
        check(proof.is_file(), f'unavailable evidence {ref}:{index}')
        raw = proof.read_bytes()
        check(len(raw) == item['byteSize'] and item['digest'] == 'sha256:' + hashlib.sha256(raw).hexdigest(),
              'missing or altered evidence')


def check_export(live, url, web, node, approval):
    task_id = approval['taskId']
    path = 'tasks/' + task_id
    task = web_call(web, path)
    check(task['phase'] == 'DONE', 'task not signed')
    accepted = task['acceptedCandidate']
    report = web_call(web, path + '/acceptance')['attempt']
    ref = report['attemptId']
    check(all(report[k] == v for k, v in accepted.items()), 'accepted report differs')
    sop = web_call(web, path + '/sop')
    stages = {stage['stageId']: stage for stage in sop['stages']}
    check(sop['reportRef'] == ref and all(stages[s]['acceptance']['attemptId'] == ref
                                          for s in ('S60', 'S70')), 'Q9 report link')
    bundle, = web_call(web, path + '/evidence-bundles')['bundles']
    required = {c['criterionId'] for c in report['criteria'] if c['required']}
    check(bundle['bundleId'] == approval['boundFacts']['bundleId'] and bundle['bundleRef'] == ref
          and bundle['artifactRef'] == accepted['artifactRef'] and bundle['acceptanceEligible'], 'Q10 link')
    check(required and {a['assertionId'] for a in bundle['assertions']} == required and
          all(a['evidenceRef'] == ref and a['status'] == 'PASS' for a in bundle['assertions']), 'Q10 parents')

    audit = export_audit_bundle(live / 'coordinator.db', task_ids=[task_id], include_full_manifests=False)
    check(verify_bundle_digest(audit), 'audit digest')
    final, = (a for a in audit['tasks'][0]['approvals'] if a['kind'] == 'FINAL')
    check(final['boundFacts'] == approval['boundFacts'] and final['choice'] == 'ACCEPT'
          and final['decidedBy'] == 'reviewer' and final['decisionCount'] == 1, 'audit decision')
    for key in ('attemptId', 'contractDigest', 'candidateDigest', 'reportDigest', 'artifactRef'):
        check(final['boundFacts'][key] == accepted[key], f'audit {key}')

    out = live.parent / 'result'
    export_accepted_result(
        task_id=task_id, run_id=accepted['runId'], store_path=live / 'node.db',
        workspace_root=live / 'work', out_path=out, source_path=live / 'source',
        coordinator=url, node_id='N3', node_token=node,
    )
    manifest = json.loads((out / 'manifest.json').read_text())
    check(manifest['acceptedCandidate'] == accepted and
          manifest['workspace']['candidateDigest'] == accepted['candidateDigest'], 'export binding')
    check(any('not a merge/release' in limit for limit in manifest['limits']), 'snapshot disclaimer')
    return {**accepted, 'evidenceFiles': len(report['evidence']), 'auditDigest': audit['bundleDigest']}


def finish(live, api, url, web, node, approval):
    path = 'tasks/' + approval['taskId'] + '/acceptance'
    web_call(web, path, actor={**AUTHOR, 'X-Authenticated-Projects': 'P8'}, expected=403)
    report = web_call(web, path)['attempt']
    check_materials(live, report)
    first = report['evidence'][0]
    preview = web_call(web, path + '/evidence/' + quote(first['evidenceId'], safe=''))
    check(preview['digest'] == first['digest'], 'preview binding')
    route = 'approvals/' + approval['approvalId']
    check(web_call(web, route, actor=REVIEWER) == approval, 'pending approval changed')
    denied = web_call(web, route + '/decisions', vote(approval), actor=REVIEWER, expected=409)
    check(denied['code'] == 'ACCEPTANCE_CONTRACT_REQUIRED', 'old client accepted')
    decision = {**vote(approval), **{k: report[k] for k in ('attemptId', 'contractDigest', 'reportDigest')}}
    action = 'acceptance/' + route + '/decisions'
    web_call(web, action, decision, actor=AUTHOR, expected=403)
    check(web_call(web, route, actor=REVIEWER)['decisionCount'] == 0, 'unauthorized vote')
    web_call(web, action, decision, actor=REVIEWER)
    record, = api.store.query_all('SELECT * FROM acceptance_decision_details')
    check(record['origin'] == 'HUMAN' and record['attempt_id'] == report['attemptId'], 'human origin')
    return check_export(live, url, web, node, approval)


def drill():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        live = root / 'live'
        live.mkdir()
        ids = SequenceIdGenerator()
        implementation = source_digest()
        old_user = {**AUTHOR, 'X-Authenticated-Subject': 'actor:U7'}
        legacy = seed_020(root, ids)
        with SqliteStore(live / 'coordinator.db') as migrated:
            versions = migrated.query_all('SELECT * FROM schema_migrations ORDER BY version')
            check(versions[-1]['version'] >= 21, 'missing 021')
        settings = project()
        settings['scope']['allow'] = ['fixture.json']
        policy = settings['effectivePolicy']
        check(not policy['allowAutoFinal'] and not policy['allowAutoRework'], 'expected manual-only policy')
        with deployment(live, ids, settings) as dep:
            api, _, web, _, _ = dep
            check(api.store.query_all('SELECT * FROM schema_migrations ORDER BY version') == versions,
                  'migration changed on restart')
            check(api.get_approval(legacy['approvalId']) == legacy, 'legacy approval changed')
            signed = web_call(web, 'approvals/' + legacy['approvalId'] + '/decisions', vote(legacy),
                              actor=old_user)
            check(signed['taskPhase'] == 'DONE', 'legacy task could not finish')
            body, approval = prepare(live, settings, *dep)
        restore(root)
        check(source_digest() == implementation, 'source changed during backup')
        with deployment(live, ids, {**settings, 'mode': 'OFF'}) as (api, url, web, node, _):
            old = web_call(web, 'tasks/' + legacy['taskId'], actor=old_user)
            check(old['phase'] == 'DONE' and 'acceptanceMode' not in old, 'lost legacy task')
            web_call(web, 'acceptance/preview', request(), expected=403)
            web_call(web, 'acceptance/tasks', {**body, 'clientTaskId': 'disabled'}, key='new', expected=403)
            check(api.store.query_one('SELECT count(*) n FROM tasks')['n'] == 2, 'unexpected task')
            binding = finish(live, api, url, web, node, approval)
            return {'scope': 'local-synthetic', 'schemaFrom': 20, 'schemaTo': versions[-1]['version'],
                    'sourceDigest': implementation, 'image': None, 'catalog': settings['catalog']['version'],
                    'catalogDigest': sha256_digest(settings['catalog']), 'policy': policy['policyVersion'],
                    'mode': 'OFF', 'origin': 'HUMAN', 'binding': binding}
