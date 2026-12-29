"""Print deterministic local observations for the R0/R2 comparison.

Run with python -m quality.refactor_replay. Only fixture traffic is recorded.
The report contains digests, decision counts and sample requirements. The full
trace, local workspace, synthetic harness and exported files are temporary.
"""

import hashlib
import json
import tempfile
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from clients.web.server import create_web_server
from node.adapters.sync import CoordinatorHttpClient
from node.assertion_pack import validate_pack
from node.core.application.verifier import load_assertion_pack
from node.export_result import export_accepted_result
from node.runner import NodeRunner, acceptance_catalog_for_specs
from node.storage.sqlite.store import LocalNodeStore
from node.tests.test_http_t42_e2e import HttpT42EndToEndTests
from services.coordinator.goal_compiler import compile_goal

NOW = "2026-12-22T09:00:00Z"
REQUIREMENTS = (
    "修改 web/index.html，禁止修改 ac/store.py。只读查询，不写回。",
    "Update the page copy in web/index.html. Do not modify ac/store.py.",
    "用户问“可否修改 /etc/passwd？” 例如修改 routes.js，不要修改 routes.js。",
    "只读查询所有项目，不允许更新目录 ../app。AC01 与 AC02。",
    "Modify src/foo.py. Never change src/foo.py.",
    "更新 src/test.py，验证失败时怎么办？",
    "删除整个仓库，不得修改数据库，允许读取日志。",
)


def digest(value):
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def guide_selection():
    guide = Path("docs/assertion-packs.md")
    sample = guide.read_text().split("A minimal custom pack:", 1)[1]
    block = sample.split("```json", 1)[1].split("```", 1)[0].strip()
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "sample.json"
        path.write_text(block)
        validation = validate_pack(path)
        if not validation.ok:
            raise ValueError(validation.errors)
        specs = load_assertion_pack(path)

    # Observe selection at the verifier boundary without submitting any evidence.
    verify = Mock(return_value={"report": {"allPass": True}, "bundle": {}})
    runner = SimpleNamespace(
        assertion_specs=specs,
        node_id="N3",
        plan_ref="S1",
        runtime=SimpleNamespace(verify_and_submit_bundle=verify),
    )
    NodeRunner._verify(runner, {
        "taskId": "guide-sample",
        "rev": "1",
        "goal": {"acceptanceRefs": [validation.acceptance_id]},
    })
    return {
        "ref": validation.acceptance_id,
        "catalog": [item["acceptanceId"] for item in acceptance_catalog_for_specs(specs)],
        "available": len(specs),
        "selected": len(verify.call_args.kwargs["assertions"]) if verify.called else 0,
        "validationWarnings": validation.warnings,
    }


def web_to_export():
    case = HttpT42EndToEndTests("test_http_t42_main_path_reaches_done")
    try:
        case.setUp()
        web = create_web_server(case.base_url, host="127.0.0.1", port=0)
        case.addCleanup(web.server_close)
        case.addCleanup(web.shutdown)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        case.user = CoordinatorHttpClient(f"http://127.0.0.1:{web.server_port}/api")
        # The original T42 fixture used an in-memory database. The exporter
        # expects a file, so run the same isolated store on both revisions.
        store_path = case.root / "replay.db"
        case.runtime.store = LocalNodeStore(store_path)
        case.addCleanup(case.runtime.store.close)
        case.adapter._clock = case.clock.now
        app = case.server.app
        handle = app.handle
        trace = []

        def record(method, path, headers, body=b""):
            status, response = handle(method, path, headers, body)
            fields = {name.lower(): value for name, value in headers.items()}
            trace.append([
                method, path, status, fields.get("idempotency-key"),
                fields.get("x-actor"), fields.get("x-node-id"),
                json.loads(body or "{}"), response,
            ])
            return status, response

        # Only substitute the workspace UUID source, never the process-wide uuid module.
        ids = SimpleNamespace(uuid4=lambda: uuid.UUID("a0010000-0000-4000-8000-000000000001"))
        with (
            patch.object(app, "handle", record),
            patch("node.workspace.local.uuid", ids),
            patch("node.workspace.local._now", return_value=NOW),
            patch("node.adapters.codex.harness._iso_now", return_value=NOW),
        ):
            case.test_http_t42_main_path_reaches_done()
            result = export_accepted_result(
                task_id="task-1", run_id=None, store_path=store_path,
                workspace_root=case.root / "workspaces", source_path=case.repo,
                out_path=case.root / "export", coordinator=case.base_url,
                node_id="N3", node_token=None,
            )
        tables = (
            "tasks", "runs", "commands", "leases", "approvals", "approval_decisions",
            "evidence_bundles", "context_manifests", "run_events", "outbox", "idempotency_keys",
        )
        return {
            "requests": len(trace),
            "writes": sum(row[0] != "GET" for row in trace),
            "httpSha256": digest(trace),
            "rows": {
                table: case.store.query_one(f"SELECT COUNT(*) AS n FROM {table}")["n"]
                for table in tables
            },
            "exported": result["ok"],
            "phase": result["task"]["phase"],
        }
    finally:
        case.doCleanups()


def main():
    goals = [
        compile_goal(text, actor="actor:U7", generated_at=NOW)
        for text in REQUIREMENTS
    ]
    print(json.dumps({
        "compilerSha256": digest(goals),
        "compilerCases": len(goals),
        "guideSelection": guide_selection(),
        "t42": web_to_export(),
    }, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
