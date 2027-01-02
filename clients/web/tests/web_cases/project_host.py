"""Host bridge security and end-to-end project onboarding through the web API."""

from __future__ import annotations

import json
import re
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from clients.web.host_bridge import HostBridgeError, validate_host_bridge_url
from clients.web.server import _api_path_allowed, create_web_server
from node.host.manager import HostManager
from node.host.server import create_server as create_host_server

from .sources import console_source, i18n_source, simple_source, web_server_source

_DIRECT_OPENER = build_opener(ProxyHandler({}))
WEB_DIR = Path(__file__).resolve().parents[2]


def write_project(parent: Path, name: str = "source") -> tuple[Path, Path]:
    source = parent / name
    source.mkdir(parents=True)
    (source / "acceptance").mkdir()
    (source / "notes.txt").write_text("hello\n", encoding="utf-8")
    (source / "acceptance" / "ac01.json").write_text(
        json.dumps(
            {
                "acceptanceId": "AC01",
                "title": "notes exists",
                "assertions": [
                    {
                        "assertionId": "AC01-1",
                        "kind": "file_exists",
                        "path": "notes.txt",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    profile = source / "project-profile.json"
    profile.write_text(
        json.dumps(
            {
                "schemaVersion": "1",
                "source": ".",
                "assertionPacks": ["acceptance/ac01.json"],
                "workspace": {"allowedModes": ["isolated_copy"]},
            }
        ),
        encoding="utf-8",
    )
    return source, profile


class FakeCoordinator:
    def __init__(self) -> None:
        self.projects: dict[str, dict] = {}
        self.register_error: Exception | None = None

    def client(self, node_id: str, token: str | None):
        coordinator = self

        class Client:
            def register_project(self, worker_node_id, *, payload, idempotency_key):
                if coordinator.register_error is not None:
                    raise coordinator.register_error
                project_id = payload.get("projectId") or "prj-web-1"
                coordinator.projects[project_id] = {
                    **payload,
                    "projectId": project_id,
                    "workerNodeId": worker_node_id,
                }
                return {
                    "created": project_id not in coordinator.projects
                    or True,
                    "project": {
                        "projectId": project_id,
                        "displayName": payload["displayName"],
                    },
                }

            def remove_project(self, worker_node_id, project_id, *, idempotency_key):
                coordinator.projects.pop(project_id, None)
                return {"projectId": project_id, "removed": True}

        return Client()


class HostBridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="sinan-web-bridge-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.source, self.profile = write_project(self.root)
        self.fake = FakeCoordinator()
        self.manager = HostManager(
            coordinator_url="http://127.0.0.1:9",
            data_dir=self.root / "host-data",
            harness="claude",
            host_id="host-web",
            host_label="web-machine",
            admin_token="web-bridge-token",
            argv_builder=lambda _record: [
                sys.executable,
                "-c",
                "import time; time.sleep(30)",
            ],
            coordinator_client_factory=self.fake.client,
        )
        self.host_server = create_host_server(self.manager, port=0)
        self.host_thread = threading.Thread(
            target=self.host_server.serve_forever,
            daemon=True,
        )
        self.host_thread.start()
        host, port = self.host_server.server_address[:2]
        self.host_url = f"http://{host}:{port}"
        self.servers: list = []
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        for server, thread in reversed(self.servers):
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.host_server.shutdown()
        self.host_server.server_close()
        self.host_thread.join(timeout=2)
        self.manager.close()

    def start_web(self, **kwargs):
        web = create_web_server(
            "http://127.0.0.1:9",
            host="127.0.0.1",
            port=0,
            **kwargs,
        )
        thread = threading.Thread(target=web.serve_forever, daemon=True)
        thread.start()
        self.servers.append((web, thread))
        host, port = web.server_address[:2]
        return f"http://{host}:{port}"

    def request(self, base_url: str, method: str, path: str, *, body=None, headers=None):
        merged_headers = dict(headers or {})
        if body is not None and not any(
            key.lower() == "content-type" for key in merged_headers
        ):
            merged_headers["Content-Type"] = "application/json"
        request = Request(
            base_url + path,
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            method=method,
            headers=merged_headers,
        )
        try:
            with _DIRECT_OPENER.open(request, timeout=10) as response:
                raw = response.read()
                return response.status, json.loads(raw) if raw else {}
        except HTTPError as error:
            try:
                raw = error.read()
            finally:
                error.close()
            return error.code, json.loads(raw) if raw else {}

    def bridge_web(self, **kwargs):
        return self.start_web(
            host_bridge_url=self.host_url,
            host_bridge_token="web-bridge-token",
            **kwargs,
        )

    def test_bridge_validates_url_and_never_exposes_token(self):
        for raw in (
            "http://127.0.0.1:8787",
            "http://localhost:8787/",
            "http://[::1]:8787",
        ):
            self.assertTrue(validate_host_bridge_url(raw))
        for raw in (
            "ftp://127.0.0.1:8787",
            "http://user:pass@127.0.0.1:8787",
            "http://127.0.0.1:8787/prefix",
            "http://127.0.0.1:8787/?x=1",
            "http://example.com:8787",
        ):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    validate_host_bridge_url(raw)
        self.assertTrue(
            validate_host_bridge_url(
                "https://host.internal:8787",
                allow_remote=True,
            )
        )
        base = self.bridge_web()
        status, caps = self.request(base, "GET", "/api/v1/host/capabilities")
        self.assertEqual(status, 200)
        self.assertTrue(caps["available"])
        self.assertEqual(caps["hostId"], "host-web")
        raw = json.dumps(caps)
        self.assertNotIn("web-bridge-token", raw)
        self.assertNotIn(self.host_url, raw)
        self.assertNotIn("8787", raw)

    def test_document_draft_needs_validation_and_explicit_confirmation_on_local_bridge(self):
        base = self.bridge_web()
        directory = self.root / "unconfigured"
        directory.mkdir()
        (directory / "README.md").touch()
        body = {"path": str(directory)}
        projects = "/api/v1/host/projects"
        status, preview = self.request(base, "POST", projects + "/preview", body=body)
        self.assertEqual(status, 200)
        draft = preview["profileDraft"]
        self.assertNotIn("validationId", draft)
        validate = {**body, "validateDraft": draft["revision"]}
        status, _ = self.request(base, "POST", projects + "/preview", body=validate,
                                 headers={"Origin": "https://other.example"})
        self.assertEqual(status, 403)
        status, reviewed = self.request(base, "POST", projects + "/preview", body=validate)
        self.assertEqual(status, 200)
        self.assertFalse(reviewed["canAdd"])
        self.assertNotIn("web-bridge-token", json.dumps(reviewed))
        validated = {**body, "validationId": reviewed["profileDraft"]["validationId"]}
        self.assertEqual(self.request(base, "POST", projects, body=validated)[0], 400)
        self.assertEqual(self.fake.projects, {})
        confirmed = {**validated, "confirmDraft": True}
        status, added = self.request(base, "POST", projects, body=confirmed)
        self.assertEqual(status, 201)
        self.assertTrue(added["created"])
        self.assertEqual([p.name for p in directory.iterdir()], ["README.md"])
        self.assertNotIn(str(directory), json.dumps(self.fake.projects))
        self.assertNotIn(validated["validationId"], json.dumps(self.fake.projects))

    def test_general_workspace_enables_an_empty_directory_on_local_bridge(self):
        base = self.bridge_web()
        directory = self.root / "empty-workspace"
        directory.mkdir()
        body = {"path": str(directory)}
        projects = "/api/v1/host/projects"
        status, preview = self.request(base, "POST", projects + "/preview", body=body)
        self.assertEqual(status, 200)
        self.assertIsNone(preview["profileDraft"])
        draft = preview["workspaceDraft"]
        self.assertEqual(draft["kind"], "workspace")
        self.assertNotIn("validationId", draft)
        status, reviewed = self.request(
            base, "POST", projects + "/preview",
            body={**body, "validateDraft": draft["revision"]},
        )
        self.assertEqual(status, 200)
        validation_id = reviewed["workspaceDraft"]["validationId"]
        self.assertNotIn("web-bridge-token", json.dumps(reviewed))
        status, _ = self.request(
            base, "POST", projects,
            body={**body, "confirmDraft": True, "draftKind": "workspace",
                  "validationId": validation_id},
        )
        self.assertEqual(status, 201)
        self.assertEqual(list(directory.iterdir()), [])
        self.assertNotIn(str(directory), json.dumps(self.fake.projects))

    def test_refresh_is_local_post_only_and_forwards_only_once(self):
        base = self.bridge_web()
        path = "/api/v1/host/projects/refresh"
        scan = {"projectId": "P9"}
        run = dict(scan, validateCodeDraft="a" * 64, confirmTestRun=True,
                   relatedRevisions=["b" * 64, "c" * 64, "d" * 64])
        apply = dict(scan, codeRevision=run["validateCodeDraft"], confirmCodeDraft=True,
                     validationId="e" * 64, relatedRevisions=run["relatedRevisions"])
        bridge = self.servers[-1][0].host_bridge
        with patch.object(bridge, "_request", return_value=scan) as request:
            for method, suffix, headers, status in (
                ("GET", "", {}, 405),
                ("DELETE", "", {}, 405),
                ("POST", "?x=1", {}, 400),
                ("POST", "/", {}, 404),
                ("POST", "", {"Origin": "https://other.example"}, 403),
                ("POST", "", {"Content-Type": "text/plain"}, 415),
            ):
                with self.subTest(method=method, suffix=suffix, headers=headers):
                    self.assertEqual(self.request(base, method, path + suffix, body=scan, headers=headers)[0], status)
            request.assert_not_called()
            for payload, timeout in ((scan, 35), (run, 140), (apply, 35)):
                self.assertEqual(self.request(base, "POST", path, body=payload, headers={"Origin": base}), (200, scan))
                request.assert_called_once_with("POST", "/v1/projects/refresh", body=payload, timeout=timeout)
                request.reset_mock()
            preview = dict(run, path=str(self.source))
            del preview["projectId"]
            self.assertEqual(self.request(base, "POST", "/api/v1/host/projects/preview", body=preview)[0], 200)
            request.assert_called_once_with("POST", "/v1/projects/preview", body=preview, timeout=140)

    def test_reviewed_test_setup_needs_confirmation_through_web_bridge(self):
        base = self.bridge_web()
        source = self.root / "code-project"
        (source / "src").mkdir(parents=True)
        (source / "tests").mkdir()
        (source / "src" / "number.py").write_text("x = 1", encoding="utf-8")
        (source / "tests" / "test_number.py").write_text(
            "import unittest", encoding="utf-8"
        )
        (source / "pyproject.toml").touch()
        probe = {
            "state": "OK",
            "counts": {"pass": 1, "fail": 0, "skip": 0},
            "cases": {"test_number.example": "PASS"},
            "testSourceDigest": "sha256:" + "a" * 64,
        }
        with patch(
            "node.host.code_draft.starter_command",
            return_value=[sys.executable, "-I", "-V"],
        ), patch(
            "node.host.code_draft.starter_runtime_files",
            return_value=(Path(sys.executable),),
        ), patch("node.host.code_draft.TestSuiteRunner.probe", return_value=probe):
            projects = "/api/v1/host/projects"
            status, preview = self.request(
                base, "POST", projects + "/preview", body={"path": str(source)}
            )
            self.assertEqual(status, 200, preview)
            draft = next(item for item in preview["codeDrafts"] if item["status"] == "ready")
            review_body = {
                "path": str(source),
                "validateCodeDraft": draft["revision"],
                "confirmTestRun": True,
            }
            status, reviewed = self.request(base, "POST", projects + "/preview", body=review_body)
            self.assertEqual(status, 200, reviewed)
            selected = next(
                item for item in reviewed["codeDrafts"] if "validationId" in item
            )
            status, added = self.request(
                base,
                "POST",
                projects,
                body={
                    "path": str(source),
                    "confirmCodeDraft": True,
                    "codeRevision": selected["revision"],
                    "validationId": selected["validationId"],
                    "projectId": "P11",
                    "nodeId": "N5",
                },
            )
            self.assertEqual(status, 201, added)
            project_id = added["project"]["projectId"]
            self.assertTrue(added["project"]["canConfigureTestSetup"])
            self.assertIsNone(added["project"]["testSetup"])
            path = f"/api/v1/host/projects/{project_id}/test-setup"
            body = {
                "enabled": True,
                "command": "python -c 'pass'",
                "timeoutSeconds": 120,
                "confirmSetup": False,
            }
            self.assertEqual(self.request(base, "GET", path)[0], 405)
            self.assertEqual(self.request(base, "POST", path + "?x=1", body=body)[0], 400)
            status, error = self.request(base, "POST", path, body=body)
            self.assertEqual(status, 422, error)
            self.assertEqual(error["code"], "INVALID_REQUEST")
            status, updated = self.request(
                base, "POST", path, body={**body, "confirmSetup": True}
            )
            self.assertEqual(status, 200, updated)
            self.assertEqual(
                updated["project"]["testSetup"]["command"], ["python", "-c", "pass"]
            )
            self.assertEqual(updated["project"]["testSetup"]["timeoutSeconds"], 120)
            self.assertEqual(
                updated["project"]["testSetup"]["commandText"], "python -c pass"
            )
            self.assertNotIn("python -c pass", json.dumps(self.fake.projects))
            status, disabled = self.request(
                base,
                "POST",
                path,
                body={
                    "enabled": False,
                    "command": None,
                    "timeoutSeconds": 120,
                    "confirmSetup": False,
                },
            )
            self.assertEqual(status, 200, disabled)
            self.assertIsNone(disabled["project"]["testSetup"])
            reset_path = f"/api/v1/host/projects/{project_id}/reset-profile"
            self.assertEqual(self.request(base, "GET", reset_path)[0], 405)
            self.assertEqual(
                self.request(base, "POST", reset_path + "?x=1", body={})[0], 400
            )
            status, error = self.request(
                base, "POST", reset_path, body={"confirmReset": False}
            )
            self.assertEqual(status, 400, error)
            self.assertEqual(error["code"], "INVALID_REQUEST")
            status, reset = self.request(
                base, "POST", reset_path, body={"confirmReset": True}
            )
            self.assertEqual(status, 200, reset)
            self.assertTrue(reset["project"]["canRefreshCode"])
            self.assertFalse(reset["project"]["canResetProfile"])
            self.assertFalse(reset["project"]["canConfigureTestSetup"])
            self.assertIsNone(reset["project"]["testSetup"])
            self.assertFalse(reset["project"]["profileSummary"]["hasTestRunnerConfig"])
            status, error = self.request(
                base, "POST", reset_path, body={"confirmReset": True}
            )
            self.assertEqual(status, 409, error)
            self.assertEqual(error["code"], "PROFILE_ALREADY_GENERAL")
            self.assertEqual(
                self.request(
                    base,
                    "POST",
                    f"{projects}/P12/test-setup",
                    body={**body, "confirmSetup": True},
                )[0],
                404,
            )

    def test_preview_add_list_remove_through_web_bridge(self):
        base = self.bridge_web()
        status, listing = self.request(
            base,
            "GET",
            "/api/v1/host/fs/directories?path=" + str(self.root).replace("/", "%2F"),
        )
        self.assertEqual(status, 200)
        self.assertIn("source", [entry["name"] for entry in listing["entries"]])
        status, preview = self.request(
            base,
            "POST",
            "/api/v1/host/projects/preview",
            body={"path": str(self.source)},
        )
        self.assertEqual(status, 200, preview)
        self.assertTrue(preview["canAdd"])
        self.assertEqual(
            preview["profileCandidates"][0]["relativePath"],
            "project-profile.json",
        )
        status, added = self.request(
            base,
            "POST",
            "/api/v1/host/projects",
            body={
                "path": str(self.source),
                "profilePath": str(self.profile),
                "projectId": "P9",
                "displayName": "Bridge project",
                "nodeId": "N3",
            },
        )
        self.assertEqual(status, 201, added)
        self.assertTrue(added["created"])
        self.assertEqual(added["project"]["projectId"], "P9")
        self.assertIn("P9", self.fake.projects)
        status, projects = self.request(base, "GET", "/api/v1/host/projects")
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["projectId"] for item in projects["projects"]],
            ["P9"],
        )
        # Host-local paths may appear only in the Host Admin view, never in the
        # coordinator registration payload.
        self.assertNotIn(str(self.source), json.dumps(self.fake.projects))
        published = self.root / "published-from-bridge"
        status, updated = self.request(
            base,
            "POST",
            "/api/v1/host/projects/P9/output",
            body={"applyToSource": False, "directory": str(published)},
        )
        self.assertEqual(status, 200, updated)
        self.assertEqual(
            updated["project"]["outputSettings"]["directory"],
            str(published.resolve()),
        )
        self.assertEqual(
            updated["project"]["outputSettings"]["applyToSource"], False
        )
        self.assertNotIn(str(published), json.dumps(self.fake.projects))

        # Wrong methods and malformed paths are rejected by the bridge itself.
        status, error = self.request(base, "POST", "/api/v1/host/capabilities", body={})
        self.assertEqual(status, 405)
        self.assertEqual(error["code"], "METHOD_NOT_ALLOWED")
        status, error = self.request(base, "GET", "/api/v1/host/projects?x=1")
        self.assertEqual(status, 400)
        status, error = self.request(base, "POST", "/api/v1/host/projects/preview?x=1", body={})
        self.assertEqual(status, 400)
        status, error = self.request(base, "GET", "/api/v1/host/fs/directories?other=1")
        self.assertEqual(status, 400)
        status, error = self.request(base, "GET", "/api/v1/host/unknown")
        self.assertEqual(status, 404)
        status, error = self.request(base, "GET", "/api/v1/host/projects/")
        self.assertEqual(status, 404)
        status, error = self.request(base, "GET", "/api/v1/host/status")
        self.assertEqual(status, 404)
        # CSRF/origin and content-type defenses for state-changing bridge calls.
        status, error = self.request(
            base,
            "POST",
            "/api/v1/host/projects",
            body={"path": str(self.source), "profilePath": str(self.profile)},
            headers={"Origin": "http://evil.example"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(error["code"], "HOST_BRIDGE_ORIGIN_FORBIDDEN")
        status, error = self.request(
            base,
            "POST",
            "/api/v1/host/projects",
            body={"path": str(self.source), "profilePath": str(self.profile)},
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(status, 415)
        self.assertEqual(error["code"], "UNSUPPORTED_MEDIA_TYPE")
        host = base.split("://", 1)[1]
        status, error = self.request(
            base,
            "DELETE",
            "/api/v1/host/projects/P9",
            headers={"Origin": "http://evil.example"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(error["code"], "HOST_BRIDGE_ORIGIN_FORBIDDEN")
        # Same-origin requests are allowed after the valid add above.
        status, error = self.request(
            base,
            "DELETE",
            "/api/v1/host/projects/P9",
            headers={"Origin": f"http://{host}"},
        )
        self.assertEqual(status, 200, error)
        # Re-add so the later legitimate removal below still exercises the flow.
        status, added_again = self.request(
            base,
            "POST",
            "/api/v1/host/projects",
            body={
                "path": str(self.source),
                "profilePath": str(self.profile),
                "projectId": "P9",
                "displayName": "Bridge project",
                "nodeId": "N3",
            },
            headers={"Origin": f"http://{host}"},
        )
        self.assertEqual(status, 201, added_again)
        status, error = self.request(
            base,
            "POST",
            "/api/v1/host/projects",
            body={"path": "/", "profilePath": str(self.profile)},
        )
        self.assertEqual(status, 422)
        self.assertEqual(error["code"], "UNSAFE_PATH")
        status, removed = self.request(base, "DELETE", "/api/v1/host/projects/P9")
        self.assertEqual(status, 200, removed)
        self.assertTrue(removed["removed"])
        self.assertNotIn("P9", self.fake.projects)
        self.assertEqual(
            self.request(base, "GET", "/api/v1/host/projects")[1]["projects"],
            [],
        )

    def test_disabled_and_trusted_bridge_gates(self):
        plain = self.start_web()
        status, caps = self.request(plain, "GET", "/api/v1/host/capabilities")
        self.assertEqual(status, 200)
        self.assertFalse(caps["available"])
        self.assertEqual(caps["reason"], "not_configured")
        status, error = self.request(plain, "GET", "/api/v1/host/projects")
        self.assertEqual(status, 503)
        self.assertEqual(error["code"], "HOST_BRIDGE_UNAVAILABLE")
        refresh = "/api/v1/host/projects/refresh"
        self.assertEqual(self.request(plain, "POST", refresh, body={})[0], 503)

        trusted_off = self.start_web(
            identity_mode="trusted-header",
            host_bridge_url=self.host_url,
            host_bridge_token="web-bridge-token",
        )
        status, error = self.request(
            trusted_off,
            "GET",
            "/api/v1/host/capabilities",
        )
        self.assertEqual(status, 401)
        identity = {
            "X-Authenticated-Subject": "actor:U7",
            "X-Authenticated-Projects": "P9",
        }
        status, caps = self.request(
            trusted_off,
            "GET",
            "/api/v1/host/capabilities",
            headers=identity,
        )
        self.assertEqual(status, 200)
        self.assertFalse(caps["available"])
        self.assertEqual(caps["reason"], "trusted_identity_mode")
        status, error = self.request(
            trusted_off,
            "GET",
            "/api/v1/host/projects",
            headers=identity,
        )
        self.assertEqual(status, 503)
        self.assertEqual(self.request(trusted_off, "POST", refresh, headers=identity, body={})[0], 503)

        trusted_on = self.start_web(
            identity_mode="trusted-header",
            host_bridge_url=self.host_url,
            host_bridge_token="web-bridge-token",
            host_bridge_allow_trusted=True,
        )
        status, error = self.request(
            trusted_on,
            "GET",
            "/api/v1/host/projects",
        )
        self.assertEqual(status, 401)
        self.assertEqual(self.request(trusted_on, "POST", refresh, body={})[0], 401)
        status, caps = self.request(
            trusted_on,
            "GET",
            "/api/v1/host/capabilities",
            headers=identity,
        )
        self.assertEqual(status, 200)
        self.assertTrue(caps["available"])
        status, projects = self.request(
            trusted_on,
            "GET",
            "/api/v1/host/projects",
            headers=identity,
        )
        self.assertEqual(status, 200)
        self.assertEqual(projects["projects"], [])

    def test_bad_host_token_degrades_capabilities_and_fails_routes(self):
        base = self.start_web(
            host_bridge_url=self.host_url,
            host_bridge_token="wrong-token",
        )
        status, caps = self.request(base, "GET", "/api/v1/host/capabilities")
        self.assertEqual(status, 200)
        self.assertFalse(caps["available"])
        self.assertEqual(caps["reason"], "HOST_UNAUTHENTICATED")
        status, error = self.request(base, "GET", "/api/v1/host/projects")
        self.assertEqual(status, 401)
        self.assertEqual(error["code"], "HOST_UNAUTHENTICATED")

    def test_project_allowlist_matches_coordinator_routes(self):
        self.assertTrue(_api_path_allowed("/api/v1/projects", "GET"))
        self.assertTrue(_api_path_allowed("/api/v1/projects/P9", "GET"))
        self.assertTrue(
            _api_path_allowed("/api/v1/projects/prj-abc.1_x:y", "GET")
        )
        for method, path in (
            ("POST", "/api/v1/projects"),
            ("DELETE", "/api/v1/projects/P9"),
            ("GET", "/api/v1/projects/P9?x=1"),
            ("GET", "/api/v1/projects/"),
            ("GET", "/api/v1/projects/P9%2Fother"),
            ("POST", "/api/v1/host/projects"),
            ("GET", "/api/v1/host/capabilities"),
        ):
            self.assertFalse(_api_path_allowed(path, method), f"{method} {path}")


class ProjectUiCases(unittest.TestCase):
    def test_project_switcher_and_target_confirmation_source_contract(self):
        console = WEB_DIR / "console"
        main_js = console_source()
        project_shell_files = (
            "projects.js",
            "projects/modal.js",
            "projects/modal-view.js",
            "projects/helpers.js",
        )
        shell_js = "\n".join(
            (console / "shell" / name).read_text() for name in project_shell_files
        )
        core_js = (console / "core" / "projects.js").read_text()
        navigation_js = (console / "shell" / "navigation.js").read_text()
        simple_js = simple_source()
        review_js = (console / "wizard" / "review.js").read_text()
        nodes_js = (console / "wizard" / "nodes.js").read_text()
        tasks_js = (WEB_DIR / "legacy" / "tasks.js").read_text()
        app_js = (WEB_DIR / "app.js").read_text()
        server_py = web_server_source()
        for token in (
            'from "../shell/projects.js"',
            "createProjectManager(",
            "projectSwitching",
            'projectManager.refresh()',
            "loadApproverQueue(state.project)",
            "state.project = queryProjectValue() || \"\"",
        ):
            self.assertIn(token, main_js, token)
        for token in (
            "createProjectManager",
            "normalizeProjectList",
            "normalizeProjectPreview",
            "consoleProjectSwitcherButton",
            "consoleProjectSwitcherPanel",
            "consoleProjectSwitcherName",
            "consoleAddProject",
            "consoleProjectModal",
            "projectAddSubmit",
            "data-project-profile",
            "data-project-test-setup",
            "data-project-reset-profile",
            "openTestSetupModal",
            "openResetModal",
            "HOST_BRIDGE_ORIGIN_FORBIDDEN",
        ):
            haystack = shell_js + core_js
            if token == "HOST_BRIDGE_ORIGIN_FORBIDDEN":
                haystack = server_py
            self.assertIn(token, haystack, token)
        self.assertIn("projectManager", navigation_js)
        self.assertIn("buildSwitcher", navigation_js)
        self.assertIn("wizardSimpleTarget", simple_js)
        self.assertIn("selectedNodeView", simple_js)
        self.assertIn("data-project-summary", review_js)
        self.assertIn("selectedNodeView", review_js)
        self.assertIn("selectedNodeView", nodes_js)
        self.assertIn("selectedNodeView,", nodes_js)
        self.assertIn("taskListQueueProjectId", tasks_js)
        self.assertIn("params.set(\"projectId\", taskListQueueProjectId)", tasks_js)
        self.assertIn("loadApproverQueue(projectId = null)", app_js)
        self.assertNotIn('ACBridge.getProject() || "P9"', app_js)
        self.assertNotIn('scope.project || "P9"', nodes_js)

    def test_simple_and_advanced_target_copy_is_bi_lingual(self):
        i18n = i18n_source()
        for key in (
            "wizardSimpleTargetTitle",
            "wizardSimpleTargetProject",
            "wizardSimpleTargetNode",
            "wizardSimpleTargetHost",
            "wizardSummaryTarget",
            "wizardNodeHost",
            "projectSwitcherTitle",
            "projectAddSubmit",
        ):
            self.assertGreaterEqual(
                len(re.findall(rf'(?:^|\s)"?{key}"?\s*:', i18n, re.M)),
                2,
                f"{key} must exist in both locales",
            )
