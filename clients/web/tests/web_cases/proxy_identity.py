"""Proxy identity for ProxyIdentityTests."""

import json

from .fixtures import http_request


class ProxyIdentityCases:
    def test_stage13a_client_version_headers_are_forwarded(self):
        upstream, upstream_url = self._start_upstream()
        _, base_url = self._start_web(upstream_url)
        status, _, _ = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?projectId=P9",
            headers={
                "X-Actor": "actor:U7",
                "X-Client-Kind": "web",
                "X-Client-Version": "0.2",
            },
        )
        self.assertEqual(status, 200)
        record = upstream.records[-1]
        self.assertEqual(record["headers"]["x-client-kind"], "web")
        self.assertEqual(record["headers"]["x-client-version"], "0.2")
        # They remain compatibility metadata only: identity is still handled
        # by the proxy and spoofed node headers are not forwarded.
        self.assertEqual(record["headers"]["x-actor"], "actor:U7")
        self.assertNotIn("x-node-token", record["headers"])
        self.assertNotIn("x-node-id", record["headers"])

    def test_stage2_sop_and_evidence_trusted_get_only_forwarding(self):
        upstream, upstream_url = self._start_upstream()
        _, base_url = self._start_web(
            upstream_url, identity_mode="trusted-header"
        )
        trusted = {
            "X-Authenticated-Subject": "actor:U7",
            "X-Authenticated-Projects": "P9",
            "X-Authenticated-Roles": "approver",
            "Accept": "application/json",
        }
        allowed = [
            ("/api/v1/sops", "/v1/sops"),
            (
                "/api/v1/sops/timeline-change/versions/1.0.0",
                "/v1/sops/timeline-change/versions/1.0.0",
            ),
            (
                "/api/v1/tasks/task-7/sop?runId=run-1",
                "/v1/tasks/task-7/sop?runId=run-1",
            ),
            (
                "/api/v1/tasks/task-7/evidence-bundles?runId=run-1&limit=5",
                "/v1/tasks/task-7/evidence-bundles?runId=run-1&limit=5",
            ),
        ]
        for path, forwarded in allowed:
            status, headers, payload = http_request(
                base_url, "GET", path, headers=trusted
            )
            self.assertEqual(status, 200, f"GET {path}: {payload}")
            self.assertEqual(headers["cache-control"], "no-store")
            self.assertEqual(json.loads(payload), {"ok": True})
            record = upstream.records[-1]
            self.assertEqual(record["method"], "GET")
            self.assertEqual(record["path"], forwarded)
            self.assertEqual(record["headers"]["x-authenticated-subject"], "actor:U7")
            self.assertEqual(record["headers"]["x-authenticated-projects"], "P9")
            self.assertEqual(record["headers"]["x-authenticated-roles"], "approver")
            self.assertNotIn("x-actor", record["headers"])
            self.assertNotIn("x-node-id", record["headers"])
            self.assertNotIn("x-node-token", record["headers"])
        # The allowed query values are forwarded verbatim (coordinator returns
        # canonical 400 for malformed runId/limit), while encoded path IDs,
        # unknown query keys, writes, extra/traversal segments are rejected by
        # the proxy and never reach the coordinator.
        blocked = [
            ("POST", "/api/v1/sops"),
            ("PUT", "/api/v1/sops"),
            ("DELETE", "/api/v1/sops"),
            ("PATCH", "/api/v1/sops"),
            ("POST", "/api/v1/sops/timeline-change/versions/1"),
            ("POST", "/api/v1/tasks/task-7/sop"),
            ("PUT", "/api/v1/tasks/task-7/sop"),
            ("DELETE", "/api/v1/tasks/task-7/sop"),
            ("PATCH", "/api/v1/tasks/task-7/sop"),
            ("POST", "/api/v1/tasks/task-7/evidence-bundles"),
            ("GET", "/api/v1/sops/timeline-change/versions/1/extra"),
            ("GET", "/api/v1/tasks/task-7/sop/extra"),
            ("GET", "/api/v1/tasks/task-7/evidence-bundles/extra"),
            ("GET", "/api/v1/sops/"),
            ("GET", "/api/v1/tasks/task-7/sop/"),
            ("GET", "/api/v1/tasks/task%2D7/sop"),
            ("GET", "/api/v1/tasks/task-7/sop%2Fextra"),
            ("GET", "/api/v1/tasks/../sop"),
            ("GET", "/api/v1/sops/timeline-change/versions/1%2F0"),
            ("GET", "/api/v1/sops/Timeline/versions/1"),
            ("GET", "/api/v1/tasks/task-7/sop?other=1"),
            ("GET", "/api/v1/tasks/task-7/sop?runId=a&runId=b"),
            ("GET", "/api/v1/tasks/task-7/evidence-bundles?limit=10&foo=1"),
            ("GET", "/api/v1/sops?x=1"),
        ]
        for method, path in blocked:
            before = len(upstream.records)
            status, headers, payload = http_request(
                base_url,
                method,
                path,
                headers=trusted,
                body={} if method in {"POST", "PUT", "PATCH"} else None,
            )
            if method in {"DELETE", "PATCH"}:
                # The stdlib handler does not implement DELETE/PATCH: 501 is
                # still a hard block (matching existing proxy tests), never a
                # forwarded request.
                self.assertIn(status, {403, 405, 501}, f"{method} {path}")
            else:
                self.assertEqual(status, 403, f"{method} {path}: {payload}")
                self.assertEqual(headers["cache-control"], "no-store")
                self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")
            self.assertEqual(
                len(upstream.records), before, f"{method} {path} reached upstream"
            )
        # Trusted identity is required before the allowlist is applied; node
        # markers supplied by the browser are never forwarded on user routes.
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks/task-7/sop",
            headers={
                "X-Node-Id": "N3",
                "X-Node-Token": "spoofed-node-token",
            },
        )
        self.assertIn(status, {401, 403}, payload)
        self.assertNotEqual(status, 200)
        # Existing trusted routes are untouched by the Stage 2 additions.
        for path, method in (
            ("/api/v1/tasks", "GET"),
            ("/api/v1/tasks/task-1", "GET"),
            ("/api/v1/tasks/task-1/context-manifests", "GET"),
            ("/api/v1/scenario-packs", "GET"),
            ("/api/v1/tasks/task-1/goals", "POST"),
        ):
            status, _, payload = http_request(
                base_url,
                method,
                path,
                headers=trusted,
                body={"baseGoal": {}} if method == "POST" else None,
            )
            self.assertEqual(status, 200, f"{method} {path}: {payload}")

    def test_dev_mode_forwards_x_actor_and_ignores_trusted_headers(self):
        upstream, upstream_url = self._start_upstream()
        _, base_url = self._start_web(upstream_url)
        status, headers, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks?draft=1",
            body={"hello": "world"},
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-task:1",
                "X-Actor": "actor:U7",
                "X-Authenticated-Subject": "actor:EVIL",
                "X-Authenticated-Projects": "P9,P10",
                "X-Authenticated-Roles": "approver",
                "X-Node-Id": "N3",
                "Accept": "application/json",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertEqual(json.loads(payload), {"ok": True})
        record = upstream.records[-1]
        self.assertEqual(record["method"], "POST")
        self.assertEqual(record["path"], "/v1/tasks?draft=1")
        self.assertEqual(record["headers"]["x-actor"], "actor:U7")
        self.assertEqual(record["headers"]["idempotency-key"], "ui-task:1")
        self.assertEqual(record["headers"]["content-type"], "application/json")
        self.assertEqual(record["headers"]["accept"], "application/json")
        self.assertNotIn("x-authenticated-subject", record["headers"])
        self.assertNotIn("x-authenticated-projects", record["headers"])
        self.assertNotIn("x-authenticated-roles", record["headers"])
        self.assertNotIn("x-node-id", record["headers"])
        self.assertEqual(json.loads(record["body"]), {"hello": "world"})

        # Dev mode preserves the existing unrestricted proxy behavior, including
        # requests that carry no X-Actor (the coordinator decides).
        status, _, _ = http_request(
            base_url,
            "GET",
            "/api/v1/runs/run-1/approvals",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            upstream.records[-1]["path"],
            "/v1/runs/run-1/approvals",
        )
        self.assertNotIn("x-actor", upstream.records[-1]["headers"])

    def test_trusted_mode_forwards_identity_and_strips_browser_headers(self):
        upstream, upstream_url = self._start_upstream()
        _, base_url = self._start_web(
            upstream_url,
            identity_mode="trusted",
        )
        status, headers, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks",
            body={"hello": "world"},
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-task:1",
                "X-Actor": "actor:EVIL",
                "X-Authenticated-Subject": "actor:U7",
                "X-Authenticated-Projects": "P9, P10, P9",
                "X-Node-Id": "N3",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control"], "no-store")
        record = upstream.records[-1]
        self.assertEqual(record["path"], "/v1/tasks")
        self.assertEqual(
            record["headers"]["x-authenticated-subject"],
            "actor:U7",
        )
        self.assertEqual(
            record["headers"]["x-authenticated-projects"],
            "P9,P10",
        )
        self.assertEqual(record["headers"]["idempotency-key"], "ui-task:1")
        self.assertEqual(record["headers"]["content-type"], "application/json")
        self.assertNotIn("x-actor", record["headers"])
        self.assertNotIn("x-node-id", record["headers"])
        self.assertEqual(json.loads(record["body"]), {"hello": "world"})

    def test_trusted_project_claims_forwarding_normalization_and_rejection(self):
        upstream, upstream_url = self._start_upstream()
        _, base_url = self._start_web(
            upstream_url,
            identity_mode="trusted",
        )
        identity = {"X-Authenticated-Subject": "actor:U7"}

        # Missing project header means no claims; the request still proceeds.
        status, _, _ = http_request(
            base_url,
            "GET",
            "/api/v1/tasks",
            headers=dict(identity),
        )
        self.assertEqual(status, 200)
        self.assertNotIn(
            "x-authenticated-projects",
            upstream.records[-1]["headers"],
        )

        # Empty / whitespace-only / comma-only values are treated as no claims
        # and are not forwarded (so device-binding fallback still works).
        for value in ("   ", ", ,", ","):
            with self.subTest(value=value):
                before = len(upstream.records)
                status, _, _ = http_request(
                    base_url,
                    "GET",
                    "/api/v1/tasks",
                    headers={**identity, "X-Authenticated-Projects": value},
                )
                self.assertEqual(status, 200)
                self.assertEqual(len(upstream.records), before + 1)
                self.assertNotIn(
                    "x-authenticated-projects",
                    upstream.records[-1]["headers"],
                )

        # Trimming, empty-entry removal and dedupe preserve project order.
        status, _, _ = http_request(
            base_url,
            "GET",
            "/api/v1/tasks",
            headers={
                **identity,
                "X-Authenticated-Projects": " P10 , P9, P10 ,",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            upstream.records[-1]["headers"]["x-authenticated-projects"],
            "P10,P9",
        )

        # HTTP header names are case-insensitive; the forwarded name is the
        # configured canonical name.
        status, _, _ = http_request(
            base_url,
            "GET",
            "/api/v1/tasks",
            headers={**identity, "x-authenticated-projects": "P11"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            upstream.records[-1]["headers"]["x-authenticated-projects"],
            "P11",
        )

        # A JSON string array from the upstream proxy is normalized and stays
        # a JSON array so project ids containing commas remain intact.
        status, _, _ = http_request(
            base_url,
            "GET",
            "/api/v1/tasks",
            headers={
                **identity,
                "X-Authenticated-Projects": '["P10", "P9", "P10"]',
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            upstream.records[-1]["headers"]["x-authenticated-projects"],
            '["P10","P9"]',
        )

        error_cases = [
            (
                {"X-Authenticated-Projects": "P9,*"},
                "wildcards",
            ),
            (
                {"X-Authenticated-Projects": '["P9", "*"]'},
                "wildcards",
            ),
            (
                {"X-Authenticated-Projects": '["P9"'},
                "JSON array of project ids",
            ),
            (
                {"X-Authenticated-Projects": '["P9", 10]'},
                "JSON must be an array",
            ),
        ]
        before = len(upstream.records)
        for extra_headers, expected_message in error_cases:
            with self.subTest(headers=extra_headers):
                status, headers, payload = http_request(
                    base_url,
                    "GET",
                    "/api/v1/tasks",
                    headers={**identity, **extra_headers},
                )
                self.assertEqual(status, 400)
                self.assertEqual(headers["cache-control"], "no-store")
                body = json.loads(payload)
                self.assertEqual(body["code"], "INVALID_PROJECT_CLAIMS")
                self.assertIn(expected_message, body["message"])
        self.assertEqual(len(upstream.records), before)

        # Duplicate project-claims header lines are ambiguous and rejected.
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks",
            raw_headers=[
                ("X-Authenticated-Subject", "actor:U7"),
                ("X-Authenticated-Projects", "P9"),
                ("X-Authenticated-Projects", "P10"),
            ],
        )
        self.assertEqual(status, 400)
        body = json.loads(payload)
        self.assertEqual(body["code"], "INVALID_PROJECT_CLAIMS")
        self.assertIn("ambiguous", body["message"])
        self.assertEqual(len(upstream.records), before)

    def test_trusted_custom_project_header_ignores_browser_default_header(self):
        upstream, upstream_url = self._start_upstream()
        _, base_url = self._start_web(
            upstream_url,
            identity_mode="trusted-header",
            project_claims_header="X-Trusted-Projects",
        )
        status, _, _ = http_request(
            base_url,
            "GET",
            "/api/v1/tasks",
            headers={
                "X-Authenticated-Subject": "actor:U7",
                "X-Trusted-Projects": "P10",
                "X-Authenticated-Projects": "P9",
                "X-Actor": "actor:EVIL",
            },
        )
        self.assertEqual(status, 200)
        record = upstream.records[-1]
        self.assertEqual(record["headers"]["x-trusted-projects"], "P10")
        self.assertNotIn("x-authenticated-projects", record["headers"])
        self.assertNotIn("x-actor", record["headers"])

        # A browser-supplied default-named header is ignored when the configured
        # claims header is absent.
        status, _, _ = http_request(
            base_url,
            "GET",
            "/api/v1/tasks",
            headers={
                "X-Authenticated-Subject": "actor:U7",
                "X-Authenticated-Projects": "P9",
            },
        )
        self.assertEqual(status, 200)
        self.assertNotIn(
            "x-authenticated-projects",
            upstream.records[-1]["headers"],
        )
        self.assertNotIn(
            "x-trusted-projects",
            upstream.records[-1]["headers"],
        )

        status, _, payload = http_request(
            base_url,
            "GET",
            "/identity",
            headers={
                "X-Authenticated-Subject": "actor:U7",
                "X-Trusted-Projects": "P10, P11",
                "X-Authenticated-Projects": "P9",
            },
        )
        self.assertEqual(status, 200)
        identity = json.loads(payload)
        self.assertEqual(identity["projectClaimsHeader"], "X-Trusted-Projects")
        self.assertEqual(identity["projects"], ["P10", "P11"])

    def test_trusted_mode_custom_header_and_missing_or_duplicate_identity(self):
        upstream, upstream_url = self._start_upstream()
        _, base_url = self._start_web(
            upstream_url,
            identity_mode="trusted-header",
            identity_header="X-Forwarded-User",
        )
        status, _, _ = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?projectId=P9",
            headers={
                "X-Forwarded-User": "actor:U9",
                "X-Actor": "actor:EVIL",
            },
        )
        self.assertEqual(status, 200)
        record = upstream.records[-1]
        self.assertEqual(record["headers"]["x-forwarded-user"], "actor:U9")
        self.assertNotIn("x-actor", record["headers"])
        upstream_count = len(upstream.records)

        # Lowercase header names are matched case-insensitively.
        status, _, _ = http_request(
            base_url,
            "GET",
            "/api/v1/tasks",
            headers={"x-forwarded-user": "actor:U10"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            upstream.records[-1]["headers"]["x-forwarded-user"],
            "actor:U10",
        )
        upstream_count = len(upstream.records)

        # Missing trusted header: rejected locally, X-Actor is not promoted.
        status, headers, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks",
            headers={"X-Actor": "actor:U9"},
        )
        self.assertEqual(status, 401)
        self.assertEqual(headers["cache-control"], "no-store")
        body = json.loads(payload)
        self.assertEqual(body["code"], "UNAUTHENTICATED")
        self.assertIn("X-Forwarded-User is missing", body["message"])
        self.assertEqual(len(upstream.records), upstream_count)

        # Duplicate trusted header lines are ambiguous and rejected.
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks",
            raw_headers=[
                ("X-Forwarded-User", "actor:U9"),
                ("X-Forwarded-User", "actor:EVIL"),
            ],
        )
        self.assertEqual(status, 401)
        self.assertIn("ambiguous", json.loads(payload)["message"])
        self.assertEqual(len(upstream.records), upstream_count)

        # An empty trusted header is rejected too.
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks",
            headers={"X-Forwarded-User": "   "},
        )
        self.assertEqual(status, 401)
        self.assertIn("empty", json.loads(payload)["message"])
        self.assertEqual(len(upstream.records), upstream_count)

    def test_trusted_identity_health_and_static_endpoints(self):
        upstream, upstream_url = self._start_upstream()
        _, base_url = self._start_web(
            upstream_url,
            identity_mode="trusted",
        )

        # Static shell and local healthcheck do not require an identity header.
        status, _, _ = http_request(base_url, "GET", "/")
        self.assertEqual(status, 200)
        status, headers, payload = http_request(base_url, "GET", "/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertEqual(
            json.loads(payload),
            {"status": "ok", "identityMode": "trusted-header"},
        )

        status, headers, payload = http_request(
            base_url,
            "GET",
            "/identity",
            headers={
                "X-Authenticated-Subject": "actor:U7",
                "X-Actor": "actor:EVIL",
                "X-Authenticated-Projects": "P9, P10",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertEqual(
            json.loads(payload),
            {
                "mode": "trusted-header",
                "identityHeader": "X-Authenticated-Subject",
                "actor": "actor:U7",
                "authenticated": True,
                "actorEditable": False,
                "projectClaimsHeader": "X-Authenticated-Projects",
                "projects": ["P9", "P10"],
                "rolesHeader": "X-Authenticated-Roles",
                "roles": [],
                "rolesSource": "none",
                "groupRolePrefix": "role:",
            },
        )

        # Missing or empty project claims are reported as an empty list, not an
        # error; the identity itself is still authenticated.
        for extra_headers, expected_projects in (
            ({}, []),
            ({"X-Authenticated-Projects": "   "}, []),
            ({"X-Authenticated-Projects": '["P10","P9","P10"]'}, ["P10", "P9"]),
        ):
            with self.subTest(extra_headers=extra_headers):
                status, _, payload = http_request(
                    base_url,
                    "GET",
                    "/identity",
                    headers={
                        "X-Authenticated-Subject": "actor:U7",
                        **extra_headers,
                    },
                )
                self.assertEqual(status, 200)
                identity = json.loads(payload)
                self.assertEqual(identity["actor"], "actor:U7")
                self.assertEqual(identity["projects"], expected_projects)
                self.assertEqual(
                    identity["projectClaimsHeader"],
                    "X-Authenticated-Projects",
                )

        status, headers, payload = http_request(base_url, "GET", "/identity")
        self.assertEqual(status, 401)
        self.assertEqual(headers["cache-control"], "no-store")
        identity = json.loads(payload)
        self.assertEqual(identity["mode"], "trusted-header")
        self.assertIsNone(identity["actor"])
        self.assertFalse(identity["authenticated"])
        self.assertFalse(identity["actorEditable"])
        self.assertEqual(identity["code"], "UNAUTHENTICATED")
        self.assertIn("missing", identity["message"])

        status, _, payload = http_request(
            base_url,
            "GET",
            "/identity",
            raw_headers=[
                ("X-Authenticated-Subject", "actor:U7"),
                ("X-Authenticated-Subject", "actor:EVIL"),
            ],
        )
        self.assertEqual(status, 401)
        self.assertIn("ambiguous", json.loads(payload)["message"])

        # Duplicate project claims on /identity are rejected as ambiguous.
        status, _, payload = http_request(
            base_url,
            "GET",
            "/identity",
            raw_headers=[
                ("X-Authenticated-Subject", "actor:U7"),
                ("X-Authenticated-Projects", "P9"),
                ("X-Authenticated-Projects", "P10"),
            ],
        )
        self.assertEqual(status, 400)
        identity = json.loads(payload)
        self.assertEqual(identity["code"], "INVALID_PROJECT_CLAIMS")
        self.assertEqual(identity["mode"], "trusted-header")
        self.assertEqual(identity["actor"], "actor:U7")
        self.assertEqual(identity["projects"], [])
        self.assertEqual(upstream.records, [])
