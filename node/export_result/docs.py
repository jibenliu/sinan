"""Approval summary, README and manifest document builders for export v0.

Extracted from ``node.export_result``; every historical name is re-exported
there for compatibility.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from node.core.ports.workspace import WorkspaceHandle
from node.export_result.common import (
    EXPORT_KIND,
    EXPORT_SCHEMA_VERSION,
    PATCH_LIMIT_NOTE,
)


def _approval_summary(task: Mapping[str, Any]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for approval in task.get("approvals", []) or []:
        if not isinstance(approval, dict):
            continue
        result.append(
            {
                "approvalId": approval.get("approvalId"),
                "kind": approval.get("kind"),
                "state": approval.get("state"),
                "choice": approval.get("choice"),
                "runId": approval.get("runId"),
            }
        )
    return result


def _readme_text(
    *,
    task_id: str,
    run_id: str,
    project_id: Any,
    node_id: str,
    handle: WorkspaceHandle,
    task: Mapping[str, Any],
    approvals: Sequence[Mapping[str, Any]],
    counts: Mapping[str, int],
    bundle_digest: str,
    bundle_size: int,
    changes_sha: str,
    patch_sha: str,
    file_hashes: Mapping[str, str],
) -> str:
    approval_lines = (
        "\n".join(
            f"- `{a.get('approvalId')}` — {a.get('kind')} {a.get('state')}"
            + (f" / {a.get('choice')}" if a.get("choice") else "")
            for a in approvals
        )
        or "- (no approvals present in the coordinator task projection)"
    )
    candidate = task.get("acceptedCandidate")
    accepted_lines = [
        f"- Accepted artifact `{candidate['artifactRef']}`",
        f"- Acceptance contract `{candidate['contractDigest']}`",
        f"- Verification attempt `{candidate['attemptId']}`",
        f"- Verification report `{candidate['reportDigest']}`",
    ] if candidate else []
    lines = [
        "# Accepted result export — v0",
        "",
        "> **This is an accepted-result snapshot, not a merge or release.**",
        "> Export v0 is a node-local, read-only CLI. It does not commit, push,",
        "> merge, release, write back to GitHub/the coordinator, or modify the",
        "> source repository or workspace. The operator applies the patch.",
        "",
        "## Identity",
        "",
        f"- Task: `{task_id}` (phase `DONE`, rev `{task.get('rev')}`, goalVersion `{task.get('goalVersion')}`)",
        f"- Project: `{project_id}`; node: `{node_id}`",
        f"- Accepted run: `{run_id}` (epoch `{task.get('currentRunEpoch')}`)",
        f"- Workspace: `{handle.workspace_id}`; workspaceRev `{handle.workspace_rev}`; baseRef `{handle.base_ref}`",
        f"- Baseline digest: `{handle.baseline_digest}`",
        f"- Candidate digest: `{task.get('_candidateDigest', 'see changes.json / manifest.json')}`",
        *accepted_lines,
        f"- Change counts: added {counts.get('added', 0)}, modified {counts.get('modified', 0)}, deleted {counts.get('deleted', 0)}",
        "",
        "Approvals from the coordinator task read projection:",
        "",
        approval_lines,
        "",
        "Audit anchor: this README/manifest records task/run/workspace/approval ids and content hashes.",
        "Full coordinator audit events/outbox are not copied into this export; query the",
        "coordinator task events/audit APIs separately. The export is not a replacement for the audit trail.",
        "",
        "## Files",
        "",
        "| file | sha256 | size |",
        "| --- | --- | --- |",
        f"| `workspace.tar.gz` | `{file_hashes['workspace.tar.gz']}` | {bundle_size} |",
        f"| `changes.json` | `{file_hashes['changes.json']}` | — |",
        f"| `result.patch` | `{file_hashes['result.patch']}` | — |",
        "| `README.md` | (self; see manifest.json) | — |",
        f"| `manifest.json` | (self manifest; see file) | — |",
        "",
        "`workspace.tar.gz` is the bounded deterministic workspace bundle: it contains",
        "`bundle.json`, `baseline.json`, `work/...` (the accepted working copy), and",
        "`baseline-work/...` for changed baseline files when the original source was",
        "available. No source path is stored in bundle metadata; it may contain original",
        "baseline file content needed for review. Keep the archive within your trusted boundary.",
        "",
        "## Apply the patch",
        "",
        "`--source` at export time was required to match the workspace baseline manifest",
        "exactly. Apply the patch to a clean checkout/copy of that same baseline. The",
        "recipient does not need the source path used by the exporter.",
        "",
        "```bash",
        "# from the root of a clean checkout of the matching baseline",
        "git apply --check /path/to/export/result.patch",
        "git apply /path/to/export/result.patch",
        "```",
        "",
        "`git apply` is the verification/apply tool for the emit; this exporter uses only",
        "Python stdlib and does not run git or contact a remote. Conflicts, partial",
        "application, commit/PR creation and any release step are the operator's",
        "responsibility. Export v0 does not guarantee the patch applies cleanly to a",
        "different baseline or to a repository with unrelated local changes.",
        "",
        "## Verify the result",
        "",
        "1. Compare the patched files against `changes.json` entries (`after.sha256`)",
        "   and/or extract `workspace.tar.gz` and compare `work/` file hashes.",
        "2. `changes.json` lists added/modified/deleted paths with before/after sizes",
        "   and sha256 values; the patch contains only text file diffs.",
        "3. `manifest.json` records every output file hash (except itself), task/run ids,",
        "   workspace ids/digests and the source-verification/limits notes.",
        "4. The export is read-only: store, workspace and source hashes/mtimes were",
        "   verified unchanged by tests. Only the `--out` directory was written.",
        "",
        "## Limits (v0)",
        "",
        "- DONE-only: governed by a read-only node-scoped coordinator task read; local",
        "  node state has no task-phase mirror. Non-DONE/quarantined/tampered/ambiguous",
        "  workspaces fail closed and write no export.",
        "- `--source` is required and must exactly match the workspace's baseline",
        "  manifest (all baseline files' sizes/sha256). Wrong or stale source fails.",
        "- Text UTF-8 patch only: binary / non-UTF-8 changes fail closed. File modes/",
        "  executable bits are not represented (manifest hashes only, mode 100644).",
        "- Empty/odd path characters outside `A-Za-z0-9._@+/-` are rejected in patches.",
        "- No merge/release/GitHub writeback; no commit/push; no coordinator API/UI",
        "  button; v0 is a node-local CLI only. Snapshot contents may contain source",
        "  code; treat the export directory as sensitive.",
        "",
    ]
    return "\n".join(lines)


def _manifest_document(
    *,
    task: Mapping[str, Any],
    task_id: str,
    run_id: str,
    handle: WorkspaceHandle,
    diff: Mapping[str, Any],
    approvals: Sequence[Mapping[str, Any]],
    counts: Mapping[str, int],
    bundle: Mapping[str, Any],
    bundle_digest: str,
    reported_bundle_digest: Any,
    bundle_size: int,
    file_hashes: Mapping[str, str],
    changes_size: int,
    patch_size: int,
    readme_size: int,
    patch_entries: Sequence[Mapping[str, Any]],
    accepted: Mapping[str, str] | None,
) -> dict[str, Any]:
    """Build the deterministic manifest.json document for one export."""

    manifest: dict[str, Any] = {
        "schemaVersion": EXPORT_SCHEMA_VERSION,
        "kind": EXPORT_KIND,
        "task": {
            "taskId": task_id,
            "phase": task.get("phase"),
            "rev": task.get("rev"),
            "goalVersion": task.get("goalVersion"),
            "projectId": task.get("projectId"),
            "creator": task.get("creator"),
        },
        "run": {
            "runId": run_id,
            "epoch": task.get("currentRunEpoch"),
        },
        "workspace": {
            "workspaceId": handle.workspace_id,
            "workspaceRev": diff.get("workspaceRev"),
            "baseRef": handle.base_ref,
            "baselineDigest": diff.get("baselineDigest"),
            "candidateDigest": diff.get("currentDigest"),
            "changeDigest": diff.get("changeDigest"),
        },
        "approvals": approvals,
        "audit": {
            "taskRev": task.get("rev"),
            "goalVersion": task.get("goalVersion"),
            "note": "coordinator task/audit events are not copied; this export records ids and content hashes",
        },
        "counts": counts,
        "files": {
            "workspace.tar.gz": {"sha256": bundle_digest, "size": bundle_size},
            "changes.json": {"sha256": file_hashes["changes.json"], "size": changes_size},
            "result.patch": {"sha256": file_hashes["result.patch"], "size": patch_size},
            "README.md": {"sha256": file_hashes["README.md"], "size": readme_size},
        },
        "bundle": {
            "format": bundle.get("format"),
            "digest": reported_bundle_digest,
            "size": bundle_size,
            "workspaceRev": bundle.get("workspaceRev"),
            "fileCount": bundle.get("fileCount"),
            "baselineFileCount": bundle.get("baselineFileCount"),
            "baselineDigest": bundle.get("baselineDigest"),
        },
        "patch": {
            "file": "result.patch",
            "format": "git-apply unified diff (text UTF-8)",
            "base": "operator --source verified against baseline manifest (path not recorded)",
            "files": patch_entries,
        },
        "readOnly": {
            "storeOpenedReadOnly": True,
            "sourceModified": False,
            "workspaceModified": False,
            "outputWrittenOnly": "exclusively the --out directory",
        },
        "limits": [
            "DONE-only gate via read-only coordinator task read; local node store has no task phase",
            PATCH_LIMIT_NOTE,
            "file modes/executable bits are not preserved (content hashes only)",
            "not a merge/release/writeback; no commit/push/GitHub or coordinator mutation",
            "v0 node-local CLI only; no coordinator API/Web button",
            "source path and node token are not embedded",
        ],
        "source": "operator-supplied --source verified exactly against baseline manifest (path omitted)",
    }
    if accepted:
        manifest["task"]["acceptanceMode"] = task["acceptanceMode"]
        manifest["acceptedCandidate"] = accepted
    return manifest
