"""Shared test helpers for the T42 target example tests."""

from __future__ import annotations

import json
import threading
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request

from ac import engine, store
from tools import scenario
from tools.loopback import open_url

ROOT = Path(__file__).resolve().parents[1]

#: A dead loopback endpoint used as an ambient proxy in hostile-environment
#: tests. Nothing listens on this port, so any request that actually uses it
#: fails fast with ECONNREFUSED instead of reaching the target server.
BAD_PROXY_URL = "http://127.0.0.1:65534"
BAD_PROXY_ENV = {
    "HTTP_PROXY": BAD_PROXY_URL,
    "HTTPS_PROXY": BAD_PROXY_URL,
    "ALL_PROXY": BAD_PROXY_URL,
    "http_proxy": BAD_PROXY_URL,
    "https_proxy": BAD_PROXY_URL,
    "all_proxy": BAD_PROXY_URL,
    "NO_PROXY": "",
    "no_proxy": "",
}


def trusted_fixture() -> dict[str, Any]:
    return scenario.load_trusted_fixture(scenario.trusted_fixture_path(ROOT))


@dataclass
class HttpResponse:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    raw: bytes = b""
    payload: Any = None

    @property
    def code(self) -> str | None:
        if isinstance(self.payload, dict):
            error = self.payload.get("error")
            if isinstance(error, dict):
                value = error.get("code")
                return str(value) if value is not None else None
        return None

    @property
    def text(self) -> str:
        return self.raw.decode("utf-8", errors="replace")


class RunningServer:
    def __init__(self, server: Any) -> None:
        self.server = server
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


def start_server(test_case: unittest.TestCase, db_path: Path) -> RunningServer:
    import platform_app

    server = platform_app.create_server(db_path, port=0)
    running = RunningServer(server).start()
    test_case.addCleanup(running.stop)
    return running


def http_json(
    base_url: str,
    path: str,
    *,
    method: str = "GET",
    actor: str | None = None,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> HttpResponse:
    request_headers: dict[str, str] = {"Accept": "application/json"}
    if actor is not None:
        request_headers["X-Actor"] = actor
    if body is not None:
        request_headers.setdefault("Content-Type", "application/json")
    if headers:
        request_headers.update(headers)
    request = Request(
        base_url.rstrip("/") + path,
        data=body,
        method=method,
        headers=request_headers,
    )
    try:
        with open_url(request, timeout=10) as response:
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
        raise AssertionError(f"HTTP request failed for {path}: {error}") from error
    payload: Any = None
    if raw:
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = None
    return HttpResponse(
        status=status,
        headers=response_headers,
        raw=raw,
        payload=payload,
    )


def timeline_path(
    task_id: str,
    *,
    track: str = "execution",
    filter_name: str = "all",
    limit: int | None = None,
    cursor: str | None = None,
    extra: str = "",
) -> str:
    from urllib.parse import quote, urlencode

    parameters: dict[str, str] = {"track": track, "filter": filter_name}
    if limit is not None:
        parameters["limit"] = str(limit)
    if cursor is not None:
        parameters["cursor"] = cursor
    query = urlencode(parameters)
    if extra:
        query = f"{query}&{extra}" if query else extra
    return f"/api/task/{quote(task_id, safe='')}/timeline?{query}"


def seed_custom_task(
    db_path: Path,
    task_id: str,
    *,
    owner: str = "actor:U7",
    events: list[dict[str, Any]] | None = None,
    audit: list[dict[str, Any]] | None = None,
) -> None:
    """Seed one custom task through the protected 0.9 writer."""

    engine.init_db(db_path)
    engine.create_task(db_path, task_id, owner=owner, title=f"custom {task_id}")
    for event in events or []:
        engine.append_event(
            db_path,
            task_id,
            int(event["n"]),
            str(event.get("kind", "user")),
            str(event.get("summary", "")),
            call_ref=event.get("call_ref"),
            tool=event.get("tool"),
            outcome=event.get("outcome"),
            dt_ms=event.get("dt_ms"),
            occurred_at=event.get("occurred_at"),
            evidence_ref=event.get("evidence_ref"),
            stream_id=str(event.get("stream_id", engine.DEFAULT_STREAM_ID)),
        )
    for row in audit or []:
        engine.append_audit(
            db_path,
            task_id,
            int(row["rev"]),
            str(row["action"]),
            actor=row.get("actor"),
            approval_ref=row.get("approval_ref"),
            approval_kind=row.get("approval_kind"),
            stamp=row.get("stamp"),
            detail=row.get("detail"),
        )


def fingerprints(db_path: Path) -> dict[str, Any]:
    return store.read_fingerprints(db_path)
