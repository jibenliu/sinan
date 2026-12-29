"""Bounded local actions. Callers cannot select an executable, URL or parser."""

from __future__ import annotations

import csv
import http.client
import io
import json
import re
import subprocess
import sys
import tempfile
from http.server import HTTPServer
from pathlib import Path

from node.core.application.verifier import AssertionSpec, DeterministicVerifier
from node.core.ports.workspace import WorkspaceHandle, WorkspacePort


def run_static(manager: WorkspacePort, handle: WorkspaceHandle, assertions: list[AssertionSpec]):
    """Manifest and workspace assertions only. No dynamic evidence is emitted."""
    root = Path(handle.working_copy).resolve(strict=True)
    for spec in assertions:
        if spec.path is None:
            continue
        path = root / spec.path
        if Path(spec.path).is_absolute() or ".." in path.parts or not path.resolve().is_relative_to(root):
            raise ValueError("unsafe static path")
    return DeterministicVerifier(manager).verify(handle, assertions)


def parse_test_report(body: bytes, exit_code: int | None) -> dict:
    result = {"exitCode": exit_code, "status": "UNKNOWN", "reasonCode": "INVALID_REPORT"}
    try:
        report = json.loads(body)
        cases, warnings = report["cases"], report["warnings"]
        if not isinstance(warnings, list) or not isinstance(cases, list):
            return result
        if any(c["status"] not in {"PASS", "FAIL", "SKIP"} for c in cases):
            return result
        result.update(cases=cases, warnings=warnings,
                      failures=[c["id"] for c in cases if c["status"] == "FAIL"],
                      skipped=[c["id"] for c in cases if c["status"] == "SKIP"])
        if [c["id"] for c in cases] != ["test_visible_pages"] or result["skipped"]:
            return {**result, "reasonCode": "REQUIRED_TEST_MISSING"}
        failed = bool(result["failures"])
        if exit_code != int(failed):
            return result
        return {**result, "status": "FAIL" if failed else "PASS",
                "reasonCode": "ORDER_MISMATCH" if failed else "MATCH"}
    except (ValueError, KeyError, TypeError):
        return result


def run_project_test(visible_ids: list, expected_pages: list, timeout_ms: int = 5000) -> dict:
    """The executable, case, parser and script live outside both workspaces."""
    script = Path(__file__).with_name("project_case.py")
    try:
        with tempfile.TemporaryDirectory() as root:
            proc = subprocess.run(
                [sys.executable, "-I", "-B", str(script)],
                env={"HOME": root, "TMPDIR": root}, cwd=root, timeout=timeout_ms / 1000,
                input=json.dumps({"visibleIds": visible_ids, "expectedPages": expected_pages}).encode(),
                capture_output=True, check=False,
            )
    except (OSError, subprocess.TimeoutExpired):
        return {"exitCode": None, "status": "UNKNOWN", "reasonCode": "TEST_UNAVAILABLE"}
    return parse_test_report(proc.stdout, proc.returncode)


def parse_csv(data: bytes) -> list[str]:
    """file.parseCsv@1 only accepts bounded UTF-8 records with a single ID column."""
    if len(data) > 65536:
        raise ValueError("file too large")
    rows = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    if next(rows, None) != ["id"]:
        raise ValueError("invalid header")
    ids = []
    for row in rows:
        if len(row) != 1 or not re.fullmatch("[A-Za-z0-9_-]{1,64}", row[0]):
            raise ValueError("invalid ID")
        ids.append(row[0])
    return ids


def http_get(server: HTTPServer, endpoint: str) -> dict:
    """Only accept the verifier's in-process, bound loopback application."""
    if endpoint not in {"/snapshot", "/snapshot/2", "/refresh"}:
        raise ValueError("unregistered endpoint")
    unknown = {"status": "UNKNOWN", "reasonCode": "REQUEST_UNAVAILABLE"}
    try:
        host, port = server.socket.getsockname()
        if host != "127.0.0.1" or not port:
            return unknown
        conn = http.client.HTTPConnection(host, port, timeout=2)
        try:
            conn.request("GET", endpoint)
            response = conn.getresponse()
            result = {"httpStatus": response.status, "endpoint": endpoint}
            if response.status != 200:
                return {**result, "status": "FAIL", "reasonCode": "APP_ERROR"}
            raw = response.read(65537)
        finally:
            conn.close()
        if len(raw) <= 65536:
            ids = json.loads(raw)
            if isinstance(ids, list) and all(isinstance(i, str) for i in ids):
                return {**result, "responseBody": ids, "status": "PASS", "reasonCode": "RESPONSE"}
        return {**result, "status": "FAIL", "reasonCode": "INVALID_RESPONSE"}
    except (OSError, http.client.HTTPException):
        return unknown
    except (ValueError, RecursionError):
        return {"status": "FAIL", "reasonCode": "INVALID_RESPONSE"}


def compare_snapshot(server: HTTPServer, initial: list[str], appended: str) -> dict:
    responses = [http_get(server, path) for path in ("/snapshot", "/snapshot/2", "/refresh")]
    status = {item["status"] for item in responses}
    if status == {"PASS"}:
        first, second, refresh = [item["responseBody"] for item in responses]
        correct = first + second == initial and refresh == [*initial, appended]
        status = {"PASS" if correct else "FAIL"}
    return {"status": "FAIL" if "FAIL" in status else "UNKNOWN" if "UNKNOWN" in status else "PASS",
            "evidence": responses}
