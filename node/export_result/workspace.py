"""Node workspace mapping/selection and read-only coordinator task-state reads.

Extracted from ``node.export_result``; every historical name is re-exported
there for compatibility.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import quote

from node.adapters.sync.http import CoordinatorHttpClient
from node.core.ports.workspace import WorkspaceHandle
from node.export_result.common import ExportError
from node.verification.candidates import CandidateError, load_for_export


def load_workspace_mappings(
    store_path: Path,
    task_id: str,
) -> list[tuple[str, WorkspaceHandle]]:
    """Read node_workspaces via a read-only SQLite connection."""

    if not store_path.is_file():
        raise ExportError(f"node store not found: {store_path}")
    try:
        uri = f"file:{quote(str(store_path.resolve()), safe='/')}?mode=ro"
        connection = sqlite3.connect(uri, uri=True)
        connection.row_factory = sqlite3.Row
        try:
            rows = connection.execute(
                "SELECT run_id, task_id, handle_json, created_at, updated_at "
                "FROM node_workspaces WHERE task_id = ? "
                "ORDER BY updated_at DESC, created_at DESC, rowid DESC",
                (task_id,),
            ).fetchall()
        finally:
            connection.close()
    except sqlite3.Error as error:
        raise ExportError(f"cannot read node workspace mapping: {error}") from error
    mappings: list[tuple[str, WorkspaceHandle]] = []
    for row in rows:
        try:
            handle = WorkspaceHandle(**json.loads(row["handle_json"]))
        except (TypeError, ValueError, json.JSONDecodeError) as error:
            raise ExportError(
                f"invalid workspace mapping for run {row['run_id']!r}: {error}"
            ) from error
        if row["task_id"] != task_id:
            raise ExportError("workspace mapping task mismatch")
        if not isinstance(handle.workspace_id, str) or not handle.workspace_id:
            raise ExportError("workspace mapping has no workspace id")
        mappings.append((str(row["run_id"]), handle))
    return mappings


def select_workspace(
    task: Mapping[str, Any],
    mappings: Sequence[tuple[str, WorkspaceHandle]],
    run_id: str | None,
) -> tuple[str, WorkspaceHandle]:
    """Select the accepted run; ambiguity is explicit (never guess)."""

    if not mappings:
        raise ExportError("no node workspace mapping found for task")
    by_run = {run: handle for run, handle in mappings}
    current_run = task.get("currentRunId")
    if run_id:
        if run_id not in by_run:
            raise ExportError(f"run {run_id!r} has no node workspace mapping for task")
        if isinstance(current_run, str) and current_run and run_id != current_run:
            raise ExportError(
                f"run {run_id!r} is not the task's current/accepted run "
                f"({current_run!r})"
            )
        return run_id, by_run[run_id]
    if isinstance(current_run, str) and current_run:
        if current_run not in by_run:
            raise ExportError(
                f"task current run {current_run!r} has no node workspace mapping"
            )
        return current_run, by_run[current_run]
    if len(by_run) == 1:
        run, handle = next(iter(by_run.items()))
        return run, handle
    raise ExportError(
        "task has multiple workspace runs and no currentRunId; pass --run RUN_ID "
        f"(available: {', '.join(sorted(by_run))})"
    )


def _accepted_workspace(
    task: Mapping[str, Any],
    store_path: Path,
    workspace_root: Path,
    run_id: str | None,
) -> tuple[str, WorkspaceHandle, dict[str, str] | None]:
    """Contract tasks export only the candidate bound to the accepted report."""
    mode = task.get("acceptanceMode")
    if mode is None and not any(task.get(k) is not None for k in ("acceptedCandidate", "contractDigest")):
        mappings = load_workspace_mappings(store_path, task["taskId"])
        selected, handle = select_workspace(task, mappings, run_id)
        return selected, handle, None

    binding = task.get("acceptedCandidate")
    keys = (
        "runId", "contractDigest", "baselineDigest", "candidateDigest",
        "workspaceRev", "artifactRef", "attemptId", "reportDigest",
    )
    if (
        mode != "ACCEPTANCE_V1" or not isinstance(binding, Mapping)
        or any(not isinstance(binding.get(k), str) or not binding[k] for k in keys)
        or binding["contractDigest"] != task.get("contractDigest")
        or binding["runId"] != task.get("currentRunId")
        or (run_id is not None and binding["runId"] != run_id)
        or (task.get("reportRef") is not None and task["reportRef"] != binding["attemptId"])
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", binding["reportDigest"])
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", binding["attemptId"])
    ):
        raise ExportError("missing or inconsistent accepted candidate binding")
    for approval in task.get("approvals") or []:
        if not isinstance(approval, Mapping) or (
            approval.get("kind") != "FINAL" or approval.get("choice") != "ACCEPT"
        ):
            continue
        facts = approval.get("boundFacts")
        if isinstance(facts, Mapping) and any(
            facts[key] != binding[key] for key in keys if key in facts
        ):
            raise ExportError("accepted candidate differs from final approval")
    try:
        candidate = load_for_export(
            store_path, workspace_root, binding["runId"], binding["artifactRef"],
            contract_digest=binding["contractDigest"],
            baseline_digest=binding["baselineDigest"],
            candidate_digest=binding["candidateDigest"],
            workspace_rev=binding["workspaceRev"],
            generation=binding.get("generation"),
        )
    except CandidateError as error:
        raise ExportError(f"accepted candidate unavailable: {error}") from error
    return candidate.run_id, candidate.handle, {k: binding[k] for k in keys}


def fetch_task_state(
    coordinator: str,
    task_id: str,
    *,
    node_id: str,
    node_token: str | None,
) -> dict[str, Any]:
    """Read-only node-scoped task read; authority for the DONE gate."""

    client = CoordinatorHttpClient(
        coordinator,
        node_id=node_id,
        node_token=node_token,
    )
    try:
        return client.get_task(task_id)
    except Exception as error:  # noqa: BLE001 - clear fail-closed message
        raise ExportError(
            "cannot read task state from coordinator (read-only GET /v1/tasks/"
            f"{task_id}): {type(error).__name__}: {error}"
        ) from error


def _validate_task_gate(task: Mapping[str, Any], task_id: str) -> None:
    if task.get("taskId") != task_id:
        raise ExportError(
            f"coordinator task id mismatch: {task.get('taskId')!r} != {task_id!r}"
        )
    phase = task.get("phase")
    if phase != "DONE":
        raise ExportError(
            f"task {task_id} phase is {phase!r}; export v0 allows DONE only "
            "(incomplete/quarantined/cancelled results are never exported as accepted)"
        )
