#!/usr/bin/env python3
"""Read-only HTTP surface for the 0.9 task detail console.

This is the frozen pre-T42 baseline (W0) of the target's read-only server. It
serves the task detail page and read-only task summary routes. The T42 change
adds only the GET timeline route and its read-only query dependency; every
other route, permission check and the read-only method policy stay unchanged.

Run locally::

    python examples/t42-target/tools/seed_demo.py --db /tmp/t42-target.sqlite3
    python examples/t42-target/platform_app.py --db /tmp/t42-target.sqlite3 --port 8082
    # open http://127.0.0.1:8082/?task=F7
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from ac import store
from ac.timeline_query import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    TimelineError,
    TimelineService,
)

DEFAULT_VIEWER = "actor:U7"
READ_METHODS = frozenset({"GET", "HEAD"})
TIMELINE_QUERY_PARAMETERS = frozenset({"track", "filter", "limit", "cursor"})


def _json_bytes(payload: Any) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
    ).encode("utf-8")


def _error_body(code: str, message: str) -> dict[str, Any]:
    return {"error": {"code": code, "message": message}}


def _parse_timeline_parameters(query: str) -> dict[str, Any]:
    """Whitelist and parse the timeline query string."""

    parsed = parse_qs(query, keep_blank_values=True)
    for key in parsed:
        if key not in TIMELINE_QUERY_PARAMETERS:
            raise TimelineError(
                "INVALID_ARGUMENT",
                400,
                f"unsupported query parameter: {key}",
            )
        if len(parsed[key]) != 1:
            raise TimelineError(
                "INVALID_ARGUMENT",
                400,
                f"duplicate query parameter: {key}",
            )
    track = parsed.get("track", ["execution"])[0] or "execution"
    filter_name = parsed.get("filter", ["all"])[0] or "all"

    limit_values = parsed.get("limit")
    if limit_values is None or limit_values[0] == "":
        limit = DEFAULT_LIMIT
    else:
        raw_limit = limit_values[0]
        if not raw_limit.isdigit():
            raise TimelineError(
                "INVALID_ARGUMENT",
                400,
                f"limit must be an integer between 1 and {MAX_LIMIT}",
            )
        limit = int(raw_limit)

    cursor_values = parsed.get("cursor")
    cursor = cursor_values[0] if cursor_values is not None else None
    if cursor == "":
        cursor = None
    return {
        "track": track,
        "filter_name": filter_name,
        "limit": limit,
        "cursor": cursor,
    }


class TaskDetailHTTPServer(ThreadingHTTPServer):
    """Threaded read-only server that records every request it receives."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        db_path: str,
        default_viewer: str,
        ui_path: Path,
    ) -> None:
        self.db_path = db_path
        self.default_viewer = default_viewer
        self.ui_path = ui_path
        self.service = TimelineService(db_path)
        self._request_log: list[dict[str, Any]] = []
        self._errors: list[str] = []
        super().__init__(server_address, TaskDetailRequestHandler)

    def record_request(self, method: str, path: str, status: int) -> None:
        self._request_log.append(
            {"method": method, "path": path, "status": int(status)}
        )

    def record_error(self, message: str) -> None:
        self._errors.append(message)

    def requests_snapshot(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self._request_log]

    def errors_snapshot(self) -> list[str]:
        return list(self._errors)


