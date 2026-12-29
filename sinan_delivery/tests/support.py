"""Test helpers: in-process CLI runner, mock Sinan HTTP server and fixtures."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock
from urllib.parse import urlsplit

from sinan_delivery.cli import main

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TIME = "2026-01-02T03:04:05Z"

PRODUCT_MD = """# 产品文档：演示

## 范围

交付一个离线可运行的交付工作流演示，覆盖计划、人工门禁与只读证据同步。

## 非目标

不自动创建 Sinan 任务，不自动审批。

## 验收标准

- AC-1: 可以创建 campaign 并保存 brief。
- AC-2: 人工门禁记录每个工件的 sha256。

## 风险与未决问题

- 风险：手工修改工件会使审批失效。
"""

ARCH_MD = """# 架构方案：演示

## 架构约束

只使用 Python 标准库；状态遵循单一本地项目根。

## 方案与组件

CLI、本地文件状态、只读 HTTP 客户端。

## 接口与数据

JSON 状态与 Markdown 工件；Sinan 只读 GET。

## 验收对应

AC-1/AC-2 可由人工检查工件与门禁哈希。

## 风险与取舍

- 风险：范围漂移；以已批准计划为边界。
"""

RESEARCH_MD = """# 调研记录：演示

## 问题与范围

确认现有工作流的边界。

## 发现

受控执行与验收由 Sinan 负责。

## 证据与出处

仅来自简报与本地文档。

## 未知与风险

