#!/usr/bin/env python3
"""Generate real T42 target-side acceptance evidence.

Runs the actual target code in this directory:

* seeds isolated SQLite datastores from the trusted
  ``quality/fixtures/t42/goldens/timeline-f7-f8.json`` fixture (plus a documented
  target-side old-data scenario),
* serves the read-only HTTP API and timeline UI through ``platform_app.py``,
* exercises ordering, filters, call association, fixed-snapshot pagination,
  refresh, old data, access boundary and read-only behaviour over real HTTP,
* runs the target UI in a Node DOM harness against those real endpoints,
* runs the target-side regression suite, and
* writes ``evidence/t42-observation.json`` whose ``/expected`` object is what
  ``quality/fixtures/t42/acceptance/ac01..ac09`` consume.

The observation values are observed from live target behaviour; the golden
fixture's own ``expected`` object is never copied into the evidence (tests
compare target output to the fixture instead).

Usage::

    # from the repository root
    uv run python examples/t42-target/tools/generate_observation.py

Options:
    --fixture PATH   Override the trusted fixture location.
    --output PATH    Observation file (default: <root>/evidence/t42-observation.json).
    --root PATH      Target root (default: directory containing this tools/ dir).
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request

READ_METHODS = frozenset({"GET", "HEAD"})
REQUIRED_EXPECTED_KEYS = (
    "executionOrder",
    "auditOrder",
    "failed",
    "approvalAuditOrder",
    "noApprovalTasks",
    "authorizedTaskIds",
    "unauthorizedTaskIds",
    "crossTaskCursorRejected",
    "crossTaskLeak",
    "callAssociations",
    "orphanResultCount",
    "pendingCallCount",
    "page1",
    "page2",
    "page3",
    "page4",
    "snapshotWithoutNewEvent",
    "refreshedIncludesNewEvent",
    "emptyTaskState",
    "unknownTimeLabel",
    "unknownToolLabel",
    "preservesRelativeNumbers",
    "readOnlyUnchanged",
    "writeRequestCount",
    "tableSchemaUnchanged",
    "regressionFailures",
    "narrowScreenUsable",
    "detailNavigationUsable",
    "filterAndEmptyStateUsable",
)


def _utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------


class HttpResult:
    def __init__(
        self,
        *,
        status: int,
        raw: bytes,
        payload: Any,
        headers: dict[str, str],
        url: str,
    ) -> None:
        self.status = status
        self.raw = raw
        self.payload = payload
        self.headers = headers
        self.url = url

    @property
    def code(self) -> str | None:
        if isinstance(self.payload, dict):
            error = self.payload.get("error")
            if isinstance(error, dict):
                value = error.get("code")
                return str(value) if value is not None else None
        return None

    @property
    def raw_text(self) -> str:
        return self.raw.decode("utf-8", errors="replace")


class ProbeRecorder:
    """Records every golden-scenario API probe for access/leak analysis."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url
        self.records: list[dict[str, Any]] = []

    def get(
        self,
        path: str,
        *,
        label: str,
        actor: str | None = None,
        task_id: str | None = None,
        method: str = "GET",
    ) -> HttpResult:
        result = http_json(self.base_url, path, method=method, actor=actor)
        self.records.append(
            {
                "label": label,
                "actor": actor,
                "taskId": task_id,
                "path": path,
                "status": result.status,
                "code": result.code,
                "payload": result.payload,
                "raw": result.raw_text,
            }
        )
        return result


def http_json(
    base_url: str,
    path: str,
    *,
    method: str = "GET",
    actor: str | None = None,
    timeout: float = 10.0,
) -> HttpResult:
    url = base_url.rstrip("/") + path
    headers: dict[str, str] = {"Accept": "application/json"}
    if actor is not None:
        headers["X-Actor"] = actor
    request = Request(url, method=method, headers=headers)
    # Loopback target requests must bypass ambient HTTP proxies (macOS system
    # proxy / HTTP_PROXY); external URLs keep the default proxy-aware opener.
    from tools.loopback import open_url

    try:
        with open_url(request, timeout=timeout) as response:
            raw = response.read()
            status = int(response.status)
            response_headers = dict(response.headers.items())
    except HTTPError as error:
        try:
            raw = error.read()
            status = int(error.code)
            response_headers = dict(error.headers.items())
        finally:
            error.close()
    except URLError as error:
        raise RuntimeError(f"HTTP request failed for {url}: {error}") from error
    payload: Any = None
    if raw:
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = None
    return HttpResult(
        status=status,
        raw=raw,
        payload=payload,
        headers=response_headers,
        url=url,
    )


def timeline_path(
    task_id: str,
    *,
    track: str = "execution",
    filter_name: str = "all",
    limit: int | None = None,
    cursor: str | None = None,
) -> str:
    parameters: dict[str, str] = {"track": track, "filter": filter_name}
    if limit is not None:
        parameters["limit"] = str(limit)
    if cursor:
        parameters["cursor"] = cursor
    return (
        f"/api/task/{quote(task_id, safe='')}/timeline?"
        + urlencode(parameters)
    )


def walk_pages(
    base_url: str,
    task_id: str,
    *,
    actor: str,
    track: str,
    filter_name: str,
    limit: int,
    max_pages: int = 100,
) -> list[dict[str, Any]]:
    pages: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(max_pages):
        result = http_json(
            base_url,
            timeline_path(
                task_id,
                track=track,
                filter_name=filter_name,
                limit=limit,
                cursor=cursor,
            ),
            actor=actor,
        )
        if result.status != 200:
            raise RuntimeError(
                f"timeline walk failed: {task_id} {track}/{filter_name} "
                f"status={result.status} body={result.raw_text}"
            )
        pages.append(result.payload)
        cursor = result.payload["page"]["nextCursor"]
        if not cursor:
            return pages
    raise RuntimeError("timeline pagination did not terminate")


