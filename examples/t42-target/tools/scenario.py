"""Target-side scenario seeding for the T42 example.

This is test/observation scaffolding, not product code. It reads the trusted
F7/F8 golden fixture from the repository (never copying or editing it) and
uses the protected ``ac.engine`` writer to build isolated SQLite datastores
that the real read-only timeline target then serves.

Scenarios:

* ``golden``: tasks F7 and F8 seeded from
  ``quality/fixtures/t42/goldens/timeline-f7-f8.json``. F7 belongs to ``actor:U7``
  (the T42 viewer), F8 belongs to ``actor:U8`` so cross-task access can be
  exercised without leaking F8 to U7.
* ``pagination``: the golden fixture plus one new F7 event (``n=15``) appended
  after the first page has been read. Used to prove fixed-snapshot pagination
  versus refresh.
* ``old-data``: a target-side legacy fixture (empty task F9 and old task F10
  with missing/relative time, unknown tool, unclassified result and only
  pause/resume audit rows). The trusted golden has no old-data vector, so this
  scenario is authored from 02-Product/07-SOP AC06 wording.

The golden fixture does not contain owner ids, timestamps, tool names or
evidence references. Seeding therefore only adds what the T42 scenario needs
and records every normalization explicitly in the observation metadata.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Iterable

from ac import engine

FIXTURE_RELATIVE = Path("quality/fixtures/t42/goldens/timeline-f7-f8.json")
DEFAULT_STREAM_ID = engine.DEFAULT_STREAM_ID

#: F7 is the authorized T42 task; F8 belongs to another user.
OWNER_BY_TASK = {
    "F7": "actor:U7",
    "F8": "actor:U8",
}
DEFAULT_OWNER = "actor:U8"
T42_VIEWER = "actor:U7"
OTHER_VIEWER = "actor:U8"
UNAUTHORIZED_VIEWER = "actor:U9"
EMPTY_TASK_ID = "F9"
OLD_TASK_ID = "F10"
PENDING_ORPHAN_TASK_ID = "F11"

#: Legacy result summaries that the 0.9 writer already used for failures.
FAILURE_SUMMARY_MARKERS = ("失败",)

#: Long record for the narrow-screen usability check.
LONG_OLD_SUMMARY = (
    "这是一条用于窄屏验证的旧记录摘要："
    + "超长路径与参数 src/services/coordinator/service.py::handle_pause_resume "
    * 8
    + "确认记录不会被截断而是自动换行，关键入口仍可操作。"
)


def find_repo_root(start: Path) -> Path:
    for candidate in (start, *start.parents):
        if (candidate / FIXTURE_RELATIVE.parent).is_dir():
            return candidate
    raise FileNotFoundError(
        f"could not locate repository root from {start}; "
        f"expected {FIXTURE_RELATIVE.parent}"
    )


def trusted_fixture_path(target_root: Path) -> Path:
    """Locate the trusted fixture (``T42_FIXTURE`` overrides for workspaces)."""

    override = os.environ.get("T42_FIXTURE")
    if override:
        path = Path(override).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"T42_FIXTURE is not a file: {path}")
        return path
    try:
        repo_root = find_repo_root(target_root.resolve())
    except FileNotFoundError:
        repo_root = find_repo_root(Path(__file__).resolve())
    path = repo_root / FIXTURE_RELATIVE
    if not path.is_file():
        raise FileNotFoundError(
            f"trusted fixture is missing: {path}; pass T42_FIXTURE or --fixture"
        )
    return path


def fixture_sha256(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def load_trusted_fixture(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), dict):
        raise ValueError("trusted fixture must be an object with a tasks map")
    tasks = data["tasks"]
    for task_id, task in tasks.items():
        if not isinstance(task, dict):
            raise ValueError(f"fixture task {task_id} must be an object")
        events = task.get("events")
        audit = task.get("audit")
        if not isinstance(events, list) or not isinstance(audit, list):
            raise ValueError(
                f"fixture task {task_id} must have events and audit arrays"
            )
        for event in events:
            if not isinstance(event, dict):
                raise ValueError(f"fixture task {task_id} has a non-object event")
            for key in ("n", "kind", "summary"):
                if key not in event:
                    raise ValueError(
                        f"fixture task {task_id} event is missing {key}"
                    )
        for row in audit:
            if not isinstance(row, dict):
                raise ValueError(f"fixture task {task_id} has a non-object audit row")
            for key in ("rev", "action"):
                if key not in row:
                    raise ValueError(f"fixture task {task_id} audit is missing {key}")
    return data


def normalized_outcome(kind: str, summary: str) -> str | None:
    """Normalize the legacy 0.9 result outcome.

    The golden fixture only carries the result summary. A ``result`` event
    whose summary marks failure becomes ``failed``; any other result is
    ``returned``; non-result events keep ``None``. This is the seed-time
    adaptation of old data, not a query-time guess.
    """

    if summary == "失败" or any(marker in summary for marker in FAILURE_SUMMARY_MARKERS):
        return "failed" if kind == "result" else None
    if kind == "result":
        return "returned"
    return None


def seed_golden_fixture(
    db_path: str | Path,
    fixture: dict[str, Any],
    *,
    task_ids: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Create and seed a database from the trusted F7/F8 fixture."""

    selected = (
        list(task_ids)
        if task_ids is not None
        else list(fixture["tasks"].keys())
    )
    unknown = [task_id for task_id in selected if task_id not in fixture["tasks"]]
    if unknown:
        raise ValueError(f"fixture has no tasks: {unknown}")

    engine.init_db(db_path)
    owners: dict[str, str] = {}
    seeded_events = 0
    seeded_audit = 0
    for task_id in selected:
        task = fixture["tasks"][task_id]
        owner = OWNER_BY_TASK.get(task_id, DEFAULT_OWNER)
        owners[task_id] = owner
        engine.create_task(
            db_path,
            task_id,
            owner=owner,
            title=f"T42 样例任务 {task_id}",
        )
        for event in task["events"]:
            kind = str(event["kind"])
            summary = str(event["summary"])
            engine.append_event(
                db_path,
                task_id,
                int(event["n"]),
                kind,
                summary,
                call_ref=event.get("callRef"),
                tool=event.get("tool"),
                outcome=normalized_outcome(kind, summary),
                dt_ms=event.get("dtMs"),
                occurred_at=event.get("occurredAt"),
                evidence_ref=event.get("evidenceRef"),
                turn_ref=event.get("turnRef"),
                stream_id=str(event.get("streamId") or DEFAULT_STREAM_ID),
            )
            seeded_events += 1
        for row in task["audit"]:
            engine.append_audit(
                db_path,
                task_id,
                int(row["rev"]),
                str(row["action"]),
                actor=row.get("actor"),
                approval_ref=row.get("approvalRef"),
                approval_kind=row.get("approvalKind"),
                stamp=row.get("stamp"),
                detail=row.get("detail"),
            )
            seeded_audit += 1
    return {
        "taskIds": selected,
        "owners": owners,
        "events": seeded_events,
        "auditRows": seeded_audit,
    }


