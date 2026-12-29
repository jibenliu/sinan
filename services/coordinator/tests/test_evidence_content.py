"""Content-addressed evidence artifacts: store, Q10 refs, Q13 retrieval."""

from __future__ import annotations

import http.client
import json
import threading
import unittest
from unittest.mock import patch

from services.coordinator.api import (
    CoordinatorApp,
    EvidenceContentResponse,
    create_server,
)
from services.coordinator.evidence_content import (
    CONTENT_REF_PATTERN,
    EVIDENCE_ASSERTION_KIND,
    EVIDENCE_BUNDLE_KIND,
    EVIDENCE_CONTENT_STORE,
    EvidenceContent,
    SqliteEvidenceContentStore,
    assertion_content_object,
    bundle_content_object,
    content_ref_for_json,
    record_bundle_contents,
)
from services.coordinator.identity import trusted_header_actor_resolver
from services.coordinator.service import parse_approver_subjects
from services.coordinator.service.types import ServiceError, ValidationError
from services.coordinator.store import SqliteStore
from services.coordinator.tests.helpers import (
    assertion_result,
    make_service,
    p2_request,
)


def alice_headers(**extra):
    return {
        "X-Authenticated-Subject": "alice@example.com",
        "X-Authenticated-Projects": "P9",
        **extra,
    }


def carol_headers(**extra):
    return {
        "X-Authenticated-Subject": "carol@example.com",
        "X-Authenticated-Projects": "P9",
        "X-Authenticated-Roles": "P9:approver",
        **extra,
    }


def all_pass_assertions():
    return [
        assertion_result(f"AC0{index}", "PASS") for index in range(1, 10)
    ]


