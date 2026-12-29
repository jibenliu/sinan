"""Markdown rendering for landing plans and reports."""

from __future__ import annotations

import re
from typing import Any, Mapping

from node.workspace.landing.common import (
    MAX_CHANGED_FILES,
    MAX_COMMITS,
    MAX_DIRTY_FILES,
    MAX_RESCUE_BRANCHES,
    MAX_TASKS,
    TOOL_NAME,
    _clean_text,
)

# -- Markdown rendering ----------------------------------------------------


def _md_code(value: Any) -> str:
    text = _clean_text(value)
    if not text:
        return "``"
    runs = [len(match.group(0)) for match in re.finditer(r"`+", text)]
    fence = "`" * (max(runs) + 1 if runs else 1)
    if text.startswith("`") or text.endswith("`"):
        return f"{fence} {text} {fence}"
    return f"{fence}{text}{fence}"


def _fenced_block(content: str, info: str = "") -> str:
    text = content.rstrip("\n")
    runs = [len(match.group(0)) for match in re.finditer(r"`+", text)]
    fence = "`" * max(3, (max(runs) + 1) if runs else 3)
    return f"{fence}{info}\n{text}\n{fence}"


def _render_review_status(review: Mapping[str, Any]) -> str:
    if not review.get("safe"):
        return "unsafe or not inspected"
    if not review.get("exists"):
        return "missing"
    if review.get("inSync"):
        return "clean, in sync"
    branch = review.get("branch") or "detached HEAD"
    return (
        f"needs attention (branch={branch}, clean={review.get('clean')}, "
        f"head in sync={review.get('headMatches')})"
    )