class TaskDetailRequestHandler(BaseHTTPRequestHandler):
    server_version = "T42TaskDetail/0.9"
    sys_version = ""

    # ------------------------------------------------------------------
    # HTTP method entry points
    # ------------------------------------------------------------------

    def do_GET(self) -> None:  # noqa: N802 (http.server naming)
        self._recorded = False
        self._handle_read(head=False)

    def do_HEAD(self) -> None:  # noqa: N802
        self._recorded = False
        self._handle_read(head=True)

    def do_POST(self) -> None:  # noqa: N802
        self._recorded = False
        self._reject_write()

    def do_PUT(self) -> None:  # noqa: N802
        self._recorded = False
        self._reject_write()

    def do_PATCH(self) -> None:  # noqa: N802
        self._recorded = False
        self._reject_write()

    def do_DELETE(self) -> None:  # noqa: N802
        self._recorded = False
        self._reject_write()

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._recorded = False
        self._reject_write()

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Keep stdout/stderr clean for evidence runs; the server records
        # method/path/status for read-only and write-request accounting.
        return

    def send_response(self, code: int, message: str | None = None) -> None:
        super().send_response(code, message)
        if not getattr(self, "_recorded", False):
            self.server.record_request(
                self.command,
                urlsplit(self.path).path,
                code,
            )
            self._recorded = True

    # ------------------------------------------------------------------
    # Response helpers
    # ------------------------------------------------------------------

    def _send_bytes(
        self,
        body: bytes,
        content_type: str,
        *,
        status: int = 200,
        head: bool = False,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def _send_json(
        self,
        payload: Any,
        *,
        status: int = 200,
        head: bool = False,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self._send_bytes(
            _json_bytes(payload),
            "application/json; charset=utf-8",
            status=status,
            head=head,
            extra_headers=extra_headers,
        )

    def _reject_write(self) -> None:
        self._send_json(
            _error_body(
                "METHOD_NOT_ALLOWED",
                "task detail console is read-only; only GET and HEAD are supported",
            ),
            status=405,
            extra_headers={"Allow": "GET, HEAD"},
        )

    # ------------------------------------------------------------------
    # Identity boundary
    # ------------------------------------------------------------------

    def _viewer(self) -> str:
        raw = self.headers.get("X-Actor")
        if raw is None:
            return self.server.default_viewer
        return raw.strip()

    # ------------------------------------------------------------------
    # Read routing
    # ------------------------------------------------------------------

    def _handle_read(self, *, head: bool) -> None:
        url = urlsplit(self.path)
        path = url.path
        if path in {"/", "/index.html", "/web/index.html"}:
            self._serve_ui(head=head)
            return
        if path == "/api/health":
            self._send_json({"status": "ok"}, head=head)
            return
        parts = [unquote(part) for part in path.strip("/").split("/")]
        if len(parts) == 3 and parts[0] == "api" and parts[1] == "task":
            self._serve_task_summary(parts[2], head=head)
            return
        if (
            len(parts) == 4
            and parts[0] == "api"
            and parts[1] == "task"
            and parts[3] == "timeline"
        ):
            self._serve_timeline(parts[2], url.query, head=head)
            return
        self._send_json(
            _error_body("NOT_FOUND", "not found"),
            status=404,
            head=head,
        )

    def _serve_ui(self, *, head: bool) -> None:
        ui_path: Path = self.server.ui_path
        try:
            body = ui_path.read_bytes()
        except OSError:
            self._send_json(
                _error_body("UI_UNAVAILABLE", "task detail UI is unavailable"),
                status=404,
                head=head,
            )
            return
        self._send_bytes(
            body,
            "text/html; charset=utf-8",
            head=head,
        )

    def _serve_task_summary(self, task_id: str, *, head: bool) -> None:
        if not task_id:
            self._send_json(
                _error_body("TASK_NOT_FOUND", "task not found or not visible"),
                status=404,
                head=head,
            )
            return
        viewer = self._viewer()
        try:
            with store.ReadOnlyStore(self.server.db_path) as reader:
                task = reader.get_task(task_id)
                if task is None or task.get("owner") != viewer:
                    # Unknown and unauthorized are deliberately indistinguishable.
                    self._send_json(
                        _error_body("TASK_NOT_FOUND", "task not found or not visible"),
                        status=404,
                        head=head,
                    )
                    return
                events = reader.list_events(task_id)
                audit = reader.list_audit_rows(task_id)
        except sqlite3.Error as error:
            self.server.record_error(f"task summary failed: {error}")
            self._send_json(
                _error_body("DATASTORE_UNAVAILABLE", "datastore is unavailable"),
                status=503,
                head=head,
            )
            return
        self._send_json(
            {
                "taskId": task["task_id"],
                "projectId": task["project_id"],
                "title": task["title"],
                "events": events,
                "audit": audit,
            },
            head=head,
        )

    def _serve_timeline(self, task_id: str, query: str, *, head: bool) -> None:
        try:
            parameters = _parse_timeline_parameters(query)
            payload = self.server.service.query(
                task_id,
                viewer=self._viewer(),
                track=parameters["track"],
                filter_name=parameters["filter_name"],
                limit=parameters["limit"],
                cursor=parameters["cursor"],
            )
        except TimelineError as error:
            self._send_json(error.to_dict(), status=error.status, head=head)
            return
        except (sqlite3.Error, FileNotFoundError) as error:
            self.server.record_error(f"timeline query failed: {error}")
            self._send_json(
                _error_body("DATASTORE_UNAVAILABLE", "datastore is unavailable"),
                status=503,
                head=head,
            )
            return
        except Exception as error:  # pragma: no cover - defensive boundary
            self.server.record_error(f"timeline query crashed: {error!r}")
            self._send_json(
                _error_body("INTERNAL_ERROR", "internal error"),
                status=500,
                head=head,
            )
            return
        self._send_json(payload, head=head)


def create_server(
    db_path: str | Path,
    *,
    host: str = "127.0.0.1",
    port: int = 0,
    default_viewer: str = DEFAULT_VIEWER,
    ui_path: str | Path | None = None,
) -> TaskDetailHTTPServer:
    """Create (but do not start) a read-only task detail server."""

    resolved_db = Path(db_path).expanduser().resolve()
    resolved_ui = (
        Path(ui_path).expanduser().resolve()
        if ui_path is not None
        else Path(__file__).resolve().parent / "web" / "index.html"
    )
    return TaskDetailHTTPServer(
        (host, int(port)),
        db_path=str(resolved_db),
        default_viewer=default_viewer,
        ui_path=resolved_ui,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the read-only 0.9 task detail console.",
    )
    parser.add_argument(
        "--db",
        required=True,
        help="Seeded SQLite datastore.",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8082)
    parser.add_argument(
        "--viewer",
        default=DEFAULT_VIEWER,
        help="Default viewer used when no X-Actor header is sent.",
    )
    args = parser.parse_args(argv)
    db_path = Path(args.db).expanduser().resolve()
    if not db_path.is_file():
        parser.error(f"datastore does not exist: {db_path}")
    server = create_server(
        db_path,
        host=args.host,
        port=args.port,
        default_viewer=args.viewer,
    )
    host, port = server.server_address[:2]
    print(f"Task detail console (read-only) serving on http://{host}:{port}")
    print(f"  UI:   http://{host}:{port}/?task=F7")
    print(f"  API:  http://{host}:{port}/api/task/F7/timeline?track=execution")
    print(f"  DB:   {db_path} (opened read-only per query)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping task detail console.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