- 未知：外部 agent 命令的可用性。
"""


def clean_env(extra: dict[str, str] | None = None, time: str = DEFAULT_TIME) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("SINAN_")}
    env["SINAN_DELIVERY_NOW"] = time
    if extra:
        env.update(extra)
    return env


def run_cli(
    root: str | os.PathLike[str] | None,
    *args: Any,
    env: dict[str, str] | None = None,
    time: str = DEFAULT_TIME,
) -> tuple[int, str, str]:
    argv: list[str] = []
    if root is not None:
        argv.extend(["--root", str(root)])
    argv.extend(str(arg) for arg in args)
    out = io.StringIO()
    err = io.StringIO()
    with mock.patch.dict(os.environ, clean_env(env, time), clear=True):
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(argv)
    return code, out.getvalue(), err.getvalue()


def run_cli_root_after(
    root: str | os.PathLike[str],
    *args: Any,
    env: dict[str, str] | None = None,
    time: str = DEFAULT_TIME,
) -> tuple[int, str, str]:
    argv = [str(arg) for arg in args] + ["--root", str(root)]
    out = io.StringIO()
    err = io.StringIO()
    with mock.patch.dict(os.environ, clean_env(env, time), clear=True):
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(argv)
    return code, out.getvalue(), err.getvalue()


def run_module(
    args: list[str],
    *,
    root: str | os.PathLike[str] | None = None,
    env: dict[str, str] | None = None,
    time: str = DEFAULT_TIME,
) -> subprocess.CompletedProcess[str]:
    argv = [sys.executable, "-m", "sinan_delivery"]
    if root is not None:
        argv.extend(["--root", str(root)])
    argv.extend(args)
    full_env = clean_env(env, time)
    full_env["PYTHONPATH"] = str(REPO_ROOT) + (
        os.pathsep + full_env["PYTHONPATH"] if full_env.get("PYTHONPATH") else ""
    )
    full_env["PYTHONUTF8"] = "1"
    full_env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        argv,
        cwd=str(REPO_ROOT),
        env=full_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )


class CliTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="sinan-delivery-test-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        code, out, err = self.cli("init")
        self.assertEqual(code, 0, f"init failed: {err}\n{out}")

    def cli(
        self,
        *args: Any,
        env: dict[str, str] | None = None,
        time: str = DEFAULT_TIME,
    ) -> tuple[int, str, str]:
        return run_cli(self.root, *args, env=env, time=time)

    def json_cli(
        self,
        *args: Any,
        env: dict[str, str] | None = None,
        time: str = DEFAULT_TIME,
    ) -> dict[str, Any]:
        argv = [str(arg) for arg in args]
        if "--json" not in argv:
            argv.append("--json")
        code, out, err = self.cli(*argv, env=env, time=time)
        self.assertEqual(code, 0, f"CLI failed: {args}\nstderr: {err}\nstdout: {out}")
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            self.fail(f"stdout is not JSON: {out!r}\nstderr: {err!r}")

    def fail_cli(
        self,
        *args: Any,
        env: dict[str, str] | None = None,
        contains: str | None = None,
    ) -> tuple[int, str, str]:
        code, out, err = self.cli(*args, env=env)
        self.assertNotEqual(code, 0, f"expected failure: {args}\nstdout: {out}\nstderr: {err}")
        if contains is not None:
            self.assertIn(contains, err)
        return code, out, err

    def data(self, *parts: str) -> Path:
        return self.root / ".sinan-delivery" / Path(*parts)

    def campaign_dir(self, campaign_id: str = "demo") -> Path:
        return self.data("campaigns", campaign_id)

    def write_input(self, relative: str, text: str) -> Path:
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return target

    def new_campaign(
        self,
        campaign_id: str = "demo",
        *,
        title: str = "Demo Campaign",
        description: str = "A small offline demo.",
    ) -> dict[str, Any]:
        return self.json_cli(
            "new", title, "--description", description, "--id", campaign_id
        )

    def draft_input(
        self, campaign_id: str, role: str, text: str
    ) -> dict[str, Any]:
        path = self.write_input(f"inputs/{campaign_id}-{role}.md", text)
        return self.json_cli(
            "draft", campaign_id, role, "--input", str(path)
        )

    def approve(self, campaign_id: str = "demo", by: str = "Alice") -> dict[str, Any]:
        return self.json_cli(
            "approve-plan", campaign_id, "--by", by, "--note", "test approval"
        )

    def make_plan(
        self,
        campaign_id: str = "demo",
        *,
        research: bool = False,
        approve: bool = True,
        handoff: bool = True,
    ) -> str:
        self.new_campaign(campaign_id)
        if research:
            self.draft_input(campaign_id, "research", RESEARCH_MD)
        self.draft_input(campaign_id, "product", PRODUCT_MD)
        self.draft_input(campaign_id, "architecture", ARCH_MD)
        if approve:
            self.approve(campaign_id)
        if handoff:
            self.json_cli("handoff", campaign_id)
        return campaign_id

    def read_state(self, campaign_id: str = "demo") -> dict[str, Any]:
        return json.loads(
            (self.campaign_dir(campaign_id) / "campaign.json").read_text(encoding="utf-8")
        )


class MockSinan:
    """Tiny localhost server that records every request and route response."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], tuple[int, bytes]] = {}
        self.requests: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        mock_server = self

        class Handler(BaseHTTPRequestHandler):
            def _serve(self) -> None:
                parsed = urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or "0")
                body = self.rfile.read(length) if length else b""
                with mock_server.lock:
                    mock_server.requests.append(
                        {
                            "method": self.command,
                            "path": parsed.path,
                            "rawPath": self.path,
                            "headers": {
                                key.lower(): value for key, value in self.headers.items()
                            },
                            "body": body,
                        }
                    )
                    route = mock_server.routes.get((self.command, parsed.path))
                if route is None:
                    status, payload = (
                        (404, b'{"error":"not found"}')
                        if self.command == "GET"
                        else (405, b'{"error":"method not allowed"}')
                    )
                else:
                    status, payload = route
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                try:
                    self.wfile.write(payload)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            do_GET = _serve
            do_POST = _serve
            do_PUT = _serve
            do_PATCH = _serve
            do_DELETE = _serve

            def log_message(self, format: str, *args: Any) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.server.mock = self  # type: ignore[attr-defined]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def set_route(
        self,
        path: str,
        payload: Any = None,
        *,
        status: int = 200,
        raw: bytes | None = None,
    ) -> None:
        if raw is None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        with self.lock:
            self.routes[("GET", path)] = (status, raw)

    def remove_route(self, path: str) -> None:
        with self.lock:
            self.routes.pop(("GET", path), None)

    def reset_requests(self) -> None:
        with self.lock:
            self.requests.clear()

    def methods(self) -> list[str]:
        with self.lock:
            return [request["method"] for request in self.requests]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def __enter__(self) -> "MockSinan":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()