def _render_session_markdown(item: Mapping[str, Any]) -> list[str]:
    lines: list[str] = [
        f"## Session {_md_code(item['sessionId'])} - {str(item['readiness']).upper()}",
        "",
        f"- **Readiness:** {_md_code(item['readiness'])} - {_clean_text(item['reason'])}",
        "- **Reasons:** "
        + ", ".join(_md_code(code) for code in item["reasons"]),
        f"- **State:** {_md_code(item['state'])}"
        + (
            f"; active task {_md_code(item['activeTaskId'])}"
            if item.get("activeTaskId")
            else ""
        )
        + (
            f"; active run {_md_code(item['activeRunId'])}"
            if item.get("activeRunId")
            else ""
        )
        + (
            "; already merged into base"
            if item.get("alreadyMerged")
            else ""
        ),
        f"- **Requires landing:** {'yes' if item.get('requiresLanding') else 'no'}",
        f"- **Repository:** {_md_code(item.get('repoRoot') or '-')}",
        "- **Branch:** "
        + _md_code(item.get("branch") or "-")
        + f" -> base {_md_code(item.get('baseRef') or '-')}"
        + (
            f" ({_md_code(item['baseBranch'])})"
            if item.get("baseBranch")
            else ""
        )
        + f" at {_md_code(str(item.get('baseCommit') or '')[:12] or '-')}; "
        + f"head {_md_code(str(item.get('headCommit') or '')[:12] or '-')}"
        + (
            f"; branch tip {_md_code(str(item.get('branchTip'))[:12])}"
            if item.get("branchTip")
            else ""
        ),
        f"- **Review worktree:** {_md_code(item.get('reviewWorktree') or '-')} - "
        + _render_review_status(item["review"]),
    ]
    review = item["review"]
    if review.get("issue"):
        lines.append(f"  - Issue: {_clean_text(review['issue'])}")
    if review.get("dirtyFiles"):
        shown = ", ".join(_md_code(path) for path in review["dirtyFiles"])
        more = "+" if review.get("dirtyFilesTruncated") else ""
        lines.append(f"  - Uncommitted paths ({len(review['dirtyFiles'])}{more}): {shown}")

    if item["tasks"]:
        lines.append(
            f"- **Tasks ({item.get('tasksTotal', len(item['tasks']))}):**"
        )
        for task in item["tasks"]:
            parts = [
                _md_code(task.get("taskId") or "-")
                + " - "
                + _md_code(task.get("state") or "-")
            ]
            if task.get("commit"):
                parts.append(f"commit {_md_code(str(task['commit'])[:12])}")
            if task.get("rescueBranch"):
                parts.append(f"rescue {_md_code(task['rescueBranch'])}")
            if task.get("inSessionHead") is False:
                parts.append("not in session branch")
            lines.append("  - " + "; ".join(parts))
        if item.get("tasksTruncated"):
            lines.append(
                f"  - ... truncated; total {item.get('tasksTotal')} task records"
            )
    else:
        lines.append("- **Tasks:** none recorded")

    if item["commits"]:
        lines.append(
            f"- **Commits ahead of base ({item['commitsTotal']}):**"
        )
        for commit in item["commits"]:
            lines.append(
                f"  - {_md_code(commit['shortHash'])} {_md_code(commit['subject'])}"
            )
        if item["commitsTruncated"]:
            lines.append(
                f"  - ... showing {len(item['commits'])} of {item['commitsTotal']} commits"
            )
    else:
        lines.append("- **Commits ahead of base:** none")

    if item["changedFiles"]:
        lines.append(
            f"- **Changed files ({item['changedFilesTotal']}):**"
        )
        for entry in item["changedFiles"]:
            status = _md_code(entry.get("status") or "")
            path = _md_code(entry.get("path") or "")
            if entry.get("previousPath"):
                lines.append(
                    f"  - {status} {_md_code(entry['previousPath'])} -> {path}"
                )
            else:
                lines.append(f"  - {status} {path}")
        if item["changedFilesTruncated"]:
            lines.append(
                f"  - ... showing {len(item['changedFiles'])} of "
                f"{item['changedFilesTotal']} changed files"
            )
    else:
        lines.append("- **Changed files:** none")

    if item["rescueBranches"]:
        lines.append(
            f"- **Rescue branches ({item['rescueBranchesTotal']}):**"
        )
        for entry in item["rescueBranches"]:
            parts = [_md_code(entry["branch"])]
            if entry.get("taskId"):
                parts.append(
                    f"task {_md_code(entry['taskId'])} ({_md_code(entry.get('taskState') or '-')})"
                )
            parts.append(f"commit {_md_code(str(entry.get('commit') or '')[:12])}")
            if entry.get("subject"):
                parts.append(_md_code(entry["subject"]))
            if entry.get("inSessionBranch") is False:
                parts.append("not in session branch")
            lines.append("  - " + " - ".join(parts))
        if item.get("rescueBranchesTruncated"):
            lines.append(
                f"  - ... showing {len(item['rescueBranches'])} of "
                f"{item['rescueBranchesTotal']} rescue branches"
            )

    if item.get("warnings"):
        lines.append("- **Warnings:**")
        for warning in item["warnings"]:
            lines.append(f"  - {_clean_text(warning)}")
    if item.get("gitErrors"):
        lines.append("- **Git inspection errors:**")
        for error in item["gitErrors"]:
            lines.append(f"  - {_clean_text(error)}")

    lines.extend(["", "### Steps (manual only)"])
    for index, step in enumerate(item["steps"], 1):
        lines.extend(["", f"#### {index}. {_clean_text(step['title'])}", ""])
        lines.append(_clean_text(step["description"]))
        for command in step["commands"]:
            lines.extend(["", _fenced_block(command, "bash")])
        flags = [
            "requires confirmation" if step["requiresConfirmation"] else "inspection only",
            "not executed automatically",
        ]
        lines.extend(["", "_" + "; ".join(flags) + "_"])

    pr = item.get("pr")
    if pr:
        base_label = pr.get("baseBranch") or pr.get("baseRef") or "-"
        lines.extend(
            [
                "",
                "### Suggested pull request (not created automatically)",
                "",
                f"- **Title:** {_md_code(pr['title'])}",
                f"- **Base:** {_md_code(base_label)} <- **Head:** {_md_code(pr['headBranch'])}",
                f"- **Suggested text:** yes; no pull request was created by Sinan.",
                "",
                "**Suggested body (Markdown):**",
                "",
                _fenced_block(pr["body"], "markdown"),
            ]
        )

    if item.get("mergeOptions"):
        lines.extend(["", "### Merge options (choose per repository policy)", ""])
        for option in item["mergeOptions"]:
            lines.append(
                f"- **{_clean_text(option['label'])}:** {_clean_text(option['description'])}"
            )

    cleanup = item.get("cleanup") or {}
    lines.extend(
        ["", "### Post-merge cleanup (manual, requires confirmation)", ""]
    )
    if cleanup.get("commands"):
        for command in cleanup["commands"]:
            lines.extend([_fenced_block(command, "bash"), ""])
    else:
        lines.extend(["No cleanup commands are suggested for this session.", ""])
    for note in cleanup.get("notes") or []:
        lines.append(f"- {_clean_text(note)}")

    recovery = item.get("recovery")
    if recovery:
        lines.extend(["", "### Recovery notes", ""])
        if recovery.get("summary"):
            lines.append(f"- {_clean_text(recovery['summary'])}")
        for note in recovery.get("doNotRun") or []:
            lines.append(f"- {_clean_text(note)}")
    return lines


def render_landing_markdown(report: Mapping[str, Any]) -> str:
    sessions = list(report.get("sessions") or [])
    lines: list[str] = [
        "# Sinan landing plan",
        "",
        "> Read-only plan. No command in this document was executed: Sinan did not push,",
        "> create a pull request, merge, discard changes, check out branches, commit,",
        "> delete branches, remove worktrees, or write to the node store. Review every",
        "> command before running it.",
        "",
        f"- Tool: `{TOOL_NAME}`",
        f"- Sessions: {report.get('sessionsTotal', len(sessions))}"
        + (
            f" (showing {len(sessions)})"
            if report.get("sessionsTruncated")
            else ""
        ),
        f"- Limits per session: {MAX_COMMITS} commits, {MAX_CHANGED_FILES} changed "
        f"files, {MAX_TASKS} tasks, {MAX_RESCUE_BRANCHES} rescue branches, "
        f"{MAX_DIRTY_FILES} uncommitted paths.",
    ]
    if not sessions:
        lines.extend(["", "No development sessions recorded."])
        return "\n".join(lines).rstrip() + "\n"
    for item in sessions:
        lines.extend(["", "---", ""])
        lines.extend(_render_session_markdown(item))
    return "\n".join(lines).rstrip() + "\n"
