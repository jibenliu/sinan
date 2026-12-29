"""Proxy roles for ProxyIdentityTests."""

import json

from .fixtures import http_request


class ProxyRoleCases:
    def test_trusted_mode_allows_only_browser_api_surface(self):
        upstream, upstream_url = self._start_upstream()
        _, base_url = self._start_web(
            upstream_url,
            identity_mode="trusted",
        )
        headers = {
            "X-Authenticated-Subject": "actor:U7",
            "X-Authenticated-Projects": "P9, P10",
            "X-Actor": "actor:EVIL",
            "Content-Type": "application/json",
            "Idempotency-Key": "ui-test",
        }
        allowed = [
            ("GET", "/api/v1/health"),
            ("GET", "/api/v1/projects"),
            ("GET", "/api/v1/projects/P9"),
            ("GET", "/api/v1/projects/P9/nodes"),
            ("GET", "/api/v1/projects/P9/overview"),
            ("GET", "/api/v1/tasks?projectId=P9&creator=actor%3AU7"),
            ("POST", "/api/v1/tasks"),
            ("GET", "/api/v1/tasks/task-1"),
            ("GET", "/api/v1/tasks/task-1/events?limit=50"),
            ("GET", "/api/v1/tasks/task-1/context-manifests"),
            (
                "GET",
                "/api/v1/tasks/task-1/context-manifests?limit=100&runId=run-1&afterCursor=0",
            ),
            ("POST", "/api/v1/tasks/task-1/hold"),
            ("POST", "/api/v1/tasks/task-1/commands"),
            ("POST", "/api/v1/tasks/task-1/goals"),
            ("POST", "/api/v1/tasks/task-1/takeover"),
            ("POST", "/api/v1/goals/compile"),
            ("GET", "/api/v1/scenario-packs"),
            ("GET", "/api/v1/scenario-packs/frontend-change"),
            ("GET", "/api/v1/approvals/approval-1"),
            ("POST", "/api/v1/approvals/approval-1/decisions"),
        ]
        for method, path in allowed:
            with self.subTest(method=method, path=path):
                before = len(upstream.records)
                status, _, _ = http_request(
                    base_url,
                    method,
                    path,
                    headers=headers,
                    body={} if method == "POST" else None,
                )
                self.assertEqual(status, 200)
                self.assertEqual(len(upstream.records), before + 1)
                self.assertEqual(
                    upstream.records[-1]["path"],
                    path.replace("/api", "", 1),
                )
                self.assertEqual(
                    upstream.records[-1]["headers"]["x-authenticated-projects"],
                    "P9,P10",
                )
                self.assertEqual(
                    upstream.records[-1]["headers"]["x-authenticated-subject"],
                    "actor:U7",
                )
                self.assertNotIn("x-actor", upstream.records[-1]["headers"])
                self.assertNotIn("x-node-token", upstream.records[-1]["headers"])

        blocked = [
            ("POST", "/api/v1/projects"),
            ("PUT", "/api/v1/projects/P9"),
            ("GET", "/api/v1/projects/"),
            ("GET", "/api/v1/projects/P9?x=1"),
            ("GET", "/api/v1/projects/P9%2Fother"),
            ("GET", "/api/v1/projects/P9/extra"),
            ("GET", "/api/v1/projects/-bad"),
            ("GET", "/api/v1/nodes/N3/commands?afterCursor=0"),
            ("PUT", "/api/v1/nodes/N3/heartbeat"),
            ("GET", "/api/v1/commands/cmd-1"),
            ("POST", "/api/v1/commands/cmd-1/claim"),
            ("POST", "/api/v1/commands/cmd-1/receipts"),
            ("POST", "/api/v1/runs/run-1/approvals"),
            ("POST", "/api/v1/runs/run-1/bundles"),
            ("POST", "/api/v1/pairings"),
            ("POST", "/api/v1/devices/dev-1/revoke"),
            ("GET", "/api/v1/tasks/task-1/goals"),
            ("PUT", "/api/v1/tasks/task-1/goals"),
            ("POST", "/api/v1/tasks/task-1/goals/extra"),
            ("GET", "/api/v1/tasks/task-1/commands"),
            ("GET", "/api/v1/tasks/task-1/takeover"),
            ("PUT", "/api/v1/tasks/task-1/takeover"),
            ("GET", "/api/v1/tasks/task-1/takeover/extra"),
            ("POST", "/api/v1/tasks/task-1/takeover/extra"),
            ("GET", "/api/v1/tasks/task-1/takeover%2Fextra"),
            ("POST", "/api/v1/tasks/task-1/takeover%2Fextra"),
            ("POST", "/api/v1/runs/run-1/takeover"),
            ("GET", "/api/v1/goals/compile"),
            ("PUT", "/api/v1/goals/compile"),
            ("GET", "/api/v1/goals/compile/extra"),
            ("POST", "/api/v1/goals/compile/extra"),
            ("GET", "/api/v1/goals/compile%2Fextra"),
            ("POST", "/api/v1/goals/compile%2Fextra"),
            ("POST", "/api/v1/tasks/task-1/goals/compile"),
            ("POST", "/api/v1/goals"),
            ("POST", "/api/v1/scenario-packs"),
            ("POST", "/api/v1/scenario-packs/frontend-change"),
            ("PUT", "/api/v1/scenario-packs"),
            ("PUT", "/api/v1/scenario-packs/frontend-change"),
            ("GET", "/api/v1/scenario-packs/frontend-change/extra"),
            ("POST", "/api/v1/scenario-packs/frontend-change/extra"),
            ("GET", "/api/v1/scenario-packs/frontend-change%2Fextra"),
            ("POST", "/api/v1/scenario-packs/frontend-change%2Fextra"),
            ("GET", "/api/v1/tasks/task-1/scenario-packs"),
            ("POST", "/api/v1/tasks/task-1/scenario-packs"),
            ("POST", "/api/v1/tasks/task-1/context-manifests"),
            ("PUT", "/api/v1/tasks/task-1/context-manifests"),
            ("GET", "/api/v1/tasks/task-1/context-manifests/extra"),
            ("GET", "/api/v1/tasks/task-1/context-manifests%2Fextra"),
            ("GET", "/api/v1/runs/run-1/context-manifests"),
            ("POST", "/api/v1/runs/run-1/context-manifests"),
            ("GET", "/api/v1/context-manifests?limit=100"),
            ("POST", "/api/v1/tasks/task-1/events"),
            ("GET", "/api/v1/tasks/%2e%2e/runs/run-1/approvals"),
            ("GET", "/api/v1/projects/P9/nodes/N3/commands"),
            ("POST", "/api/v1/projects/P9/overview"),
            ("PUT", "/api/v1/projects/P9/overview"),
            ("GET", "/api/v1/projects/P9/overview/extra"),
            ("POST", "/api/v1/projects/P9/overview/extra"),
            ("GET", "/api/v1/projects/P9/overview%2Fextra"),
            ("POST", "/api/v1/projects/P9/overview%2Fextra"),
            ("GET", "/api/v1/projects/P9/overview/"),
            ("POST", "/api/v1/projects/P9/overview/"),
            ("GET", "/api/v1/projects/P9/nodes/overview"),
            ("GET", "/api/v1/projects/P9/overview%20"),
        ]
        count = len(upstream.records)
        for method, path in blocked:
            with self.subTest(method=method, path=path):
                status, response_headers, payload = http_request(
                    base_url,
                    method,
                    path,
                    headers=headers,
                    body={} if method in {"POST", "PUT"} else None,
                )
                self.assertEqual(status, 403)
                self.assertEqual(response_headers["cache-control"], "no-store")
                self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")
        self.assertEqual(len(upstream.records), count)
        # Methods the web handler does not implement are never proxied either.
        for path in (
            "/api/v1/tasks/task-1/context-manifests",
            "/api/v1/projects/P9/overview",
        ):
            for method in ("DELETE", "PATCH"):
                with self.subTest(method=method, path=path):
                    status, _, _ = http_request(
                        base_url,
                        method,
                        path,
                    )
                    self.assertIn(status, {403, 405, 501})
                    self.assertEqual(len(upstream.records), count)

        # Identity is validated before the route allowlist.
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/runs/run-1/approvals",
        )
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(payload)["code"], "UNAUTHENTICATED")
        self.assertEqual(len(upstream.records), count)


    def test_trusted_roles_header_forwarded_raw_stripped_and_never_authenticates(self):
        upstream, upstream_url = self._start_upstream()
        _, base_url = self._start_web(
            upstream_url,
            identity_mode="trusted-header",
        )
        # Roles are forwarded raw under the configured header; the web proxy is
        # not the role-syntax authority (the coordinator returns INVALID_ROLES).
        status, _, _ = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?limit=50",
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Projects": "P9",
                "X-Authenticated-Roles": "approver, P9:approver",
                "X-Actor": "actor:EVIL",
                "X-Node-Id": "N3",
                "X-Node-Token": "spoofed-node-token",
            },
        )
        self.assertEqual(status, 200)
        record = upstream.records[-1]
        self.assertEqual(
            record["headers"]["x-authenticated-roles"],
            "approver, P9:approver",
        )
        self.assertEqual(record["headers"]["x-authenticated-subject"], "actor:U8")
        self.assertEqual(record["headers"]["x-authenticated-projects"], "P9")
        self.assertNotIn("x-actor", record["headers"])
        self.assertNotIn("x-node-id", record["headers"])
        self.assertNotIn("x-node-token", record["headers"])
        upstream_count = len(upstream.records)

        # JSON-array roles are forwarded unchanged too.
        status, _, _ = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?limit=50",
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Roles": '["approver","P9:approver"]',
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            upstream.records[-1]["headers"]["x-authenticated-roles"],
            '["approver","P9:approver"]',
        )

        # Malformed role text is forwarded raw so the coordinator decides.
        status, _, _ = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?limit=50",
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Roles": "bad role",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            upstream.records[-1]["headers"]["x-authenticated-roles"],
            "bad role",
        )
        upstream_count = len(upstream.records)

        # Roles alone never authenticate; no upstream call is made.
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?limit=50",
            headers={"X-Authenticated-Roles": "approver"},
        )
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(payload)["code"], "UNAUTHENTICATED")
        self.assertEqual(len(upstream.records), upstream_count)

        # Duplicate trusted roles lines are ambiguous and rejected locally.
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?limit=50",
            raw_headers=[
                ("X-Authenticated-Subject", "actor:U8"),
                ("X-Authenticated-Roles", "approver"),
                ("X-Authenticated-Roles", "P9:approver"),
            ],
        )
        self.assertEqual(status, 400)
        body = json.loads(payload)
        self.assertEqual(body["code"], "INVALID_ROLES")
        self.assertIn("ambiguous", body["message"])
        self.assertEqual(len(upstream.records), upstream_count)

        # No roles header and no env allowlist: no roles header is forwarded.
        status, _, _ = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?limit=50",
            headers={"X-Authenticated-Subject": "actor:U8"},
        )
        self.assertEqual(status, 200)
        self.assertNotIn(
            "x-authenticated-roles", upstream.records[-1]["headers"]
        )
        upstream_count = len(upstream.records)

        # A present-but-empty roles header is forwarded as whitespace so the
        # coordinator sees an empty roles context (fail closed) and does not
        # fall back to AC_APPROVER_SUBJECTS. Absent headers are not forwarded.
        status, _, _ = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?limit=50",
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Roles": "   ",
            },
        )
        self.assertEqual(status, 200)
        self.assertIn(
            "x-authenticated-roles", upstream.records[-1]["headers"]
        )
        self.assertEqual(
            upstream.records[-1]["headers"]["x-authenticated-roles"].strip(),
            "",
        )

    def test_trusted_roles_custom_header_and_disabled_mode(self):
        upstream, upstream_url = self._start_upstream()
        _, base_url = self._start_web(
            upstream_url,
            identity_mode="trusted-header",
            roles_header="X-Trusted-Roles",
        )
        status, _, _ = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?limit=50",
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Trusted-Roles": "approver",
                "X-Authenticated-Roles": "spoofed-default",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            upstream.records[-1]["headers"]["x-trusted-roles"], "approver"
        )
        self.assertNotIn(
            "x-authenticated-roles", upstream.records[-1]["headers"]
        )
        status, _, payload = http_request(
            base_url,
            "GET",
            "/identity",
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Trusted-Roles": "approver, P9:approver",
                "X-Authenticated-Roles": "spoofed-default",
            },
        )
        self.assertEqual(status, 200)
        identity = json.loads(payload)
        self.assertEqual(identity["rolesHeader"], "X-Trusted-Roles")
        self.assertEqual(identity["roles"], ["approver", "P9:approver"])

        # Default header alone is ignored when a custom roles header is set.
        status, _, _ = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?limit=50",
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Roles": "approver",
            },
        )
        self.assertEqual(status, 200)
        self.assertNotIn(
            "x-trusted-roles", upstream.records[-1]["headers"]
        )
        self.assertNotIn(
            "x-authenticated-roles", upstream.records[-1]["headers"]
        )

        # Disabled roles header: never read, forwarded or displayed.
        upstream2, upstream_url2 = self._start_upstream()
        _, base_url2 = self._start_web(
            upstream_url2,
            identity_mode="trusted-header",
            roles_header="-",
        )
        status, _, _ = http_request(
            base_url2,
            "GET",
            "/api/v1/tasks?limit=50",
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Roles": "approver",
            },
        )
        self.assertEqual(status, 200)
        self.assertNotIn(
            "x-authenticated-roles", upstream2.records[-1]["headers"]
        )
        status, _, payload = http_request(
            base_url2,
            "GET",
            "/identity",
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Roles": "approver",
            },
        )
        self.assertEqual(status, 200)
        identity = json.loads(payload)
        self.assertIsNone(identity["rolesHeader"])
        self.assertEqual(identity["roles"], [])

    def test_trusted_identity_roles_display_is_permissive_and_scoped(self):
        upstream, upstream_url = self._start_upstream()
        _, base_url = self._start_web(
            upstream_url,
            identity_mode="trusted-header",
        )
        cases = [
            ("approver, P9:approver, approver", ["approver", "P9:approver"]),
            ('["approver","P9:approver"]', ["approver", "P9:approver"]),
            ("", []),
            ("   ", []),
            ("bad role", []),
            ("approver,bad*role", []),
            ("x" * 65, []),
            ("approver,ops|viewer,pilot+1,team/1,level=2", [
                "approver",
                "ops|viewer",
                "pilot+1",
                "team/1",
                "level=2",
            ]),
        ]
        for raw_roles, expected in cases:
            with self.subTest(raw_roles=raw_roles):
                headers = {"X-Authenticated-Subject": "actor:U8"}
                if raw_roles:
                    headers["X-Authenticated-Roles"] = raw_roles
                status, _, payload = http_request(
                    base_url, "GET", "/identity", headers=headers
                )
                self.assertEqual(status, 200)
                identity = json.loads(payload)
                self.assertEqual(identity["actor"], "actor:U8")
                self.assertEqual(identity["roles"], expected)
                self.assertEqual(
                    identity["rolesHeader"], "X-Authenticated-Roles"
                )

        # Missing subject still 401 with roles metadata present but no auth.
        status, _, payload = http_request(
            base_url,
            "GET",
            "/identity",
            headers={"X-Authenticated-Roles": "approver"},
        )
        self.assertEqual(status, 401)
        identity = json.loads(payload)
        self.assertEqual(identity["code"], "UNAUTHENTICATED")
        self.assertEqual(identity["rolesHeader"], "X-Authenticated-Roles")
        self.assertEqual(identity["roles"], ["approver"])
        self.assertFalse(identity["authenticated"])

        # Malformed role tokens are forwarded raw on API calls (coordinator
        # returns 400 INVALID_ROLES); /identity display does not block.
        status, _, _ = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?limit=50",
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Roles": "approver,bad*role",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            upstream.records[-1]["headers"]["x-authenticated-roles"],
            "approver,bad*role",
        )

        # Dev mode never trusts browser-supplied role headers on /identity.
        _, dev_base = self._start_web(upstream_url)
        status, _, payload = http_request(
            dev_base,
            "GET",
            "/identity",
            headers={
                "X-Authenticated-Roles": "approver",
                "X-Authenticated-Subject": "actor:U8",
            },
        )
        self.assertEqual(status, 200)
        identity = json.loads(payload)
        self.assertEqual(identity["mode"], "dev")
        self.assertIsNone(identity["rolesHeader"])
        self.assertEqual(identity["roles"], [])


    def test_trusted_group_role_partition_projects_roles_and_identity(self):
        upstream, upstream_url = self._start_upstream()
        _, base_url = self._start_web(
            upstream_url, identity_mode="trusted-header"
        )

        def call(projects=None, roles=None, subject="actor:U8", path="/api/v1/tasks?limit=50"):
            headers = {"X-Authenticated-Subject": subject}
            if projects is not None:
                headers["X-Authenticated-Projects"] = projects
            if roles is not None:
                headers["X-Authenticated-Roles"] = roles
            status, _, payload = http_request(base_url, "GET", path, headers=headers)
            return status, payload, upstream.records[-1] if upstream.records else None

        # Mixed groups: role-prefixed groups become roles, never projects.
        status, payload, record = call(
            "P9,role:P9:approver,role:approver"
        )
        self.assertEqual(status, 200)
        self.assertEqual(record["headers"]["x-authenticated-projects"], "P9")
        self.assertEqual(
            record["headers"]["x-authenticated-roles"],
            "P9:approver,approver",
        )
        self.assertEqual(record["headers"]["x-authenticated-subject"], "actor:U8")
        status, _, identity_payload = http_request(
            base_url,
            "GET",
            "/identity",
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Projects": "P9,role:P9:approver,role:approver",
            },
        )
        self.assertEqual(status, 200)
        identity = json.loads(identity_payload)
        self.assertEqual(identity["projects"], ["P9"])
        self.assertEqual(identity["roles"], ["P9:approver", "approver"])
        self.assertEqual(identity["rolesSource"], "groups")
        self.assertEqual(identity["groupRolePrefix"], "role:")
        self.assertEqual(identity["rolesHeader"], "X-Authenticated-Roles")

        # Dedupe/order preserved for projects and roles.
        status, _, record = call(
            "P9, P10, P9, role:approver, role:approver, role:P9:approver, role:approver"
        )
        self.assertEqual(status, 200)
        self.assertEqual(record["headers"]["x-authenticated-projects"], "P9,P10")
        self.assertEqual(
            record["headers"]["x-authenticated-roles"],
            "approver,P9:approver",
        )

        # Role-only groups: projects header is forwarded present-but-empty
        # (whitespace) so the coordinator fails closed; roles extracted.
        status, _, record = call("role:P9:approver, role:approver")
        self.assertEqual(status, 200)
        self.assertIn("x-authenticated-projects", record["headers"])
        self.assertEqual(record["headers"]["x-authenticated-projects"].strip(), "")
        self.assertEqual(
            record["headers"]["x-authenticated-roles"],
            "P9:approver,approver",
        )
        status, _, identity_payload = http_request(
            base_url,
            "GET",
            "/identity",
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Projects": "role:P9:approver,role:approver",
            },
        )
        self.assertEqual(status, 200)
        identity = json.loads(identity_payload)
        self.assertEqual(identity["projects"], [])
        self.assertEqual(identity["roles"], ["P9:approver", "approver"])
        self.assertEqual(identity["rolesSource"], "groups")

        # JSON-array groups: filtered projects keep the compact JSON form;
        # role-only JSON forwards whitespace (present-but-empty).
        status, _, record = call('["P9","role:P9:approver","role:approver"]')
        self.assertEqual(status, 200)
        self.assertEqual(record["headers"]["x-authenticated-projects"], '["P9"]')
        self.assertEqual(
            record["headers"]["x-authenticated-roles"],
            "P9:approver,approver",
        )
        status, _, record = call('["role:approver"]')
        self.assertEqual(status, 200)
        self.assertIn("x-authenticated-projects", record["headers"])
        self.assertEqual(record["headers"]["x-authenticated-projects"].strip(), "")
        self.assertEqual(record["headers"]["x-authenticated-roles"], "approver")
        status, _, identity_payload = http_request(
            base_url,
            "GET",
            "/identity",
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Projects": '["P9","role:P9:approver"]',
            },
        )
        self.assertEqual(status, 200)
        identity = json.loads(identity_payload)
        self.assertEqual(identity["projects"], ["P9"])
        self.assertEqual(identity["roles"], ["P9:approver"])

        # Prefix matching is case-sensitive and token-based; without a
        # matching prefix a group remains a project claim (existing behavior).
        status, _, record = call("Role:approver,agent:role:approver")
        self.assertEqual(status, 200)
        self.assertEqual(
            record["headers"]["x-authenticated-projects"],
            "Role:approver,agent:role:approver",
        )
        self.assertNotIn("x-authenticated-roles", record["headers"])
        status, _, identity_payload = http_request(
            base_url,
            "GET",
            "/identity",
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Projects": "Role:approver,agent:role:approver",
            },
        )
        self.assertEqual(status, 200)
        identity = json.loads(identity_payload)
        self.assertEqual(
            identity["projects"], ["Role:approver", "agent:role:approver"]
        )
        self.assertEqual(identity["roles"], [])
        self.assertEqual(identity["rolesSource"], "none")

        # Group roles are forwarded under the configured roles header name.
        upstream_custom, upstream_custom_url = self._start_upstream()
        _, custom_base = self._start_web(
            upstream_custom_url,
            identity_mode="trusted-header",
            roles_header="X-Trusted-Roles",
        )
        status, _, _ = http_request(
            custom_base,
            "GET",
            "/api/v1/tasks?limit=50",
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Projects": "P9,role:P9:approver",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            upstream_custom.records[-1]["headers"]["x-trusted-roles"],
            "P9:approver",
        )
        self.assertNotIn(
            "x-authenticated-roles", upstream_custom.records[-1]["headers"]
        )

        # Custom prefix: only that prefix is extracted; role: remains a project.
        upstream_grp, upstream_grp_url = self._start_upstream()
        _, grp_base = self._start_web(
            upstream_grp_url,
            identity_mode="trusted-header",
            group_role_prefix="grp:",
        )
        status, _, _ = http_request(
            grp_base,
            "GET",
            "/api/v1/tasks?limit=50",
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Projects": "P9,grp:P9:approver,role:approver",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            upstream_grp.records[-1]["headers"]["x-authenticated-projects"],
            "P9,role:approver",
        )
        self.assertEqual(
            upstream_grp.records[-1]["headers"]["x-authenticated-roles"],
            "P9:approver",
        )
        status, _, identity_payload = http_request(
            grp_base,
            "GET",
            "/identity",
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Projects": "P9,grp:P9:approver,role:approver",
            },
        )
        self.assertEqual(status, 200)
        identity = json.loads(identity_payload)
        self.assertEqual(identity["projects"], ["P9", "role:approver"])
        self.assertEqual(identity["roles"], ["P9:approver"])
        self.assertEqual(identity["groupRolePrefix"], "grp:")

        # Disabled prefix ("") restores pre-R7 behavior exactly: no filtering
        # or extraction, role: groups remain project claims, no roles header.
        upstream_off, upstream_off_url = self._start_upstream()
        _, off_base = self._start_web(
            upstream_off_url,
            identity_mode="trusted-header",
            group_role_prefix="",
        )
        status, _, _ = http_request(
            off_base,
            "GET",
            "/api/v1/tasks?limit=50",
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Projects": "P9,role:P9:approver",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            upstream_off.records[-1]["headers"]["x-authenticated-projects"],
            "P9,role:P9:approver",
        )
        self.assertNotIn(
            "x-authenticated-roles", upstream_off.records[-1]["headers"]
        )
        status, _, identity_payload = http_request(
            off_base,
            "GET",
            "/identity",
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Projects": "P9,role:P9:approver",
            },
        )
        self.assertEqual(status, 200)
        identity = json.loads(identity_payload)
        self.assertEqual(identity["projects"], ["P9", "role:P9:approver"])
        self.assertEqual(identity["roles"], [])
        self.assertIsNone(identity["groupRolePrefix"])
        self.assertEqual(identity["rolesSource"], "none")

        # Absent project header never invents claims/roles; allowlist fallback
        # (no roles header) is preserved.
        status, _, record = call(None)
        self.assertEqual(status, 200)
        self.assertNotIn("x-authenticated-projects", record["headers"])
        self.assertNotIn("x-authenticated-roles", record["headers"])
        status, _, identity_payload = http_request(
            base_url,
            "GET",
            "/identity",
            headers={"X-Authenticated-Subject": "actor:U8"},
        )
        self.assertEqual(status, 200)
        identity = json.loads(identity_payload)
        self.assertEqual(identity["projects"], [])
        self.assertEqual(identity["roles"], [])
        self.assertEqual(identity["rolesSource"], "none")
        self.assertEqual(identity["groupRolePrefix"], "role:")

    def test_trusted_group_role_invalid_direct_precedence_and_disabled_roles(self):
        upstream, upstream_url = self._start_upstream()
        _, base_url = self._start_web(
            upstream_url, identity_mode="trusted-header"
        )

        # Malformed/empty group-role suffixes -> 400 INVALID_ROLES on both
        # /identity and API calls; nothing is forwarded and no upstream call is
        # made. Project errors keep INVALID_PROJECT_CLAIMS.
        for groups in (
            "role:",
            "P9,role:",
            "role:bad role",
            "P9,role:bad role",
            "role:bad*role",
            "role:" + "x" * 65,
            '["P9","role:"]',
            "role:approver,role:",
            "P9,role:P9:approver," + ",".join(
                f"role:r{index}" for index in range(65)
            ),
        ):
            with self.subTest(groups=groups):
                before = len(upstream.records)
                status, _, payload = http_request(
                    base_url,
                    "GET",
                    "/api/v1/tasks?limit=50",
                    headers={
                        "X-Authenticated-Subject": "actor:U8",
                        "X-Authenticated-Projects": groups,
                    },
                )
                self.assertEqual(status, 400)
                self.assertEqual(
                    json.loads(payload)["code"], "INVALID_ROLES"
                )
                self.assertNotIn("role:bad", json.loads(payload)["message"])
                self.assertEqual(len(upstream.records), before)
                status, _, payload = http_request(
                    base_url,
                    "GET",
                    "/identity",
                    headers={
                        "X-Authenticated-Subject": "actor:U8",
                        "X-Authenticated-Projects": groups,
                    },
                )
                self.assertEqual(status, 400)
                error = json.loads(payload)
                self.assertEqual(error["code"], "INVALID_ROLES")
                self.assertEqual(error["actor"], "actor:U8")
                self.assertTrue(error["authenticated"])
                self.assertEqual(error["rolesSource"], "none")
                self.assertEqual(error["groupRolePrefix"], "role:")
                if "r64" in groups:
                    self.assertIn("too many role group tokens", error["message"])
                else:
                    self.assertIn("group-role prefix", error["message"])
        # Missing identity takes precedence over malformed groups (401).
        status, _, payload = http_request(
            base_url,
            "GET",
            "/identity",
            headers={"X-Authenticated-Projects": "role:"},
        )
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(payload)["code"], "UNAUTHENTICATED")
        # Project-claim errors keep their existing code.
        for groups in ("P9,*", '{"P9":true}', "[1,2]", "P9,\x07x"):
            with self.subTest(groups=groups):
                status, _, payload = http_request(
                    base_url,
                    "GET",
                    "/api/v1/tasks?limit=50",
                    headers={
                        "X-Authenticated-Subject": "actor:U8",
                        "X-Authenticated-Projects": groups,
                    },
                )
                self.assertEqual(status, 400)
                self.assertEqual(
                    json.loads(payload)["code"], "INVALID_PROJECT_CLAIMS"
                )

        def call(projects, roles, subject="actor:U8"):
            headers = {
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": projects,
            }
            if roles is not None:
                headers["X-Authenticated-Roles"] = roles
            status, _, payload = http_request(
                base_url, "GET", "/api/v1/tasks?limit=50", headers=headers
            )
            return status, payload, upstream.records[-1]

        def identity_for(projects, roles=None, subject="actor:U8"):
            headers = {
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": projects,
            }
            if roles is not None:
                headers["X-Authenticated-Roles"] = roles
            status, _, payload = http_request(
                base_url, "GET", "/identity", headers=headers
            )
            return status, json.loads(payload)

        # Direct roles header is authoritative: never merged with group roles;
        # group tokens are still filtered/validated out of projects.
        status, _, record = call("P9,role:P9:approver", "approver")
        self.assertEqual(status, 200)
        self.assertEqual(record["headers"]["x-authenticated-projects"], "P9")
        self.assertEqual(record["headers"]["x-authenticated-roles"], "approver")
        status, identity = identity_for("P9,role:P9:approver", "approver")
        self.assertEqual(status, 200)
        self.assertEqual(identity["projects"], ["P9"])
        self.assertEqual(identity["roles"], ["approver"])
        self.assertEqual(identity["rolesSource"], "header")
        self.assertEqual(identity["groupRolePrefix"], "role:")

        # Present-but-empty direct roles header stays authoritative and
        # fail-closed: group roles are not substituted; whitespace is forwarded.
        status, _, record = call("P9,role:P9:approver", "   ")
        self.assertEqual(status, 200)
        self.assertEqual(record["headers"]["x-authenticated-projects"], "P9")
        self.assertIn("x-authenticated-roles", record["headers"])
        self.assertEqual(record["headers"]["x-authenticated-roles"].strip(), "")
        status, identity = identity_for("P9,role:P9:approver", "   ")
        self.assertEqual(status, 200)
        self.assertEqual(identity["roles"], [])
        self.assertEqual(identity["rolesSource"], "header")

        # Malformed direct roles header is forwarded raw (coordinator decides),
        # never replaced by group roles; /identity stays permissive display.
        status, _, record = call(
            "P9,role:P9:approver", "approver,bad*role"
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            record["headers"]["x-authenticated-roles"], "approver,bad*role"
        )
        status, identity = identity_for(
            "P9,role:P9:approver", "approver,bad*role"
        )
        self.assertEqual(status, 200)
        self.assertEqual(identity["roles"], [])
        self.assertEqual(identity["rolesSource"], "header")

        # Direct roles + role-only groups: projects still forwarded fail-closed
        # whitespace; only direct roles are forwarded.
        status, _, record = call("role:P9:approver", "approver")
        self.assertEqual(status, 200)
        self.assertIn("x-authenticated-projects", record["headers"])
        self.assertEqual(record["headers"]["x-authenticated-projects"].strip(), "")
        self.assertEqual(record["headers"]["x-authenticated-roles"], "approver")

        # Group validation still applies when a direct roles header is present.
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?limit=50",
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Projects": "P9,role:",
                "X-Authenticated-Roles": "approver",
            },
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(payload)["code"], "INVALID_ROLES")

        # Disabled roles header: groups are still partitioned out of projects,
        # but no roles are forwarded/displayed and source is none.
        upstream2, upstream2_url = self._start_upstream()
        _, base_url2 = self._start_web(
            upstream2_url,
            identity_mode="trusted-header",
            roles_header="-",
        )
        status, _, _ = http_request(
            base_url2,
            "GET",
            "/api/v1/tasks?limit=50",
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Projects": "P9,role:P9:approver",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            upstream2.records[-1]["headers"]["x-authenticated-projects"], "P9"
        )
        self.assertNotIn(
            "x-authenticated-roles", upstream2.records[-1]["headers"]
        )
        status, _, payload = http_request(
            base_url2,
            "GET",
            "/identity",
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Projects": "P9,role:P9:approver",
            },
        )
        self.assertEqual(status, 200)
        identity = json.loads(payload)
        self.assertEqual(identity["projects"], ["P9"])
        self.assertEqual(identity["roles"], [])
        self.assertEqual(identity["rolesSource"], "none")
        self.assertEqual(identity["groupRolePrefix"], "role:")
        self.assertIsNone(identity["rolesHeader"])