def task_payload(
    *,
    task_id: str = "task-1",
    project_id: str = "P1",
    phase: str = "DONE",
    final_state: str = "DECIDED",
    final_choice: str | None = "ACCEPT",
    with_final: bool = True,
    rev: str = "7",
) -> dict[str, Any]:
    approvals: list[dict[str, Any]] = []
    if with_final:
        approval: dict[str, Any] = {
            "approvalId": "approval-final",
            "taskId": task_id,
            "kind": "FINAL",
            "state": final_state,
            "approvalRev": "2",
            "taskRev": rev,
            "choices": ["ACCEPT", "RETURN"],
            "requiredApprovals": 1,
            "decisionCount": 1 if final_state == "DECIDED" else 0,
            "approvalsRemaining": 0 if final_state == "DECIDED" else 1,
            "actor": "reviewer" if final_state == "DECIDED" else None,
            "decidedBy": "reviewer" if final_state == "DECIDED" else None,
            "choice": final_choice if final_state == "DECIDED" else None,
            "decisionReason": "looks good" if final_state == "DECIDED" else None,
            "decisions": (
                [
                    {
                        "decisionId": "decision-1",
                        "actor": "reviewer",
                        "choice": final_choice,
                        "reason": "looks good",
                        "annotations": [],
                        "decidedAt": "2026-01-02T04:00:00Z",
                    }
                ]
                if final_state == "DECIDED"
                else []
            ),
        }
        approvals.append(approval)
    approvals.append(
        {
            "approvalId": "approval-correction",
            "kind": "CORRECTION",
            "state": "SUPERSEDED",
            "choice": "CORRECT",
            "decidedBy": "reviewer",
            "decisionCount": 1,
            "requiredApprovals": 1,
            "approvalsRemaining": 0,
            "decisions": [],
        }
    )
    return {
        "taskId": task_id,
        "projectId": project_id,
        "phase": phase,
        "rev": rev,
        "goalVersion": "g1",
        "creator": "actor:U7",
        "approvalPolicy": {
            "correction": "required",
            "final": "required",
            "makerChecker": False,
            "requiredApprovals": 1,
        },
        "goal": {"instructionRef": "# Demo goal\n\nDo the thing.\n"},
        "approvals": approvals,
    }


def bundles_payload(
    *,
    task_id: str = "task-1",
    run_id: str = "run-1",
    with_fail: bool = False,
    truncated: bool = False,
    content_truncated: bool = False,
) -> dict[str, Any]:
    return {
        "schemaVersion": "1",
        "taskId": task_id,
        "taskRev": "7",
        "runId": run_id,
        "bundles": [
            {
                "bundleId": "bundle-1",
                "runId": run_id,
                "goalVersion": "g1",
                "planRef": "plan-1",
                "workspaceRev": "ws-1",
                "bundleRef": "bundle/1",
                "artifactRef": "artifact/1",
                "acceptanceEligible": True,
                "digest": "sha256:abc",
                "createdAt": "2026-01-02T04:10:00Z",
                "assertions": [
                    {"assertionId": "a1", "status": "PASS"},
                    {"assertionId": "a2", "status": "FAIL" if with_fail else "PASS"},
                    {"assertionId": "a3", "status": "UNKNOWN"},
                ],
                "unresolvedEffects": [],
                "missingAssertions": [],
                "contentRef": "0" * 64,
                "contentDigest": "sha256:" + "0" * 64,
                "contentSizeBytes": 1,
                "contentKind": "evidence.bundle",
                "contentMediaType": "application/json",
                "projectionTruncated": False,
                "assertionsTruncated": False,
                "unresolvedEffectsTruncated": False,
                "missingAssertionsTruncated": False,
            }
        ],
        "truncated": truncated,
        "contentTruncated": content_truncated,
    }