class EvidenceContentStoreTests(unittest.TestCase):
    def setUp(self):
        self.store = SqliteStore(":memory:")
        self.addCleanup(self.store.close)

    def test_put_get_dedup_and_metadata(self):
        value = {"assertionId": "AC01", "status": "PASS", "actual": {"ok": True}}
        ref, digest, size, canonical = content_ref_for_json(value)
        with self.store.transaction() as conn:
            first = EVIDENCE_CONTENT_STORE.put_json(
                conn,
                value=value,
                content_kind=EVIDENCE_ASSERTION_KIND,
                now_text="2026-12-22T09:00:00Z",
            )
            second = EVIDENCE_CONTENT_STORE.put_json(
                conn,
                value=value,
                content_kind=EVIDENCE_ASSERTION_KIND,
                now_text="2026-12-22T09:01:00Z",
            )
            loaded = EVIDENCE_CONTENT_STORE.get(conn, ref)
        self.assertEqual(first.content_ref, ref)
        self.assertEqual(first.content_digest, digest)
        self.assertEqual(first.size_bytes, size)
        self.assertEqual(first.content_json, canonical)
        self.assertEqual(second, first)
        self.assertIsInstance(loaded, EvidenceContent)
        self.assertEqual(loaded.content_bytes(), canonical.encode("utf-8"))
        self.assertEqual(
            loaded.metadata(),
            {
                "contentRef": ref,
                "contentDigest": digest,
                "contentSizeBytes": size,
                "contentKind": EVIDENCE_ASSERTION_KIND,
                "contentMediaType": "application/json",
            },
        )
        rows = self.store.query_all("SELECT COUNT(*) AS n FROM evidence_contents")
        self.assertEqual(rows[0]["n"], 1)

    def test_validation_and_limits(self):
        with self.store.transaction() as conn:
            with self.assertRaises(ValidationError):
                EVIDENCE_CONTENT_STORE.get(conn, "not-hex")
            with self.assertRaises(ValidationError):
                EVIDENCE_CONTENT_STORE.put_json(
                    conn,
                    value={"x": 1},
                    content_kind="",
                    now_text="2026-12-22T09:00:00Z",
                )
            with patch("services.coordinator.evidence_content.MAX_EVIDENCE_ASSERTION_BYTES", 8):
                with self.assertRaises(ServiceError) as caught:
                    EVIDENCE_CONTENT_STORE.put_json(
                        conn,
                        value={"x": "too large"},
                        content_kind=EVIDENCE_ASSERTION_KIND,
                        now_text="2026-12-22T09:00:00Z",
                    )
            self.assertEqual(caught.exception.code, "EVIDENCE_CONTENT_TOO_LARGE")
            self.assertEqual(caught.exception.status, 413)

    def test_tampered_content_is_detected(self):
        with self.store.transaction() as conn:
            record = EVIDENCE_CONTENT_STORE.put_json(
                conn,
                value={"assertionId": "AC01"},
                content_kind=EVIDENCE_ASSERTION_KIND,
                now_text="2026-12-22T09:00:00Z",
            )
            conn.execute(
                "UPDATE evidence_contents SET content_json = ? WHERE content_ref = ?",
                ('{"tampered":true}', record.content_ref),
            )
        with self.store.transaction() as conn:
            with self.assertRaises(ServiceError) as caught:
                EVIDENCE_CONTENT_STORE.get(conn, record.content_ref)
        self.assertEqual(caught.exception.code, "EVIDENCE_CONTENT_CORRUPT")
        self.assertEqual(caught.exception.status, 500)

    def test_record_bundle_contents_writes_bundle_and_assertion_refs(self):
        assertions = all_pass_assertions()[:2]
        manifest = bundle_content_object(
            bundle_id="bundle-1",
            task_id="task-1",
            run_id="run-1",
            goal_version="1",
            plan_ref="S1",
            workspace_rev="W1",
            bundle_ref="B1",
            artifact_ref="artifact:W1",
            acceptance_eligible=True,
            digest="sha256:bundle-digest",
            created_at="2026-12-22T09:00:00Z",
            assertion_results=assertions,
            unresolved_effects=[],
            missing_assertion_ids=[],
        )
        with self.store.transaction() as conn:
            record_bundle_contents(
                conn,
                bundle_id="bundle-1",
                task_id="task-1",
                assertion_results=assertions,
                bundle_content=manifest,
                now_text="2026-12-22T09:00:00Z",
                store=SqliteEvidenceContentStore(),
            )
            refs = conn.execute(
                "SELECT * FROM evidence_content_refs WHERE bundle_id = ? ORDER BY content_role, assertion_index",
                ("bundle-1",),
            ).fetchall()
            contents = conn.execute(
                "SELECT COUNT(*) AS n FROM evidence_contents"
            ).fetchone()
        self.assertEqual(len(refs), 3)
        self.assertEqual(contents["n"], 3)
        bundle_ref = next(item for item in refs if item["content_role"] == "bundle")
        self.assertEqual(bundle_ref["assertion_index"], -1)
        self.assertIsNone(bundle_ref["assertion_id"])
        assertion_refs = [item for item in refs if item["content_role"] == "assertion"]
        self.assertEqual([item["assertion_index"] for item in assertion_refs], [0, 1])
        self.assertEqual(
            [item["assertion_id"] for item in assertion_refs], ["AC01", "AC02"]
        )
        self.assertEqual(
            bundle_ref["content_ref"],
            content_ref_for_json(manifest)[0],
        )
        self.assertEqual(
            assertion_refs[0]["content_ref"],
            content_ref_for_json(assertion_content_object(assertions[0]))[0],
        )