def page_ordinals(page: dict[str, Any]) -> list[int]:
    return [int(item["ordinal"]) for item in page["items"]]


# ---------------------------------------------------------------------------
# Server lifecycle
# ---------------------------------------------------------------------------


class RunningServer:
    def __init__(self, server: Any, name: str) -> None:
        self.server = server
        self.name = name
        self.thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )

    @property
    def base_url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> "RunningServer":
        self.thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()


# ---------------------------------------------------------------------------
# Analysis helpers
# ---------------------------------------------------------------------------


def read_only_write_probe(db_path: Path) -> dict[str, Any]:
    """Prove the read-only port rejects a write attempt."""

    connection = None
    try:
        from ac import store  # local import: root is on sys.path in main()

        connection = store.connect_ro(db_path)
        try:
            connection.execute(
                "INSERT INTO tasks (task_id, project_id, owner, title) "
                "VALUES ('T42-PROBE', 'P9', 'actor:U7', 'probe')"
            )
            connection.commit()
            return {"rejected": False, "error": None}
        except sqlite3.OperationalError as error:
            connection.rollback()
            return {"rejected": True, "error": str(error)}
    finally:
        if connection is not None:
            connection.close()


def imported_module_names(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                module = "." * node.level + module
            if module:
                names.append(module)
            names.extend(
                f"{module}.{alias.name}" if module else alias.name
                for alias in node.names
            )
    return names


def product_code_read_only_check(root: Path) -> dict[str, Any]:
    """Static check: read-only product modules never import the writer."""

    findings = []
    for relative in ("ac/timeline_query.py", "platform_app.py"):
        path = root / relative
        names = imported_module_names(path)
        evil = [
            name
            for name in names
            if name in {"ac.engine", "engine"}
            or name.startswith("ac.engine.")
        ]
        findings.append(
            {
                "module": relative,
                "importsEngine": bool(evil),
                "importedModules": sorted(set(names)),
            }
        )
    return {
        "modules": findings,
        "allReadOnlyModulesAvoidEngine": not any(
            entry["importsEngine"] for entry in findings
        ),
    }


def scan_access_leaks(
    records: list[dict[str, Any]],
    *,
    fixture: dict[str, Any],
) -> dict[str, Any]:
    f7_only_markers = ("目标", "返回", "测试", "失败", "结束")
    f8_markers = ("另一任务的读取",)
    findings: list[dict[str, Any]] = []

    for record in records:
        payload = record["payload"]
        raw = record["raw"]
        task_id = record["taskId"]
        status = record["status"]
        label = record["label"]
        if task_id == "F7" and status == 200:
            if not isinstance(payload, dict) or payload.get("taskId") != "F7":
                findings.append({"label": label, "reason": "F7 response taskId mismatch"})
                continue
            for item in payload.get("items", []):
                if not str(item.get("eventKey", "")).startswith("F7:"):
                    findings.append(
                        {
                            "label": label,
                            "reason": f"F7 response contains foreign eventKey {item.get('eventKey')!r}",
                        }
                    )
            for marker in f8_markers:
                if marker in raw:
                    findings.append(
                        {"label": label, "reason": f"F7 response contains F8 marker {marker!r}"}
                    )
            if '"F8"' in raw or "F8:" in raw:
                findings.append(
                    {"label": label, "reason": "F7 response mentions F8"}
                )
        elif task_id == "F8" and status == 200:
            if not isinstance(payload, dict) or payload.get("taskId") != "F8":
                findings.append({"label": label, "reason": "F8 response taskId mismatch"})
                continue
            for item in payload.get("items", []):
                if not str(item.get("eventKey", "")).startswith("F8:"):
                    findings.append(
                        {
                            "label": label,
                            "reason": f"F8 response contains foreign eventKey {item.get('eventKey')!r}",
                        }
                    )
            if '"F7"' in raw or "F7:" in raw:
                findings.append(
                    {"label": label, "reason": "F8 response mentions F7"}
                )
            for marker in f7_only_markers:
                if marker in raw:
                    findings.append(
                        {"label": label, "reason": f"F8 response contains F7 marker {marker!r}"}
                    )
        elif status >= 400:
            for marker in ("F7", "F8", "另一任务", *f7_only_markers):
                if marker in raw:
                    findings.append(
                        {
                            "label": label,
                            "reason": f"error response leaks marker {marker!r}",
                        }
                    )
    return {"leaks": findings, "leakDetected": bool(findings)}


def scan_cursor_rejections(
    records: list[dict[str, Any]],
) -> dict[str, Any]:
    """Check that every cross-task/cross-condition cursor probe was rejected."""

    cases: list[dict[str, Any]] = []
    for record in records:
        if record["label"].startswith("cursor:"):
            accepted = record["status"] == 200
            cases.append(
                {
                    "label": record["label"],
                    "status": record["status"],
                    "code": record["code"],
                    "rejected": not accepted,
                }
            )
    return {
        "cases": cases,
        "allRejected": bool(cases) and all(case["rejected"] for case in cases),
    }


def parse_unittest_output(stdout: str, stderr: str, returncode: int) -> dict[str, Any]:
    combined = (stdout or "") + "\n" + (stderr or "")
    ran_match = re.search(r"Ran (\d+) tests?", combined)
    ran = int(ran_match.group(1)) if ran_match else None
    failures = 0
    errors = 0
    skipped = 0
    summary_match = re.search(r"FAILED \(([^)]*)\)", combined)
    if summary_match:
        details = summary_match.group(1)
        for key, target in (("failures", "failures"), ("errors", "errors"), ("skipped", "skipped")):
            match = re.search(rf"{key}=(\d+)", details)
            if match:
                if target == "failures":
                    failures = int(match.group(1))
                elif target == "errors":
                    errors = int(match.group(1))
                else:
                    skipped = int(match.group(1))
    ok_match = re.search(r"^OK(?:\s*\((.*)\))?$", combined, flags=re.MULTILINE)
    if ok_match and returncode == 0:
        failures = 0
        errors = 0
        skipped_match = re.search(r"skipped=(\d+)", ok_match.group(1) or "")
        if skipped_match:
            skipped = int(skipped_match.group(1))
    if returncode != 0 and failures == 0 and errors == 0:
        failures = 1
    return {
        "ran": ran,
        "failures": failures,
        "errors": errors,
        "skipped": skipped,
        "regressionFailures": failures + errors,
    }


def run_regression_suite(
    root: Path,
    fixture_path: Path,
) -> dict[str, Any]:
    environment = dict(os.environ)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["PYTHONUNBUFFERED"] = "1"
    environment["T42_FIXTURE"] = str(fixture_path)
    environment["PYTHONPATH"] = str(root)
    command = [
        sys.executable,
        "-m",
        "unittest",
        "discover",
        "-s",
        "tests",
        "-t",
        ".",
        "-v",
    ]
    started = time.monotonic()
    completed = subprocess.run(
        command,
        cwd=str(root),
        env=environment,
        capture_output=True,
        text=True,
        timeout=300,
    )
    duration = round(time.monotonic() - started, 3)
    parsed = parse_unittest_output(
        completed.stdout,
        completed.stderr,
        completed.returncode,
    )
    # Keep execution metadata portable. The interpreter, working directory
    # and raw test output can contain the operator's home directory.
    return {
        "command": ["python", *command[1:]],
        "cwd": ".",
        "returncode": completed.returncode,
        "durationSeconds": duration,
        **parsed,
    }


def run_ui_harness(
    root: Path,
    *,
    golden_url: str,
    pagination_url: str,
    old_url: str,
) -> dict[str, Any]:
    harness = root / "tests" / "ui_behavior.cjs"
    if not harness.is_file():
        raise RuntimeError(f"UI harness is missing: {harness}")
    command = [
        "node",
        str(harness),
        "--root",
        str(root),
        "--golden",
        golden_url,
        "--pagination",
        pagination_url,
        "--old",
        old_url,
    ]
    started = time.monotonic()
    try:
        completed = subprocess.run(
            command,
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=240,
        )
    except FileNotFoundError as error:
        raise RuntimeError(
            "Node.js is required to run the T42 timeline UI harness"
        ) from error
    duration = round(time.monotonic() - started, 3)
    parsed: dict[str, Any] | None = None
    if completed.stdout.strip():
        try:
            parsed = json.loads(completed.stdout)
        except json.JSONDecodeError:
            parsed = None
    if completed.returncode != 0 or not parsed or not parsed.get("ok"):
        detail = parsed or completed.stdout[-4000:] or completed.stderr[-4000:]
        raise RuntimeError(
            f"UI behaviour harness failed (exit {completed.returncode}): "
            f"{json.dumps(detail, ensure_ascii=False)[:4000]}"
        )
    parsed["command"] = ["node", harness.relative_to(root).as_posix(), "--root", ".", *command[4:]]
    parsed["durationSeconds"] = duration
    parsed["returncode"] = completed.returncode
    return parsed


# ---------------------------------------------------------------------------
# Observation generation
# ---------------------------------------------------------------------------


def build_observation(
    root: Path,
    fixture_path: Path,
    *,
    run_regression: bool = True,
) -> dict[str, Any]:
    # Import target modules from the requested root only after it is on sys.path.
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from ac import engine, store  # noqa: PLC0415

    import platform_app  # noqa: PLC0415
    from tools import scenario  # noqa: PLC0415

    fixture = scenario.load_trusted_fixture(fixture_path)
    fixture_digest = scenario.fixture_sha256(fixture_path)
    fixture_task_ids = list(fixture["tasks"].keys())

    with tempfile.TemporaryDirectory(prefix="t42-observation-") as temporary:
        work = Path(temporary)
        golden_db = work / "golden.sqlite3"
        pagination_db = work / "pagination.sqlite3"
        old_db = work / "old-data.sqlite3"

        golden_seed = scenario.seed_golden_fixture(golden_db, fixture)
        pagination_seed = scenario.seed_pagination_fixture(pagination_db, fixture)
        old_seed = scenario.seed_old_data_fixture(old_db)
        owners = golden_seed["owners"]

        read_only_before = {
            "golden": store.read_fingerprints(golden_db),
            "oldData": store.read_fingerprints(old_db),
        }
        write_probe = read_only_write_probe(golden_db)

        servers: dict[str, RunningServer] = {}
        with ExitStack() as stack:
            for name, db_path in (
                ("golden", golden_db),
                ("pagination", pagination_db),
                ("oldData", old_db),
            ):
                running = stack.enter_context(
                    _managed(
                        RunningServer(
                            platform_app.create_server(db_path, port=0),
                            name,
                        )
                    )
                )
                servers[name] = running

            golden_url = servers["golden"].base_url
            pagination_url = servers["pagination"].base_url
            old_url = servers["oldData"].base_url

            golden_probes = ProbeRecorder(golden_url)
            actor_u7 = scenario.T42_VIEWER
            actor_u8 = scenario.OTHER_VIEWER
            actor_u9 = scenario.UNAUTHORIZED_VIEWER

            # ----------------------------------------------------------
            # 1. Access boundary probes
            # ----------------------------------------------------------
            access_records: list[dict[str, Any]] = []
            for task_id in fixture_task_ids:
                for actor, label in (
                    (actor_u7, "access:u7"),
                    (actor_u9, "access:u9"),
                ):
                    path = timeline_path(task_id, track="execution", filter_name="all", limit=50)
                    result = golden_probes.get(
                        path,
                        label=f"{label}:{task_id}",
                        actor=actor,
                        task_id=task_id,
                    )
                    access_records.append(
                        {
                            "label": f"{label}:{task_id}",
                            "actor": actor,
                            "taskId": task_id,
                            "status": result.status,
                            "code": result.code,
                        }
                    )
            # Cross-user probes: F7 with U8, F8 with U8.
            for task_id, actor in (("F7", actor_u8), ("F8", actor_u8)):
                golden_probes.get(
                    timeline_path(task_id, track="execution", filter_name="all", limit=50),
                    label=f"access:u8:{task_id}",
                    actor=actor,
                    task_id=task_id,
                )
            # Unknown task must be indistinguishable from an unauthorized task.
            unknown_result = golden_probes.get(
                timeline_path("F404", track="execution", filter_name="all", limit=50),
                label="access:unknown:F404",
                actor=actor_u7,
                task_id="F404",
            )
            unauthorized_result = golden_probes.get(
                timeline_path("F8", track="execution", filter_name="all", limit=50),
                label="access:unauthorized:F8",
                actor=actor_u7,
                task_id="F8",
            )
            uniform_invisible = (
                unknown_result.status == unauthorized_result.status == 404
                and unknown_result.raw == unauthorized_result.raw
            )

            authorized_task_ids = sorted(
                record["taskId"]
                for record in access_records
                if record["label"].startswith("access:u7:")
                and record["taskId"] in fixture_task_ids
                and record["status"] == 200
            )
            unauthorized_task_ids = sorted(
                record["taskId"]
                for record in access_records
                if record["label"].startswith("access:u9:")
                and record["taskId"] in fixture_task_ids
                and record["status"] == 200
            )

            # ----------------------------------------------------------
            # 2. Cross-task cursor probes
            # ----------------------------------------------------------
            f7_first = golden_probes.get(
                timeline_path("F7", track="execution", filter_name="all", limit=2),
                label="baseline:u7:F7",
                actor=actor_u7,
                task_id="F7",
            )
            f7_cursor = (f7_first.payload or {}).get("page", {}).get("nextCursor")
            if not f7_cursor:
                raise RuntimeError("F7 first page did not return a cursor")
            golden_probes.get(
                timeline_path("F8", track="execution", filter_name="all", limit=2, cursor=f7_cursor),
                label="cursor:cross-task:u7:F8",
                actor=actor_u7,
                task_id="F8",
            )
            golden_probes.get(
                timeline_path("F8", track="execution", filter_name="all", limit=2, cursor=f7_cursor),
                label="cursor:cross-task:u8:F8",
                actor=actor_u8,
                task_id="F8",
            )
            golden_probes.get(
                timeline_path("F7", track="execution", filter_name="all", limit=2, cursor=f7_cursor),
                label="cursor:cross-user:u8:F7",
                actor=actor_u8,
                task_id="F7",
            )
            cursor_rejections = scan_cursor_rejections(golden_probes.records)
            cursor_guard_records: list[dict[str, Any]] = []
            for label, path in (
                (
                    "cursor:guard:filter-change",
                    timeline_path(
                        "F7", track="execution", filter_name="failed", limit=2, cursor=f7_cursor
                    ),
                ),
                (
                    "cursor:guard:track-change",
                    timeline_path(
                        "F7", track="audit", filter_name="all", limit=2, cursor=f7_cursor
                    ),
                ),
                (
                    "cursor:guard:limit-change",
                    timeline_path(
                        "F7", track="execution", filter_name="all", limit=3, cursor=f7_cursor
                    ),
                ),
                (
                    "cursor:guard:tampered",
                    timeline_path(
                        "F7", track="execution", filter_name="all", limit=2, cursor=f7_cursor + "x"
                    ),
                ),
            ):
                result = http_json(golden_url, path, actor=actor_u7)
                cursor_guard_records.append(
                    {
                        "label": label,
                        "status": result.status,
                        "code": result.code,
                        "rejected": result.status != 200,
                    }
                )

            access_leaks = scan_access_leaks(
                golden_probes.records,
                fixture=fixture,
            )

            # ----------------------------------------------------------
            # 3. Ordering, filters, call association (golden F7)
            # ----------------------------------------------------------
            f7_exec_pages = walk_pages(
                golden_url,
                "F7",
                actor=actor_u7,
                track="execution",
                filter_name="all",
                limit=50,
            )
            f7_exec_items = [
                item for page in f7_exec_pages for item in page["items"]
            ]
            execution_order = [int(item["ordinal"]) for item in f7_exec_items]
            f7_exec_first = f7_exec_pages[0]
            call_associations = f7_exec_first.get("callAssociations", [])
            orphan_result_count = f7_exec_first.get("orphanResultCount")
            pending_call_count = f7_exec_first.get("pendingCallCount")

            failed_result = golden_probes.get(
                timeline_path("F7", track="execution", filter_name="failed", limit=50),
                label="filter:failed:u7:F7",
                actor=actor_u7,
                task_id="F7",
            )
            failed_order = page_ordinals(failed_result.payload or {})

            f7_audit_pages = walk_pages(
                golden_url,
                "F7",
                actor=actor_u7,
                track="audit",
                filter_name="all",
                limit=50,
            )
            f7_audit_items = [
                item for page in f7_audit_pages for item in page["items"]
            ]
            audit_order = [int(item["ordinal"]) for item in f7_audit_items]

            approval_result = golden_probes.get(
                timeline_path("F7", track="audit", filter_name="approval", limit=50),
                label="filter:approval:u7:F7",
                actor=actor_u7,
                task_id="F7",
            )
            approval_order = page_ordinals(approval_result.payload or {})

            # Tasks without approval metadata: probe with each task's owner.
            no_approval_tasks: list[str] = []
            approval_by_task: dict[str, Any] = {}
            for task_id in fixture_task_ids:
                owner = owners[task_id]
                result = golden_probes.get(
                    timeline_path(task_id, track="audit", filter_name="approval", limit=50),
                    label=f"approval-metadata:{task_id}",
                    actor=owner,
                    task_id=task_id,
                )
                payload = result.payload or {}
                items = payload.get("items", []) if isinstance(payload, dict) else []
                state = payload.get("state") if isinstance(payload, dict) else None
                approval_by_task[task_id] = {
                    "state": state,
                    "ordinals": [int(item["ordinal"]) for item in items],
                    "notice": payload.get("notice") if isinstance(payload, dict) else None,
                    "filterAvailable": payload.get("filterAvailable") if isinstance(payload, dict) else None,
                }
                if state == "FILTER_UNAVAILABLE" or not items:
                    no_approval_tasks.append(task_id)

            # ----------------------------------------------------------
            # 4. Fixed-snapshot pagination versus refresh
            # ----------------------------------------------------------
            initial_page1 = http_json(
                pagination_url,
                timeline_path("F7", track="execution", filter_name="all", limit=2),
                actor=actor_u7,
            )
            if initial_page1.status != 200:
                raise RuntimeError("pagination page 1 failed")
            initial_page1_payload = initial_page1.payload
            initial_cursor = initial_page1_payload["page"]["nextCursor"]
            if not initial_cursor:
                raise RuntimeError("pagination page 1 has no next cursor")
            initial_snapshot = dict(initial_page1_payload["snapshot"])

            # Target-side scenario write: a new event arrives after page 1 was
            # read. It is appended through the protected 0.9 writer, exactly
            # like a new scheduler fact; the query stays read-only.
            engine.append_event(
                pagination_db,
                "F7",
                15,
                "assistant",
                "后续补充事件",
                stream_id=scenario.DEFAULT_STREAM_ID,
            )

            initial_pages: list[list[int]] = [page_ordinals(initial_page1_payload)]
            initial_page_snapshots: list[str] = [initial_snapshot["id"]]
            initial_has_newer: list[bool] = [bool(initial_page1_payload["hasNewerData"])]
            cursor = initial_cursor
            guard = 0
            while cursor and guard < 20:
                result = http_json(
                    pagination_url,
                    timeline_path(
                        "F7", track="execution", filter_name="all", limit=2, cursor=cursor
                    ),
                    actor=actor_u7,
                )
                if result.status != 200:
                    raise RuntimeError(
                        f"old-snapshot page failed: {result.status} {result.raw_text}"
                    )
                payload = result.payload
                initial_pages.append(page_ordinals(payload))
                initial_page_snapshots.append(payload["snapshot"]["id"])
                initial_has_newer.append(bool(payload["hasNewerData"]))
                cursor = payload["page"]["nextCursor"]
                guard += 1
            initial_union = [ordinal for page in initial_pages for ordinal in page]

            refreshed_pages_payloads = walk_pages(
                pagination_url,
                "F7",
                actor=actor_u7,
                track="execution",
                filter_name="all",
                limit=2,
            )
            refreshed_pages = [page_ordinals(page) for page in refreshed_pages_payloads]
            refreshed_union = [
                ordinal for page in refreshed_pages for ordinal in page
            ]
            refreshed_snapshot = dict(refreshed_pages_payloads[0]["snapshot"])
            refreshed_includes_new_event = 15 in refreshed_union

            def page_value(index: int) -> list[int]:
                return refreshed_pages[index] if index < len(refreshed_pages) else []

            pagination_details = {
                "pageSize": 2,
                "newEvent": {
                    "taskId": "F7",
                    "n": 15,
                    "kind": "assistant",
                    "summary": "后续补充事件",
                    "appendedAfterPage": 1,
                },
                "initialSnapshot": {
                    "id": initial_snapshot["id"],
                    "upperBound": initial_snapshot["upperBound"],
                    "ordinalUpperBound": initial_snapshot["ordinalUpperBound"],
                    "pages": initial_pages,
                    "pageSnapshots": initial_page_snapshots,
                    "hasNewerDataByPage": initial_has_newer,
                    "union": initial_union,
                    "containsNewEvent": 15 in initial_union,
                },
                "refreshedSnapshot": {
                    "id": refreshed_snapshot["id"],
                    "upperBound": refreshed_snapshot["upperBound"],
                    "ordinalUpperBound": refreshed_snapshot["ordinalUpperBound"],
                    "pages": refreshed_pages,
                    "union": refreshed_union,
                    "containsNewEvent": refreshed_includes_new_event,
                },
                "page1": page_value(0),
                "page2": page_value(1),
                "page3": page_value(2),
                "page4": page_value(3),
            }

            # ----------------------------------------------------------
            # 5. Old data, empty task, unknown labels (target-side scenario)
            # ----------------------------------------------------------
            empty_result = http_json(
                old_url,
                timeline_path("F9", track="execution", filter_name="all", limit=50),
                actor=actor_u7,
            )
            empty_payload = empty_result.payload or {}
            empty_state = empty_payload.get("state")

            old_exec_pages = walk_pages(
                old_url,
                "F10",
                actor=actor_u7,
                track="execution",
                filter_name="all",
                limit=50,
            )
            old_exec_items = [item for page in old_exec_pages for item in page["items"]]
            old_audit_pages = walk_pages(
                old_url,
                "F10",
                actor=actor_u7,
                track="audit",
                filter_name="all",
                limit=50,
            )
            old_audit_items = [item for page in old_audit_pages for item in page["items"]]
            old_approval = http_json(
                old_url,
                timeline_path("F10", track="audit", filter_name="approval", limit=50),
                actor=actor_u7,
            )
            old_failed = http_json(
                old_url,
                timeline_path("F10", track="execution", filter_name="failed", limit=50),
                actor=actor_u7,
            )

            old_by_ordinal = {int(item["ordinal"]): item for item in old_exec_items}
            f7_expected_n = [int(event["n"]) for event in fixture["tasks"]["F7"]["events"]]
            f7_expected_rev = [int(row["rev"]) for row in fixture["tasks"]["F7"]["audit"]]
            relative_number_checks = {
                "f7EventOrdinalsMatchSource": execution_order == f7_expected_n,
                "f7AuditOrdinalsMatchSource": audit_order == f7_expected_rev,
                "f7EventTimesStayUnknown": all(
                    item["timeBasis"] == "unknown" and item["displayTime"] is None
                    for item in f7_exec_items
                ),
                "f7AuditTimesStayUnknown": all(
                    item["timeBasis"] == "unknown" and item["displayTime"] is None
                    for item in f7_audit_items
                ),
                "oldOrdinalsKeepGaps": [int(item["ordinal"]) for item in old_exec_items]
                == [1, 5, 7, 9],
                "oldRelativeTimesPreserved": (
                    old_by_ordinal.get(5, {}).get("displayTime") == "+0ms"
                    and old_by_ordinal.get(5, {}).get("timeBasis") == "relative"
                    and old_by_ordinal.get(7, {}).get("displayTime") == "+1500ms"
                    and old_by_ordinal.get(7, {}).get("timeBasis") == "relative"
                ),
                "oldMissingTimesStayUnknown": (
                    old_by_ordinal.get(1, {}).get("displayTime") is None
                    and old_by_ordinal.get(1, {}).get("timeBasis") == "unknown"
                    and old_by_ordinal.get(9, {}).get("displayTime") is None
                    and old_by_ordinal.get(9, {}).get("timeBasis") == "unknown"
                ),
                "noFabricatedAbsoluteTimes": not any(
                    item["timeBasis"] == "absolute"
                    for item in [*f7_exec_items, *f7_audit_items, *old_exec_items, *old_audit_items]
                ),
            }
            preserves_relative_numbers = all(relative_number_checks.values())

            old_details = {
                "emptyTask": {
                    "taskId": "F9",
                    "state": empty_state,
                    "itemCount": len(empty_payload.get("items", [])),
                    "filterAvailable": empty_payload.get("filterAvailable"),
                },
                "oldTask": {
                    "taskId": "F10",
                    "eventOrdinals": [int(item["ordinal"]) for item in old_exec_items],
                    "auditOrdinals": [int(item["ordinal"]) for item in old_audit_items],
                    "times": {
                        str(item["ordinal"]): {
                            "displayTime": item["displayTime"],
                            "timeBasis": item["timeBasis"],
                            "tool": item.get("tool"),
                        }
                        for item in old_exec_items
                    },
                    "callAssociations": old_exec_pages[0].get("callAssociations", []),
                    "approvalFilter": {
                        "state": (old_approval.payload or {}).get("state"),
                        "notice": (old_approval.payload or {}).get("notice"),
                        "items": page_ordinals(old_approval.payload or {}),
                    },
                    "failedFilter": {
                        "state": (old_failed.payload or {}).get("state"),
                        "notice": (old_failed.payload or {}).get("notice"),
                        "items": page_ordinals(old_failed.payload or {}),
                    },
                },
                "relativeNumberChecks": relative_number_checks,
            }

            # ----------------------------------------------------------
            # 6. UI behaviour harness against the real servers
            # ----------------------------------------------------------
            ui_report = run_ui_harness(
                root,
                golden_url=golden_url,
                pagination_url=pagination_url,
                old_url=old_url,
            )
            ui_labels = ui_report.get("labels", {})
            ui_booleans = ui_report.get("ui", {})
            unknown_time_label = ui_labels.get("unknownTime")
            unknown_tool_label = ui_labels.get("unknownTool")
            empty_ui_state = ui_labels.get("emptyTaskState")
            if empty_ui_state != empty_state:
                raise RuntimeError(
                    f"empty-task state mismatch: API={empty_state!r} UI={empty_ui_state!r}"
                )
            if ui_labels.get("relativeTimes") != ["+0ms", "+1500ms"]:
                raise RuntimeError(
                    f"UI relative time labels unexpected: {ui_labels.get('relativeTimes')!r}"
                )

            # ----------------------------------------------------------
            # 7. Read-only accounting across all observation HTTP calls
            # ----------------------------------------------------------
            request_log: list[dict[str, Any]] = []
            for name in ("golden", "pagination", "oldData"):
                for entry in servers[name].server.requests_snapshot():
                    request_log.append({"server": name, **entry})
            write_requests = [
                entry
                for entry in request_log
                if entry["method"] not in READ_METHODS
            ]
            write_request_count = len(write_requests)

            read_only_after = {
                "golden": store.read_fingerprints(golden_db),
                "oldData": store.read_fingerprints(old_db),
            }
            schema_unchanged = (
                read_only_before["golden"]["schemaDigest"]
                == read_only_after["golden"]["schemaDigest"]
                and read_only_before["oldData"]["schemaDigest"]
                == read_only_after["oldData"]["schemaDigest"]
                and read_only_before["golden"]["schema"]
                == read_only_after["golden"]["schema"]
            )
            business_unchanged = (
                read_only_before["golden"]["businessDigest"]
                == read_only_after["golden"]["businessDigest"]
                and read_only_before["oldData"]["businessDigest"]
                == read_only_after["oldData"]["businessDigest"]
            )
            file_unchanged = (
                read_only_before["golden"]["fileSha256"]
                == read_only_after["golden"]["fileSha256"]
                and read_only_before["oldData"]["fileSha256"]
                == read_only_after["oldData"]["fileSha256"]
            )
            product_read_only = product_code_read_only_check(root)
            read_only_unchanged = bool(
                schema_unchanged
                and business_unchanged
                and file_unchanged
                and write_request_count == 0
                and write_probe["rejected"]
                and product_read_only["allReadOnlyModulesAvoidEngine"]
            )

            read_only_details = {
                "fingerprintsBefore": {
                    name: {
                        "schemaDigest": data["schemaDigest"],
                        "businessDigest": data["businessDigest"],
                        "fileSha256": data["fileSha256"],
                    }
                    for name, data in read_only_before.items()
                },
                "fingerprintsAfter": {
                    name: {
                        "schemaDigest": data["schemaDigest"],
                        "businessDigest": data["businessDigest"],
                        "fileSha256": data["fileSha256"],
                    }
                    for name, data in read_only_after.items()
                },
                "schemaUnchanged": schema_unchanged,
                "businessUnchanged": business_unchanged,
                "fileUnchanged": file_unchanged,
                "writeRequests": write_requests,
                "requestCount": len(request_log),
                "requestsByMethod": _count_by(request_log, "method"),
                "requestsByServer": _count_by(request_log, "server"),
                "readOnlyConnectionWriteProbe": write_probe,
                "productCodeImportCheck": product_read_only,
                "paginationScenarioNote": (
                    "pagination scenario appends F7 n=15 through the protected "
                    "engine writer after page 1; it is intentionally excluded "
                    "from the read-only before/after comparison"
                ),
            }

        # Servers are stopped here.
        # --------------------------------------------------------------
        # 8. Regression suite (target-side tests, real subprocess)
        # --------------------------------------------------------------
        if run_regression:
            regression = run_regression_suite(root, fixture_path)
        else:  # pragma: no cover - debugging only
            regression = {
                "command": [],
                "returncode": None,
                "ran": None,
                "failures": 0,
                "errors": 0,
                "skipped": 0,
                "regressionFailures": 0,
                "outputTail": ["regression suite skipped by caller"],
            }
        regression_failures = int(regression["regressionFailures"])

    expected = {
        "executionOrder": execution_order,
        "auditOrder": audit_order,
        "failed": failed_order,
        "approvalAuditOrder": approval_order,
        "noApprovalTasks": no_approval_tasks,
        "authorizedTaskIds": authorized_task_ids,
        "unauthorizedTaskIds": unauthorized_task_ids,
        "crossTaskCursorRejected": bool(cursor_rejections["allRejected"]),
        "crossTaskLeak": bool(access_leaks["leakDetected"]),
        "callAssociations": call_associations,
        "orphanResultCount": orphan_result_count,
        "pendingCallCount": pending_call_count,
        "page1": pagination_details["page1"],
        "page2": pagination_details["page2"],
        "page3": pagination_details["page3"],
        "page4": pagination_details["page4"],
        "snapshotWithoutNewEvent": initial_union,
        "refreshedIncludesNewEvent": refreshed_includes_new_event,
        "emptyTaskState": empty_state,
        "unknownTimeLabel": unknown_time_label,
        "unknownToolLabel": unknown_tool_label,
        "preservesRelativeNumbers": preserves_relative_numbers,
        "readOnlyUnchanged": read_only_unchanged,
        "writeRequestCount": write_request_count,
        "tableSchemaUnchanged": schema_unchanged,
        "regressionFailures": regression_failures,
        "narrowScreenUsable": bool(ui_booleans.get("narrowScreenUsable")),
        "detailNavigationUsable": bool(ui_booleans.get("detailNavigationUsable")),
        "filterAndEmptyStateUsable": bool(ui_booleans.get("filterAndEmptyStateUsable")),
    }
    missing_keys = [key for key in REQUIRED_EXPECTED_KEYS if key not in expected]
    if missing_keys:
        raise RuntimeError(f"observation is missing expected keys: {missing_keys}")

    try:
        root_relative_fixture = fixture_path.resolve().relative_to(root.resolve())
    except ValueError:
        root_relative_fixture = (
            scenario.FIXTURE_RELATIVE
            if fixture_path.resolve().match(scenario.FIXTURE_RELATIVE)
            else Path("<external-fixture>")
        )

    return {
        "schema": "t42-target-observation/v1",
        "target": "examples/t42-target",
        "generatedAt": _utc_now(),
        "fixture": {
            "path": str(root_relative_fixture),
            "sha256": fixture_digest,
            "source": fixture.get("source"),
            "note": fixture.get("note"),
        },
        "expectedDigest": store.digest(expected),
        "expected": expected,
        "details": {
            "scenarios": {
                "golden": golden_seed,
                "pagination": pagination_seed,
                "oldData": old_seed,
            },
            "access": {
                "uniformInvisible404": uniform_invisible,
                "authorizedTaskIds": authorized_task_ids,
                "unauthorizedTaskIds": unauthorized_task_ids,
                "cases": [
                    {
                        "label": record["label"],
                        "actor": record["actor"],
                        "taskId": record["taskId"],
                        "status": record["status"],
                        "code": record["code"],
                    }
                    for record in access_records
                ],
                "unknownTaskProbe": {
                    "status": unknown_result.status,
                    "body": unknown_result.raw_text,
                },
                "unauthorizedTaskProbe": {
                    "status": unauthorized_result.status,
                    "body": unauthorized_result.raw_text,
                },
                "cursorRejections": cursor_rejections,
                "cursorGuards": cursor_guard_records,
                "leakScan": access_leaks,
            },
            "orders": {
                "executionOrder": execution_order,
                "auditOrder": audit_order,
                "failed": failed_order,
                "approvalAuditOrder": approval_order,
                "approvalAuditActions": [
                    {"ordinal": item["ordinal"], "action": item.get("action"), "isApproval": item.get("isApproval")}
                    for item in (approval_result.payload or {}).get("items", [])
                ],
                "auditItems": [
                    {"ordinal": item["ordinal"], "action": item.get("action"), "isApproval": item.get("isApproval")}
                    for item in f7_audit_items
                ],
                "approvalByTask": approval_by_task,
            },
            "calls": {
                "callAssociations": call_associations,
                "orphanResultCount": orphan_result_count,
                "pendingCallCount": pending_call_count,
                "itemAssociations": [
                    {
                        "ordinal": item["ordinal"],
                        "kind": item["kind"],
                        "association": item.get("association"),
                    }
                    for item in f7_exec_items
                ],
            },
            "pagination": pagination_details,
            "oldData": old_details,
            "readOnly": read_only_details,
            "ui": {
                "labels": ui_labels,
                "booleans": ui_booleans,
                "checks": ui_report.get("checks"),
                "errors": ui_report.get("errors"),
                "requests": ui_report.get("requests"),
                "command": ui_report.get("command"),
                "durationSeconds": ui_report.get("durationSeconds"),
                "limitation": (
                    "Node DOM stub + static responsive CSS/HTML checks against the "
                    "real HTTP endpoints; not a browser layout/pixel test"
                ),
            },
            "regression": regression,
        },
    }


def _managed(running: RunningServer) -> Any:
    class _Context:
        def __enter__(self) -> RunningServer:
            return running.start()

        def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
            running.stop()

    return _Context()


def _count_by(entries: list[dict[str, Any]], key: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for entry in entries:
        value = str(entry.get(key))
        counts[value] = counts.get(value, 0) + 1
    return dict(sorted(counts.items()))


def write_observation(document: dict[str, Any], output: Path) -> None:
    output = output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(output.name + ".tmp")
    temporary.write_text(
        json.dumps(document, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, output)


def main(argv: list[str] | None = None) -> int:
    script_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(
        description="Generate real T42 target-side acceptance evidence.",
    )
    parser.add_argument("--root", default=str(script_root))
    parser.add_argument("--fixture", default=None)
    parser.add_argument(
        "--output",
        default=None,
        help="Observation output path (default: <root>/evidence/t42-observation.json).",
    )
    args = parser.parse_args(argv)

    root = Path(args.root).expanduser().resolve()
    if not (root / "ac" / "timeline_query.py").is_file():
        parser.error(f"target root does not look like examples/t42-target: {root}")
    output = (
        Path(args.output).expanduser().resolve()
        if args.output
        else root / "evidence" / "t42-observation.json"
    )
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    if args.fixture:
        fixture_path = Path(args.fixture).expanduser().resolve()
    else:
        from tools.scenario import trusted_fixture_path

        fixture_path = trusted_fixture_path(root)

    document = build_observation(root, fixture_path)
    write_observation(document, output)

    expected = document["expected"]
    print(f"T42 observation written: {output.name}")
    print(f"fixture: {document['fixture']['path']} ({document['fixture']['sha256']})")
    print(f"expectedDigest: {document['expectedDigest']}")
    print(
        "order/filter: execution={executionOrder} audit={auditOrder} "
        "failed={failed} approval={approvalAuditOrder} noApproval={noApprovalTasks}".format(
            **expected
        )
    )
    print(
        "access: authorized={authorizedTaskIds} unauthorized={unauthorizedTaskIds} "
        "crossCursorRejected={crossTaskCursorRejected} leak={crossTaskLeak}".format(
            **expected
        )
    )
    print(
        "calls: {callAssociations} orphan={orphanResultCount} pending={pendingCallCount}".format(
            **expected
        )
    )
    print(
        "pagination: pages={page1}/{page2}/{page3}/{page4} "
        "snapshot={snapshotWithoutNewEvent} refreshedIncludesNewEvent={refreshedIncludesNewEvent}".format(
            **expected
        )
    )
    print(
        "old/read-only/ui: empty={emptyTaskState} unknownTime={unknownTimeLabel} "
        "unknownTool={unknownToolLabel} relative={preservesRelativeNumbers} "
        "readOnly={readOnlyUnchanged} writes={writeRequestCount} schema={tableSchemaUnchanged} "
        "regressions={regressionFailures} narrow={narrowScreenUsable} "
        "detail={detailNavigationUsable} filterEmpty={filterAndEmptyStateUsable}".format(
            **expected
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
