"""Static http for WebClientTests."""

import http.client
import json
import threading
from concurrent.futures import ThreadPoolExecutor

from clients.web.server import STATIC_ROUTES

from .fixtures import http_request
from .sources import WEB_DIR


class StaticHttpCases:
    def test_healthz_and_identity_endpoints_in_dev_mode(self):
        status, headers, payload = http_request(
            self.base_url,
            "GET",
            "/healthz",
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertEqual(
            json.loads(payload),
            {"status": "ok", "identityMode": "dev"},
        )

        status, headers, payload = http_request(
            self.base_url,
            "GET",
            "/identity",
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control"], "no-store")
        identity = json.loads(payload)
        self.assertEqual(identity["mode"], "dev")
        self.assertIsNone(identity["actor"])
        self.assertIsNone(identity["identityHeader"])
        self.assertIsNone(identity["projectClaimsHeader"])
        self.assertEqual(identity["projects"], [])
        self.assertTrue(identity["actorEditable"])
        self.assertFalse(identity["authenticated"])

        status, headers, payload = http_request(
            self.base_url,
            "POST",
            "/identity",
        )
        self.assertEqual(status, 405)
        self.assertEqual(headers["allow"], "GET")

        status, headers, payload = http_request(
            self.base_url,
            "POST",
            "/app.js",
        )
        self.assertEqual(status, 405)
        self.assertEqual(headers["allow"], "GET")

    def test_missing_static_asset_returns_404(self):
        status, headers, payload = http_request(
            self.base_url,
            "GET",
            "/icons/missing.png",
        )
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(payload)["code"], "NOT_FOUND")

    def test_parallel_static_and_api_burst_has_no_resets_or_500s(self):
        """Concurrent console assets + API proxy reads survive bursty loads.

        Reproduces the UI capture failure mode: a browser/tabs open the whole
        console module graph while API calls are in flight.  Every request uses
        its own connection (no keep-alive reuse), started together behind a
        barrier, repeated over several rounds; any reset/timeout/5xx or
        mismatched static payload fails the test.
        """
        self.assertEqual(self.web.request_queue_size, 128)
        self.assertTrue(self.web.daemon_threads)
        status, created = self.create_task_via_proxy(client_task_id="ui-task-burst")
        self.assertEqual(status, 201, created)
        web_dir = WEB_DIR
        static_paths = [
            "/index.html",
            "/app.js",
            "/styles.css",
            "/console/console.css",
            "/console/css/base.css",
            "/console/css/final.css",
            "/console/main.js",
            "/console/wizard.js",
            "/console/core/dom.js",
            "/console/core/i18n/en-shell.js",
            "/console/core/goal.js",
            "/console/core/sop.js",
            "/console/core/workbench.js",
            "/console/core/stage3b.js",
            "/console/core/control.js",
            "/console/core/ui.js",
            "/console/core/review.js",
            "/console/core/prefs.js",
            "/sw.js",
        ]
        api_paths = [
            "/api/v1/health",
            "/api/v1/health",
            "/api/v1/scenario-packs",
            "/api/v1/tasks?projectId=P9&limit=10",
            "/api/v1/tasks?projectId=P9&limit=10",
            "/api/v1/scenario-packs",
        ]
        jobs = []
        for path in static_paths:
            route = STATIC_ROUTES[path]
            jobs.append(
                (
                    "static",
                    path,
                    (web_dir / route[0]).read_bytes(),
                    route[2],
                    route[1].split(";")[0],
                )
            )
        for path in api_paths:
            jobs.append(("api", path, None, None, None))
        self.assertEqual(len(jobs), 25)
        rounds = 3
        for round_index in range(rounds):
            barrier = threading.Barrier(len(jobs), timeout=10)
            failures = []

            def fetch(job):
                kind, path, expected, cache_control, content_type = job
                connection = http.client.HTTPConnection(
                    "127.0.0.1", self.web.server_address[1], timeout=10
                )
                try:
                    barrier.wait()
                    headers = (
                        {"X-Actor": "actor:U7"}
                        if path.startswith("/api/")
                        else {}
                    )
                    connection.request("GET", path, headers=headers)
                    response = connection.getresponse()
                    payload = response.read()
                    return {
                        "kind": kind,
                        "path": path,
                        "status": response.status,
                        "headers": {
                            name.lower(): value
                            for name, value in response.getheaders()
                        },
                        "payload": payload,
                        "expected": expected,
                        "cacheControl": cache_control,
                        "contentType": content_type,
                    }
                except Exception as error:  # noqa: BLE001 - report exact cause
                    return {
                        "kind": kind,
                        "path": path,
                        "error": f"{type(error).__name__}: {error}",
                    }
                finally:
                    connection.close()

            with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
                results = list(pool.map(fetch, jobs))
            for result in results:
                if "error" in result:
                    failures.append(
                        f"round {round_index + 1} {result['path']}: {result['error']}"
                    )
                    continue
                if result["status"] != 200:
                    failures.append(
                        f"round {round_index + 1} {result['path']}: HTTP {result['status']}"
                    )
                    continue
                if result["kind"] == "static":
                    if result["payload"] != result["expected"]:
                        failures.append(
                            f"round {round_index + 1} {result['path']}: payload mismatch"
                        )
                    if result["cacheControl"] not in result["headers"].get(
                        "cache-control", ""
                    ):
                        failures.append(
                            f"round {round_index + 1} {result['path']}: "
                            f"cache-control {result['headers'].get('cache-control')!r}"
                        )
                    if result["contentType"] not in result["headers"].get(
                        "content-type", ""
                    ):
                        failures.append(
                            f"round {round_index + 1} {result['path']}: "
                            f"content-type {result['headers'].get('content-type')!r}"
                        )
                else:
                    try:
                        parsed = json.loads(result["payload"])
                    except ValueError as error:
                        failures.append(
                            f"round {round_index + 1} {result['path']}: invalid JSON ({error})"
                        )
                        continue
                    if result["path"].startswith("/api/v1/health"):
                        if not isinstance(parsed, dict) or parsed.get("status") != "ok":
                            failures.append(
                                f"round {round_index + 1} {result['path']}: "
                                f"unexpected health payload {parsed!r}"
                            )
                    elif result["path"].startswith("/api/v1/tasks"):
                        items = parsed.get("items") if isinstance(parsed, dict) else None
                        if not isinstance(items, list) or not any(
                            isinstance(item, dict)
                            and item.get("clientTaskId") == "ui-task-burst"
                            for item in items
                        ):
                            failures.append(
                                f"round {round_index + 1} {result['path']}: "
                                "created task missing from burst list"
                            )
                    elif result["path"].startswith("/api/v1/scenario-packs"):
                        packs = parsed.get("packs") if isinstance(parsed, dict) else None
                        if not isinstance(packs, list) or not any(
                            isinstance(pack, dict) and pack.get("id") == "dual-approval"
                            for pack in packs
                        ):
                            failures.append(
                                f"round {round_index + 1} {result['path']}: "
                                "scenario pack catalog incomplete"
                            )
                    else:
                        failures.append(
                            f"round {round_index + 1} {result['path']}: unexpected API path"
                        )
            self.assertEqual(
                failures,
                [],
                f"parallel burst failures in round {round_index + 1}: {failures}",
            )