class EvidenceArtifactApiTests(unittest.TestCase):
    def setUp(self):
        self.store, self.service, _ = make_service(enforce_device_scope=True)
        self.addCleanup(self.store.close)
        self.service.approver_subjects = parse_approver_subjects(
            "P9:carol@example.com"
        )
        self.app = CoordinatorApp(
            self.service,
            actor_resolver=trusted_header_actor_resolver(),
            node_token="node-secret",
        )

    def _create_task(self, key: str):
        body = p2_request()
        body["clientTaskId"] = f"evidence-{key}"
        body["approvalPolicy"] = {
            "makerChecker": True,
            "requiredApprovals": 1,
        }
        status, created = self.app.handle(
            "POST",
            "/v1/tasks",
            alice_headers(**{"Idempotency-Key": f"evidence-{key}-task"}),
            json.dumps(body).encode(),
        )
        self.assertEqual(status, 201, created)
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
        return created, claim

    def _submit(self, claim, assertions, *, key: str):
        return self.service.submit_bundle(
            claim.run_id,
            workspace_rev="W1",
            goal_version="1",
            plan_ref="S1",
            bundle_ref=f"B-{key}",
            assertion_results=assertions,
            artifact_ref="artifact:W1",
            idempotency_key=f"evidence-{key}-bundle",
        )

    def _long_assertions(self):
        assertions = all_pass_assertions()
        assertions[0] = {
            **assertions[0],
            "actual": {
                "summary": "ok",
                "cases": [
                    {"id": f"case-{index}", "status": "PASS"}
                    for index in range(80)
                ],
            },
            "evidenceRef": "evidence:AC01:" + "e" * 700,
        }
        return assertions

    def _q10(self, task_id: str, headers=None):
        if headers is None:
            headers = alice_headers()
        return self.app.handle(
            "GET",
            f"/v1/tasks/{task_id}/evidence-bundles",
            headers,
            b"",
        )

    def _q13(self, task_id: str, content_ref: str, headers=None):
        if headers is None:
            headers = alice_headers()
        return self.app.handle(
            "GET",
            f"/v1/tasks/{task_id}/evidence-artifacts/{content_ref}",
            headers,
            b"",
        )

    def test_q10_refs_and_q13_full_content(self):
        created, claim = self._create_task("content")
        assertions = self._long_assertions()
        bundle = self._submit(claim, assertions, key="content")
        task_id = created["taskId"]
        status, page = self._q10(task_id)
        self.assertEqual(status, 200, page)
        projected = page["bundles"][0]
        self.assertEqual(projected["bundleId"], bundle["bundleId"])
        self.assertEqual(projected["contentKind"], EVIDENCE_BUNDLE_KIND)
        self.assertEqual(projected["contentMediaType"], "application/json")
        self.assertRegex(projected["contentRef"], CONTENT_REF_PATTERN)
        self.assertEqual(
            projected["contentDigest"], f"sha256:{projected['contentRef']}"
        )
        first = projected["assertions"][0]
        self.assertEqual(first["contentKind"], EVIDENCE_ASSERTION_KIND)
        self.assertRegex(first["contentRef"], CONTENT_REF_PATTERN)
        self.assertEqual(first["contentDigest"], f"sha256:{first['contentRef']}")
        self.assertIn("actual", first["truncatedFields"])
        self.assertEqual(len(first["actual"]), 500)
        self.assertGreater(first["contentSizeBytes"], 500)
        expected_assertion_ref, expected_digest, expected_size, _ = content_ref_for_json(
            assertion_content_object(assertions[0])
        )
        self.assertEqual(first["contentRef"], expected_assertion_ref)
        self.assertEqual(first["contentDigest"], expected_digest)
        self.assertEqual(first["contentSizeBytes"], expected_size)

        # Q13 returns raw canonical JSON bytes with integrity headers.
        response = self._q13(task_id, first["contentRef"])
        self.assertIsInstance(response, EvidenceContentResponse)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.media_type, "application/json; charset=utf-8")
        headers = dict(response.headers)
        self.assertEqual(
            headers["ETag"], f'"sha256:{first["contentRef"]}"'
        )
        self.assertEqual(headers["X-Content-Digest"], first["contentDigest"])
        self.assertEqual(headers["X-Content-Kind"], EVIDENCE_ASSERTION_KIND)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["Content-Length"], str(len(response.body)))
        full_assertion = json.loads(response.body.decode("utf-8"))
        self.assertEqual(full_assertion, assertions[0])
        self.assertEqual(len(full_assertion["evidenceRef"]), len("evidence:AC01:") + 700)

        bundle_response = self._q13(task_id, projected["contentRef"])
        self.assertIsInstance(bundle_response, EvidenceContentResponse)
        self.assertEqual(bundle_response.status, 200)
        self.assertEqual(
            dict(bundle_response.headers)["X-Content-Kind"], EVIDENCE_BUNDLE_KIND
        )
        manifest = json.loads(bundle_response.body.decode("utf-8"))
        self.assertEqual(manifest["schemaVersion"], "1")
        self.assertEqual(manifest["kind"], EVIDENCE_BUNDLE_KIND)
        self.assertEqual(manifest["bundleId"], bundle["bundleId"])
        self.assertEqual(manifest["taskId"], task_id)
        self.assertEqual(manifest["runId"], claim.run_id)
        self.assertEqual(manifest["assertionResults"], assertions)
        self.assertEqual(manifest["unresolvedEffects"], [])
        self.assertEqual(manifest["missingAssertionIds"], [])
        self.assertEqual(manifest["acceptanceEligible"], True)
        expected_bundle_ref, expected_bundle_digest, expected_bundle_size, _ = (
            content_ref_for_json(manifest)
        )
        self.assertEqual(projected["contentRef"], expected_bundle_ref)
        self.assertEqual(projected["contentDigest"], expected_bundle_digest)
        self.assertEqual(projected["contentSizeBytes"], expected_bundle_size)

    def test_q13_auth_task_scope_and_route_validation(self):
        created, claim = self._create_task("auth")
        assertions = self._long_assertions()
        bundle = self._submit(claim, assertions, key="auth")
        task_id = created["taskId"]
        status, page = self._q10(task_id)
        content_ref = page["bundles"][0]["assertions"][0]["contentRef"]
        bundle_ref = page["bundles"][0]["contentRef"]

        for headers in (
            alice_headers(),
            carol_headers(),
            {"X-Node-Id": "N3", "X-Node-Token": "node-secret"},
        ):
            with self.subTest(headers=headers):
                response = self._q13(task_id, content_ref, headers)
                self.assertIsInstance(response, EvidenceContentResponse)
                self.assertEqual(response.status, 200)

        for headers, expected_status in (
            (
                {
                    "X-Authenticated-Subject": "bob@example.com",
                    "X-Authenticated-Projects": "P10",
                },
                403,
            ),
            ({}, 401),
        ):
            with self.subTest(headers=headers):
                status, body = self._q13(task_id, content_ref, headers)
                self.assertEqual(status, expected_status)
                self.assertNotIn("contentRef", json.dumps(body))

        # Another task in the same project cannot use a foreign content ref.
        other, other_claim = self._create_task("other")
        other_assertions = all_pass_assertions()
        other_assertions[0] = {
            **other_assertions[0],
            "actual": "unique-other-task-content-" + "z" * 900,
        }
        self._submit(other_claim, other_assertions, key="other")
        status, other_page = self._q10(other["taskId"])
        other_ref = other_page["bundles"][0]["assertions"][0]["contentRef"]
        self.assertNotEqual(other_ref, content_ref)
        status, body = self._q13(task_id, other_ref)
        self.assertEqual(status, 404)
        self.assertEqual(body["code"], "NOT_FOUND")

        # Malformed refs, query, trailing/extra segments, methods and unknown
        # content are rejected without JSON content leakage.
        for ref, expected in (
            ("a" * 63, 400),
            ("A" * 64, 400),
            ("a" * 64 + "?x=1", 400),
            ("a" * 65, 400),
        ):
            status, body = self._q13(task_id, ref)
            self.assertEqual(status, expected, (ref, body))
        status, _ = self.app.handle(
            "GET",
            f"/v1/tasks/{task_id}/evidence-artifacts/{content_ref}/extra",
            alice_headers(),
            b"",
        )
        self.assertEqual(status, 404)
        status, _ = self.app.handle(
            "GET",
            f"/v1/tasks/{task_id}/evidence-artifacts/{content_ref}/",
            alice_headers(),
            b"",
        )
        self.assertEqual(status, 404)
        status, _ = self.app.handle(
            "GET",
            f"/v1/tasks/{task_id}/evidence-artifacts/%61" + "a" * 63,
            alice_headers(),
            b"",
        )
        self.assertEqual(status, 400)
        status, body = self.app.handle(
            "POST",
            f"/v1/tasks/{task_id}/evidence-artifacts/{content_ref}",
            alice_headers(**{"Idempotency-Key": "q13-post"}),
            b"{}",
        )
        self.assertEqual(status, 405)
        self.assertEqual(body["code"], "METHOD_NOT_ALLOWED")
        status, body = self._q13(task_id, "f" * 64)
        self.assertEqual(status, 404)
        self.assertEqual(body["code"], "NOT_FOUND")
        # Bundle content also resolves.
        self.assertIsInstance(self._q13(task_id, bundle_ref), EvidenceContentResponse)
        conditional = self._q13(
            task_id,
            content_ref,
            alice_headers(**{"If-None-Match": f'"sha256:{content_ref}"'}),
        )
        self.assertIsInstance(conditional, EvidenceContentResponse)
        self.assertEqual(conditional.status, 304)
        self.assertEqual(conditional.body, b"")
        conditional_headers = dict(conditional.headers)
        self.assertEqual(
            conditional_headers["ETag"], f'"sha256:{content_ref}"'
        )
        self.assertEqual(
            conditional_headers["X-Content-Digest"], f"sha256:{content_ref}"
        )
        self.assertEqual(
            conditional_headers["X-Content-Kind"], EVIDENCE_ASSERTION_KIND
        )
        stale = self._q13(
            task_id,
            content_ref,
            alice_headers(**{"If-None-Match": '"sha256:' + "0" * 64 + '"'}),
        )
        self.assertIsInstance(stale, EvidenceContentResponse)
        self.assertEqual(stale.status, 200)

    def test_legacy_bundle_refs_and_fallback_content(self):
        created, claim = self._create_task("legacy")
        assertions = self._long_assertions()
        bundle = self._submit(claim, assertions, key="legacy")
        task_id = created["taskId"]
        status, page = self._q10(task_id)
        self.assertEqual(status, 200, page)
        projected = page["bundles"][0]
        assertion_ref = projected["assertions"][0]["contentRef"]
        bundle_ref = projected["contentRef"]

        # Simulate a pre-024 bundle: remove the stored artifacts/references while
        # keeping the evidence bundle row (the legacy source of truth).
        with self.store.transaction() as conn:
            conn.execute(
                "DELETE FROM evidence_content_refs WHERE bundle_id = ?",
                (bundle["bundleId"],),
            )
            conn.execute("DELETE FROM evidence_contents")
        status, legacy_page = self._q10(task_id)
        self.assertEqual(status, 200, legacy_page)
        legacy = legacy_page["bundles"][0]
        self.assertEqual(legacy["contentRef"], bundle_ref)
        self.assertEqual(legacy["contentDigest"], projected["contentDigest"])
        self.assertEqual(
            legacy["assertions"][0]["contentRef"], assertion_ref
        )
        self.assertEqual(
            legacy["assertions"][0]["contentSizeBytes"],
            projected["assertions"][0]["contentSizeBytes"],
        )
        legacy_assertion = self._q13(task_id, assertion_ref)
        self.assertIsInstance(legacy_assertion, EvidenceContentResponse)
        self.assertEqual(
            json.loads(legacy_assertion.body.decode("utf-8")), assertions[0]
        )
        legacy_bundle = self._q13(task_id, bundle_ref)
        self.assertIsInstance(legacy_bundle, EvidenceContentResponse)
        self.assertEqual(
            json.loads(legacy_bundle.body.decode("utf-8"))["bundleId"],
            bundle["bundleId"],
        )
        # Q10/Q13 are read-only: the rows they reconstruct are not persisted.
        counts = self.store.query_one(
            "SELECT COUNT(*) AS n FROM evidence_content_refs"
        )
        self.assertEqual(counts["n"], 0)

    def test_idempotent_e2_replay_does_not_duplicate_content(self):
        created, claim = self._create_task("replay")
        assertions = self._long_assertions()
        first = self._submit(claim, assertions, key="replay")
        with self.store.transaction() as conn:
            before = conn.execute(
                "SELECT COUNT(*) AS n FROM evidence_contents"
            ).fetchone()["n"]
            refs_before = conn.execute(
                "SELECT COUNT(*) AS n FROM evidence_content_refs"
            ).fetchone()["n"]
        second = self.service.submit_bundle(
            claim.run_id,
            workspace_rev="W1",
            goal_version="1",
            plan_ref="S1",
            bundle_ref="B-replay",
            assertion_results=assertions,
            artifact_ref="artifact:W1",
            idempotency_key="evidence-replay-bundle",
        )
        self.assertEqual(second["bundleId"], first["bundleId"])
        with self.store.transaction() as conn:
            after = conn.execute(
                "SELECT COUNT(*) AS n FROM evidence_contents"
            ).fetchone()["n"]
            refs_after = conn.execute(
                "SELECT COUNT(*) AS n FROM evidence_content_refs"
            ).fetchone()["n"]
        self.assertEqual(after, before)
        self.assertEqual(refs_after, refs_before)
        status, page = self._q10(created["taskId"])
        self.assertEqual(status, 200)
        self.assertEqual(len(page["bundles"]), 1)

    def test_oversized_content_rolls_back_bundle_submission(self):
        created, claim = self._create_task("oversized")
        assertions = all_pass_assertions()
        with patch(
            "services.coordinator.evidence_content.MAX_EVIDENCE_ASSERTION_BYTES",
            64,
        ):
            with self.assertRaises(ServiceError) as caught:
                self._submit(claim, assertions, key="oversized")
        self.assertEqual(caught.exception.code, "EVIDENCE_CONTENT_TOO_LARGE")
        self.assertEqual(caught.exception.status, 413)
        with self.store.transaction() as conn:
            bundles = conn.execute(
                "SELECT COUNT(*) AS n FROM evidence_bundles"
            ).fetchone()["n"]
            refs = conn.execute(
                "SELECT COUNT(*) AS n FROM evidence_content_refs"
            ).fetchone()["n"]
            contents = conn.execute(
                "SELECT COUNT(*) AS n FROM evidence_contents"
            ).fetchone()["n"]
        self.assertEqual(bundles, 0)
        self.assertEqual(refs, 0)
        self.assertEqual(contents, 0)

    def test_q13_raw_http_response_headers(self):
        created, claim = self._create_task("http")
        assertions = self._long_assertions()
        self._submit(claim, assertions, key="http")
        status, page = self._q10(created["taskId"])
        assertion_ref = page["bundles"][0]["assertions"][0]["contentRef"]
        server = create_server(self.app, host="127.0.0.1", port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        host, port = server.server_address[:2]
        conn = http.client.HTTPConnection(host, port, timeout=10)
        try:
            conn.request(
                "GET",
                f"/v1/tasks/{created['taskId']}/evidence-artifacts/{assertion_ref}",
                headers=alice_headers(),
            )
            response = conn.getresponse()
            raw = response.read()
            headers = {key.lower(): value for key, value in response.getheaders()}
        finally:
            conn.close()
        self.assertEqual(response.status, 200)
        self.assertEqual(
            headers["content-type"], "application/json; charset=utf-8"
        )
        self.assertEqual(
            headers["etag"], f'"sha256:{assertion_ref}"'
        )
        self.assertEqual(headers["x-content-digest"], f"sha256:{assertion_ref}")
        self.assertEqual(headers["x-content-kind"], EVIDENCE_ASSERTION_KIND)
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertEqual(json.loads(raw.decode("utf-8")), assertions[0])
        conn = http.client.HTTPConnection(host, port, timeout=10)
        try:
            conn.request(
                "GET",
                f"/v1/tasks/{created['taskId']}/evidence-artifacts/{assertion_ref}",
                headers=alice_headers(
                    **{"If-None-Match": f'"sha256:{assertion_ref}"'}
                ),
            )
            not_modified = conn.getresponse()
            not_modified_body = not_modified.read()
            not_modified_headers = {
                key.lower(): value for key, value in not_modified.getheaders()
            }
        finally:
            conn.close()
        self.assertEqual(not_modified.status, 304)
        self.assertEqual(not_modified_body, b"")
        self.assertEqual(
            not_modified_headers["etag"], f'"sha256:{assertion_ref}"'
        )
        self.assertEqual(
            not_modified_headers["x-content-digest"], f"sha256:{assertion_ref}"
        )
        conn = http.client.HTTPConnection(host, port, timeout=10)
        try:
            conn.request(
                "GET",
                f"/v1/tasks/{created['taskId']}/evidence-artifacts/{'f' * 64}",
                headers=alice_headers(),
            )
            missing = conn.getresponse()
            missing_body = json.loads(missing.read().decode("utf-8"))
        finally:
            conn.close()
        self.assertEqual(missing.status, 404)
        self.assertEqual(missing_body["code"], "NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
