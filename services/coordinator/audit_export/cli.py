"""Command-line parser, validation, replay/export tooling and entry point.

Implements ``python -m services.coordinator.audit_export`` flag parsing,
legacy and Stage 21A tooling validation, replay/export execution and the
operator-facing exit-code mapping (0 success, 2 config/export error, 3 push
failure).
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

from .bundle import compute_bundle_digest, export_audit_bundle
from .codec import _same_path, _write_text, encode_bundle
from .common import (
    DEFAULT_PUSH_OVERLAP_SECONDS,
    DEFAULT_PUSH_RETRY_BASE_MS,
    DEFAULT_PUSH_RETRY_MAX_MS,
    MAX_PUSH_OVERLAP_SECONDS,
    MAX_PUSH_RETRY_WINDOW_MS,
    PUSH_DLQ_SCHEMA,
    PUSH_FAILURE_EXIT,
    PUSH_STATE_SCHEMA,
    AuditPushError,
    AuditPushSettings,
    AuditToolError,
    _normalize_task_ids,
    format_datetime,
    normalize_datetime,
)
from .push import (
    AuditPushPolicy,
    _acquire_push_state_lock,
    _load_dlq,
    _load_push_state,
    _mark_dlq_delivered,
    _push_summary,
    _release_push_state_lock,
    _resolve_push_policy,
    _write_private_json,
    _write_push_state,
    _write_push_summary,
    deliver_audit_payload,
    push_export_text,
    push_target_hash,
    resolve_push_settings,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m services.coordinator.audit_export",
        description=(
            "Read-only export of coordinator task/goal/approval/command/"
            "event/context-manifest audit data to JSON or JSONL, with an "
            "optional signed SIEM/archive webhook push."
        ),
    )
    parser.add_argument(
        "--db",
        required=False,
        help=(
            "Path to the coordinator SQLite database (opened read-only; "
            "required except for --replay-dlq, which does not read the DB)."
        ),
    )
    parser.add_argument(
        "--task",
        action="append",
        default=None,
        metavar="TASK_ID",
        help=(
            "Export one task; repeat or comma-separate for multiple tasks. "
            "Omit to export all tasks."
        ),
    )
    parser.add_argument(
        "--since",
        help="Inclusive lower ISO-8601 UTC bound for record timestamps.",
    )
    parser.add_argument(
        "--until",
        help="Inclusive upper ISO-8601 UTC bound for record timestamps.",
    )
    parser.add_argument(
        "--out",
        help="Output file path (default: stdout; '-' also means stdout).",
    )
    parser.add_argument(
        "--format",
        choices=("json", "jsonl"),
        default="json",
        help="Output format (default: json).",
    )
    parser.add_argument(
        "--push-url",
        default=None,
        metavar="URL",
        help=(
            "SIEM/archive webhook URL; enables a signed POST after export "
            "(env fallback: AC_AUDIT_PUSH_URL; an explicit empty value "
            "disables push). Treated as a secret: never printed/logged."
        ),
    )
    parser.add_argument(
        "--push-secret",
        default=None,
        metavar="SECRET",
        help=(
            "HMAC-SHA256 push signing secret required when --push-url is set "
            "(env fallback: AC_AUDIT_PUSH_SECRET). Never printed/logged."
        ),
    )
    parser.add_argument(
        "--push-timeout",
        default=None,
        metavar="SECONDS",
        help=(
            "Push timeout in seconds, 1..120 (default: 10). Ignored when no "
            "push URL is configured."
        ),
    )
    parser.add_argument(
        "--state-file",
        default=None,
        metavar="PATH",
        help=(
            "Optional durable push checkpoint JSON (mode 600, atomic, "
            "locked, keyed by target URL sha256). Requires a push URL. "
            "Failure never advances state; corrupt/unreadable state exits 3."
        ),
    )
    parser.add_argument(
        "--auto-window",
        action="store_true",
        help=(
            "With --state-file: after a successful window, use "
            "since=lastSuccessUntil-overlap and until=now; first run uses "
            "explicit --since/--until (legacy semantics)."
        ),
    )
    parser.add_argument(
        "--overlap-seconds",
        type=int,
        default=None,
        metavar="SECONDS",
        help=(
            "Overlap subtracted from lastSuccessUntil in --auto-window mode "
            f"(default: {DEFAULT_PUSH_OVERLAP_SECONDS}; 0..{MAX_PUSH_OVERLAP_SECONDS})."
        ),
    )
    parser.add_argument(
        "--max-attempts",
        type=int,
        default=None,
        metavar="N",
        help=(
            "Delivery attempts per run for retryable failures (429/5xx/"
            "timeout/network), 1..10 (default: 1 = legacy single attempt)."
        ),
    )
    parser.add_argument(
        "--retry-base-ms",
        type=int,
        default=None,
        metavar="MS",
        help=(
            "Base capped-exponential retry delay in ms (default: "
            f"{DEFAULT_PUSH_RETRY_BASE_MS}; 0..{MAX_PUSH_RETRY_WINDOW_MS})."
        ),
    )
    parser.add_argument(
        "--retry-max-ms",
        type=int,
        default=None,
        metavar="MS",
        help=(
            "Maximum retry delay in ms, including Retry-After capping "
            f"(default: {DEFAULT_PUSH_RETRY_MAX_MS}; 0..{MAX_PUSH_RETRY_WINDOW_MS})."
        ),
    )
    parser.add_argument(
        "--dlq",
        default=None,
        metavar="PATH",
        help=(
            "On terminal delivery failure write a mode-600 DLQ JSON with the "
            "exact payload bytes + bounded metadata (sensitive like --out)."
        ),
    )
    parser.add_argument(
        "--replay-dlq",
        default=None,
        metavar="PATH",
        help=(
            "Replay a DLQ file's exact payload to --push-url (same target "
            "hash required); success exits 0 and marks delivered, failure 3."
        ),
    )
    parser.add_argument(
        "--summary-json",
        default=None,
        metavar="PATH",
        help=(
            "Write a bounded mode-600 delivery summary JSON (attempts/status/"
            "digest/nextAttemptAt/dlq/statePath; no secret/URL/body)."
        ),
    )
    full_group = parser.add_mutually_exclusive_group()
    full_group.add_argument(
        "--include-full-manifests",
        "--full-manifests",
        "--include-manifests",
        dest="include_full_manifests",
        action="store_true",
        help="Include the full stored ContextManifest JSON (default).",
    )
    full_group.add_argument(
        "--exclude-full-manifests",
        "--no-full-manifests",
        "--exclude-manifests",
        dest="include_full_manifests",
        action="store_false",
        help="Export manifest summaries only (no full manifest payload).",
    )
    parser.set_defaults(include_full_manifests=True)
    prompt_group = parser.add_mutually_exclusive_group()
    prompt_group.add_argument(
        "--include-prompts",
        "--prompts",
        dest="include_prompts",
        action="store_true",
        help=(
            "Record prompt inclusion policy. Phase-1 coordinator stores no "
            "prompt bodies, so no prompt text is available to export."
        ),
    )
    prompt_group.add_argument(
        "--exclude-prompts",
        "--no-prompts",
        dest="include_prompts",
        action="store_false",
        help="Exclude prompt handling (default; no prompt bodies are stored).",
    )
    parser.set_defaults(include_prompts=False)
    return parser


def _validate_push_tooling_args(
    args: argparse.Namespace,
    push_settings: AuditPushSettings | None,
) -> AuditPushPolicy:
    """Validate Stage 21A flag combinations/paths before touching anything."""
    policy = _resolve_push_policy(
        max_attempts=args.max_attempts,
        retry_base_ms=args.retry_base_ms,
        retry_max_ms=args.retry_max_ms,
    )
    if args.replay_dlq is not None:
        if (
            args.state_file is not None
            or args.auto_window
            or args.overlap_seconds is not None
            or args.dlq is not None
        ):
            raise AuditToolError(
                "--replay-dlq cannot be combined with --state-file, "
                "--auto-window, --overlap-seconds or --dlq"
            )
        if push_settings is None:
            raise AuditToolError("push URL is required for --replay-dlq")
        if args.summary_json is not None:
            if args.db is not None and _same_path(args.summary_json, args.db):
                raise AuditToolError(
                    "summary path must not overwrite the database file"
                )
            if _same_path(args.summary_json, args.replay_dlq):
                raise AuditToolError(
                    "summary path must not overwrite the DLQ file"
                )
        return policy

    if push_settings is None:
        raise AuditToolError("audit push tooling options require a push URL")
    if args.auto_window and args.state_file is None:
        raise AuditToolError("--auto-window requires --state-file")
    if args.overlap_seconds is not None and not args.auto_window:
        raise AuditToolError("--overlap-seconds requires --auto-window")
    if args.auto_window:
        overlap = (
            DEFAULT_PUSH_OVERLAP_SECONDS
            if args.overlap_seconds is None
            else args.overlap_seconds
        )
        if not 0 <= overlap <= MAX_PUSH_OVERLAP_SECONDS:
            raise AuditToolError(
                "overlap seconds must be between 0 and "
                f"{MAX_PUSH_OVERLAP_SECONDS}"
            )
    named_paths: list[tuple[str, str | os.PathLike[str]]] = []
    if args.state_file is not None:
        named_paths.append(("state path", args.state_file))
        named_paths.append(
            (
                "state lock path",
                os.fspath(args.state_file) + ".lock",
            )
        )
    if args.dlq is not None:
        named_paths.append(("DLQ path", args.dlq))
    if args.summary_json is not None:
        named_paths.append(("summary path", args.summary_json))
    for label, path in named_paths:
        if args.db is not None and _same_path(path, args.db):
            raise AuditToolError(
                f"{label} must not overwrite the database file"
            )
        if (
            args.out is not None
            and os.fspath(args.out) != "-"
            and _same_path(path, args.out)
        ):
            raise AuditToolError(
                f"{label} must not overwrite the output file"
            )
    for index, (label, path) in enumerate(named_paths):
        for other_label, other_path in named_paths[index + 1 :]:
            if _same_path(path, other_path):
                raise AuditToolError(
                    f"{label} must not equal {other_label}"
                )
    return policy


def _run_replay_cli(
    args: argparse.Namespace,
    push_settings: AuditPushSettings,
    policy: AuditPushPolicy,
) -> int:
    target_hash = push_target_hash(push_settings.url)
    dlq = _load_dlq(args.replay_dlq)
    if dlq.get("targetHash") != target_hash:
        raise AuditPushError(
            "DLQ target does not match the configured push target"
        )
    payload = dlq["payloadText"].encode("utf-8")
    now = datetime.now(timezone.utc).replace(microsecond=0)
    now_text = format_datetime(now)
    attempts: list[dict[str, Any]] = []
    try:
        status, attempts = deliver_audit_payload(
            payload,
            bundle_digest=dlq["bundleDigest"],
            task_count=dlq["taskCount"],
            fmt=dlq["format"],
            settings=push_settings,
            policy=policy,
            seed=dlq["bundleDigest"],
        )
    except AuditPushError as error:
        attempts = error.attempts or attempts
        last_error = str(error)
        summary = _push_summary(
            outcome="replay_failed",
            target_hash=target_hash,
            bundle_digest=dlq["bundleDigest"],
            fmt=dlq["format"],
            task_count=dlq["taskCount"],
            attempts=attempts,
            status=error.status,
            last_error=last_error,
            dlq_path=args.replay_dlq,
            state_path=None,
            now=now,
        )
        if not _write_push_summary(args.summary_json, summary):
            print(
                "audit push failed: push summary file could not be written",
                file=sys.stderr,
            )
        print(f"audit push failed: {last_error}", file=sys.stderr)
        return PUSH_FAILURE_EXIT
    marked = True
    try:
        _mark_dlq_delivered(
            args.replay_dlq,
            dlq,
            status=status,
            attempts=attempts,
            when=now_text,
        )
    except AuditPushError:
        marked = False
        print(
            "warning: replay delivered but DLQ could not be marked delivered",
            file=sys.stderr,
        )
    summary = _push_summary(
        outcome="replayed",
        target_hash=target_hash,
        bundle_digest=dlq["bundleDigest"],
        fmt=dlq["format"],
        task_count=dlq["taskCount"],
        attempts=attempts,
        status=status,
        last_error=None,
        dlq_path=args.replay_dlq,
        state_path=None,
        now=now,
    )
    summary["dlqMarkedDelivered"] = marked
    if not _write_push_summary(args.summary_json, summary):
        print(
            "audit push failed: push summary file could not be written",
            file=sys.stderr,
        )
        return PUSH_FAILURE_EXIT
    print(
        f"replayed audit DLQ: digest={dlq['bundleDigest']} "
        f"status={status} attempts={len(attempts)}",
        file=sys.stderr,
    )
    return 0


def _run_tooling_export_cli(
    args: argparse.Namespace,
    push_settings: AuditPushSettings,
    policy: AuditPushPolicy,
) -> int:
    state_path = args.state_file
    target_hash = push_target_hash(push_settings.url)
    lock_path: Path | None = None
    try:
        state: dict[str, Any] | None = None
        if state_path is not None:
            lock_path = _acquire_push_state_lock(state_path)
            state = _load_push_state(state_path, target_hash)
        now = datetime.now(timezone.utc).replace(microsecond=0)
        now_text = format_datetime(now)
        entry = (
            state["targets"].get(target_hash)
            if state is not None
            else None
        )
        overlap = (
            DEFAULT_PUSH_OVERLAP_SECONDS
            if args.overlap_seconds is None
            else args.overlap_seconds
        )
        if state_path is not None and args.auto_window and entry is not None:
            last_until = normalize_datetime(
                entry["lastSuccessUntil"],
                name="state lastSuccessUntil",
            )
            effective_since = format_datetime(
                last_until - timedelta(seconds=overlap)
            )
            effective_until = now_text
        else:
            effective_since = args.since
            effective_until = args.until
        if (
            args.out is not None
            and os.fspath(args.out) != "-"
            and _same_path(args.out, args.db)
        ):
            raise AuditToolError(
                "output path must not overwrite the database file"
            )
        task_names = (
            _normalize_task_ids(args.task) if args.task else None
        )
        bundle = export_audit_bundle(
            args.db,
            task_ids=task_names,
            since=effective_since,
            until=effective_until,
            include_full_manifests=args.include_full_manifests,
            include_prompts=args.include_prompts,
        )
        text = encode_bundle(bundle, fmt=args.format)
        _write_text(text, args.out)
        digest = bundle.get("bundleDigest")
        if not isinstance(digest, str) or not digest.startswith("sha256:"):
            digest = compute_bundle_digest(bundle)
        task_count = len(bundle["tasks"])
        payload = text.encode("utf-8")
        status: int | None = None
        attempts: list[dict[str, Any]] = []
        try:
            status, attempts = deliver_audit_payload(
                payload,
                bundle_digest=digest,
                task_count=task_count,
                fmt=args.format,
                settings=push_settings,
                policy=policy,
                seed=digest,
            )
            outcome = "delivered"
            last_error: str | None = None
        except AuditPushError as error:
            attempts = error.attempts or []
            outcome = "failed"
            last_error = str(error)
            status = error.status
        summary = _push_summary(
            outcome=outcome,
            target_hash=target_hash,
            bundle_digest=digest,
            fmt=args.format,
            task_count=task_count,
            attempts=attempts,
            status=status,
            last_error=last_error,
            dlq_path=None,
            state_path=state_path,
            now=now,
        )
        if outcome == "delivered":
            if state_path is not None:
                try:
                    if effective_until is not None:
                        until_dt = normalize_datetime(
                            effective_until, name="until"
                        )
                    else:
                        until_dt = now
                except AuditToolError:
                    until_dt = now
                manifest = bundle.get("manifest")
                generated_at = (
                    manifest.get("generatedAt")
                    if isinstance(manifest, dict)
                    else None
                )
                if not isinstance(generated_at, str) or not generated_at:
                    generated_at = now_text
                targets = dict(
                    state.get("targets", {})
                    if state is not None
                    else {}
                )
                targets[target_hash] = {
                    "targetHash": target_hash,
                    "lastSuccessUntil": format_datetime(until_dt),
                    "bundleDigest": digest,
                    "generatedAt": generated_at,
                    "attempts": len(attempts),
                    "updatedAt": now_text,
                }
                try:
                    _write_push_state(
                        state_path,
                        {
                            "schema": PUSH_STATE_SCHEMA,
                            "targets": targets,
                        },
                    )
                except AuditPushError as error:
                    outcome = "state_write_failed"
                    last_error = str(error)
                    summary["outcome"] = outcome
                    summary["lastError"] = last_error
                    if not _write_push_summary(
                        args.summary_json, summary
                    ):
                        print(
                            "audit push failed: push summary file could "
                            "not be written",
                            file=sys.stderr,
                        )
                    print(
                        f"audit push failed: {last_error}",
                        file=sys.stderr,
                    )
                    return PUSH_FAILURE_EXIT
            if not _write_push_summary(args.summary_json, summary):
                print(
                    "audit push failed: push summary file could not be "
                    "written",
                    file=sys.stderr,
                )
                return PUSH_FAILURE_EXIT
            print(
                "pushed audit bundle: "
                f"digest={digest} tasks={task_count} status={status}",
                file=sys.stderr,
            )
            return 0

        dlq_written: str | None = None
        if args.dlq is not None:
            dlq = {
                "schema": PUSH_DLQ_SCHEMA,
                "createdAt": now_text,
                "targetHash": target_hash,
                "bundleDigest": digest,
                "format": args.format,
                "taskCount": task_count,
                "attempts": len(attempts),
                "status": status,
                "lastError": last_error,
                "payloadEncoding": "utf-8",
                "payloadBytes": len(payload),
                "payloadSha256": (
                    "sha256:" + hashlib.sha256(payload).hexdigest()
                ),
                "payloadText": text,
                "attemptDetails": attempts,
            }
            try:
                _write_private_json(args.dlq, dlq, label="DLQ file")
                dlq_written = os.fspath(args.dlq)
            except AuditPushError:
                dlq_written = None
                print(
                    "audit push failed: DLQ file could not be written",
                    file=sys.stderr,
                )
        summary["dlq"] = dlq_written
        if not _write_push_summary(args.summary_json, summary):
            print(
                "audit push failed: push summary file could not be written",
                file=sys.stderr,
            )
        print(f"audit push failed: {last_error}", file=sys.stderr)
        return PUSH_FAILURE_EXIT
    finally:
        _release_push_state_lock(lock_path)


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.db is None and args.replay_dlq is None:
        parser.error("the following arguments are required: --db")
    try:
        push_settings = resolve_push_settings(
            url=args.push_url,
            secret=args.push_secret,
            timeout=args.push_timeout,
        )
        new_flags = (
            args.state_file is not None
            or args.auto_window
            or args.overlap_seconds is not None
            or args.max_attempts is not None
            or args.retry_base_ms is not None
            or args.retry_max_ms is not None
            or args.dlq is not None
            or args.replay_dlq is not None
            or args.summary_json is not None
        )
        if not new_flags:
            # Legacy path: byte-identical output, files and exit codes.
            if (
                args.out is not None
                and os.fspath(args.out) != "-"
                and _same_path(args.out, args.db)
            ):
                raise AuditToolError(
                    "output path must not overwrite the database file"
                )
            task_names = (
                _normalize_task_ids(args.task) if args.task else None
            )
            bundle = export_audit_bundle(
                args.db,
                task_ids=task_names,
                since=args.since,
                until=args.until,
                include_full_manifests=args.include_full_manifests,
                include_prompts=args.include_prompts,
            )
            text = encode_bundle(bundle, fmt=args.format)
            _write_text(text, args.out)
            if push_settings is not None:
                digest = bundle.get("bundleDigest")
                if not isinstance(digest, str) or not digest.startswith(
                    "sha256:"
                ):
                    digest = compute_bundle_digest(bundle)
                task_count = len(bundle["tasks"])
                try:
                    status = push_export_text(
                        text,
                        bundle=bundle,
                        fmt=args.format,
                        settings=push_settings,
                    )
                except AuditPushError as error:
                    print(
                        f"audit push failed: {error}",
                        file=sys.stderr,
                    )
                    return PUSH_FAILURE_EXIT
                print(
                    "pushed audit bundle: "
                    f"digest={digest} tasks={task_count} status={status}",
                    file=sys.stderr,
                )
            return 0
        policy = _validate_push_tooling_args(args, push_settings)
        if args.replay_dlq is not None:
            assert push_settings is not None
            return _run_replay_cli(args, push_settings, policy)
        assert push_settings is not None
        return _run_tooling_export_cli(args, push_settings, policy)
    except AuditPushError as error:
        print(f"audit push failed: {error}", file=sys.stderr)
        return PUSH_FAILURE_EXIT
    except AuditToolError as error:
        print(f"audit export failed: {error}", file=sys.stderr)
        return 2