def seed_old_data_fixture(db_path: str | Path) -> dict[str, Any]:
    """Create and seed the target-side old-data scenario (F9, F10)."""

    engine.init_db(db_path)
    engine.create_task(
        db_path,
        EMPTY_TASK_ID,
        owner=T42_VIEWER,
        title="空任务 F9（无事件、无审计）",
    )
    engine.create_task(
        db_path,
        OLD_TASK_ID,
        owner=T42_VIEWER,
        title="旧记录任务 F10",
    )

    # n=1: no absolute time and no relative offset -> UNKNOWN.
    engine.append_event(
        db_path,
        OLD_TASK_ID,
        1,
        "user",
        "旧任务目标",
    )
    # n=5: relative time only (dt_ms=0), tool name unknown, evidence present.
    engine.append_event(
        db_path,
        OLD_TASK_ID,
        5,
        "tool",
        "旧工具调用",
        dt_ms=0,
        tool=None,
        evidence_ref="evidence://legacy/old-data#call-5",
    )
    # n=7: relative time only (dt_ms=1500), result outcome not classified.
    engine.append_event(
        db_path,
        OLD_TASK_ID,
        7,
        "result",
        "旧返回（结果分类缺失）",
        call_ref=5,
        dt_ms=1500,
        outcome=None,
    )
    # n=9: legacy unknown kind, missing time, long summary for narrow screens.
    engine.append_event(
        db_path,
        OLD_TASK_ID,
        9,
        "legacy_sync",
        LONG_OLD_SUMMARY,
    )

    # Historical manual operations only: no approval metadata at all.
    engine.append_audit(
        db_path,
        OLD_TASK_ID,
        1,
        "pause",
        detail="旧人工暂停",
    )
    engine.append_audit(
        db_path,
        OLD_TASK_ID,
        2,
        "resume",
        detail="旧人工恢复",
    )

    # Legacy call data: one call that never returned and one orphan result.
    engine.create_task(
        db_path,
        PENDING_ORPHAN_TASK_ID,
        owner=T42_VIEWER,
        title="旧调用记录 F11（待返回与孤立结果）",
    )
    engine.append_event(
        db_path,
        PENDING_ORPHAN_TASK_ID,
        1,
        "tool",
        "旧待返回调用",
        dt_ms=None,
        tool=None,
    )
    engine.append_event(
        db_path,
        PENDING_ORPHAN_TASK_ID,
        2,
        "result",
        "旧孤立结果",
        call_ref=99,
        outcome="returned",
    )
    return {
        "taskIds": [EMPTY_TASK_ID, OLD_TASK_ID, PENDING_ORPHAN_TASK_ID],
        "emptyTask": EMPTY_TASK_ID,
        "oldTask": OLD_TASK_ID,
        "pendingOrphanTask": PENDING_ORPHAN_TASK_ID,
        "events": 6,
        "auditRows": 2,
    }


def seed_pagination_fixture(
    db_path: str | Path,
    fixture: dict[str, Any],
) -> dict[str, Any]:
    """Seed the golden fixture for the fixed-snapshot pagination scenario.

    The new event ``n=15`` is appended later (after page 1) by the observation
    protocol / test, not here.
    """

    return seed_golden_fixture(db_path, fixture)
