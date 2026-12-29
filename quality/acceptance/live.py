"""Isolated loopback acceptance harness with a real Web proxy, D1 and HTTP API."""
from __future__ import annotations

import json
import secrets
import subprocess
import tempfile
import threading
from contextlib import ExitStack, contextmanager
from pathlib import Path

from clients.web.server import create_web_server
from node.adapters.sync.http import CoordinatorHttpClient
from node.core.application.runtime import NodeRuntime
from node.exploration import ProjectExplorer
from node.storage.sqlite.store import LocalNodeStore
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.identity import trusted_header_actor_resolver
from services.coordinator.service import TaskService
from services.coordinator.store import SqliteStore
from services.coordinator.tests.acceptance_fixture import example, project

ROOT = Path(__file__).resolve().parents[2]


@contextmanager
def serve(server):
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
    thread.start()
    try:
        yield "http://127.0.0.1:" + str(server.server_port)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def main():
    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        (root / "docs").mkdir()
        (root / "docs/spec.md").write_text("订单导出范围为全部筛选结果，按页导出 CSV。")
        settings = project(explore=True)
        settings["mode"] = "REQUIRED"
        db = SqliteStore(root / "coordinator.sqlite")
        stack.callback(db.close)
        service = TaskService(db, enforce_device_scope=True, acceptance_projects={"P9": settings})
        token = secrets.token_urlsafe()
        app = CoordinatorApp(
            service, node_token_map={"N3": token},
            actor_resolver=trusted_header_actor_resolver(
                "X-Authenticated-Subject", projects_header_name="X-Authenticated-Projects",
            ),
        )
        url = stack.enter_context(serve(create_server(app, host="127.0.0.1", port=0)))
        web = stack.enter_context(serve(create_web_server(
            url, host="127.0.0.1", port=0, identity_mode="trusted-header",
        )))
        node = LocalNodeStore(root / "node.sqlite")
        stack.callback(node.close)
        client = CoordinatorHttpClient(url, node_id="N3", node_token=token)
        runtime = NodeRuntime(
            node_id="N3", capability_ref="K1", coordinator=client, project_id="P9",
            harness_name="codex", store=node, capabilities=[{"mode": "MANAGED_WRITE", "action": "write"}],
            project_explorer=ProjectExplorer(
                root=root, project_id="P9", version="docs@1", allowed_paths=["docs"],
                capabilities=settings["effectivePolicy"]["allowedActions"],
            ),
        )
        runtime.heartbeat()
        errors = []
        stop = threading.Event()

        def renew():
            while not stop.wait(.2):
                try:
                    runtime.heartbeat()
                except Exception as error:
                    errors.append(error)
                    break

        thread = threading.Thread(target=renew, daemon=True)
        thread.start()
        try:
            subprocess.run(["node", "quality/ui/run_acceptance_live.mjs"], check=True, cwd=ROOT,
                           input=json.dumps({"webUrl": web, "requirement": example()["requirement"]}),
                           text=True, timeout=55)
        finally:
            stop.set()
            thread.join()
        if errors:
            raise errors[0]
        rows = db.query_all(
            """SELECT t.phase, t.creator, c.confirmed_json FROM tasks t
               JOIN acceptance_contracts c ON c.task_id=t.task_id JOIN commands d ON d.task_id=t.task_id"""
        )
        if len(rows) != 1 or rows[0]["phase"] != "QUEUED" or rows[0]["creator"] != "carol":
            raise AssertionError("expected one authenticated, queued task")
        confirmed = json.loads(rows[0]["confirmed_json"])
        if not confirmed["context"]["projectFacts"] or confirmed["requirement"] != example()["requirement"]:
            raise AssertionError("missing requirement or facts")
        print("PASS one queued task, one initial command and one confirmed contract")


if __name__ == "__main__":
    main()
