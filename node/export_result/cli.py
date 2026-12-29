"""Argument parser and CLI entry point for accepted-result export."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from node.adapters.sync.http import resolve_node_token
from node.core.ports.workspace import (
    TAKEOVER_BUNDLE_MAX_BYTES,
    TAKEOVER_BUNDLE_MAX_FILES,
    TAKEOVER_BUNDLE_MAX_UNCOMPRESSED_BYTES,
)
from node.export_result.common import ExportError
from node.export_result.run import export_accepted_result
from node.workspace.local import WorkspaceError


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m node.export_result",
        description=(
            "Export an accepted (DONE) task workspace as a read-only snapshot: "
            "workspace bundle + changes + applyable result.patch + README/manifest. "
            "Not a merge/release/writeback; node-local CLI only."
        ),
    )
    parser.add_argument("--task", required=True, help="DONE task id (coordinator authority)")
    parser.add_argument("--run", default=None, help="accepted run id (default: task current run / unique mapping)")
    parser.add_argument("--store", default=".agentconsistency/node.sqlite3", help="node SQLite store path (opened read-only)")
    parser.add_argument("--workspace-root", default=".agentconsistency/workspaces", help="node workspace root")
    parser.add_argument("--out", required=True, help="new/safe output directory (refuses source/workspace overlap)")
    parser.add_argument("--source", required=True, help="clean baseline source repo matching the workspace baseline manifest")
    parser.add_argument("--coordinator", required=True, help="coordinator URL for the read-only DONE task-state GET")
    parser.add_argument("--node-id", default="N3", help="node id for the read-only task GET")
    parser.add_argument("--node-token", default=None, help="node token (prefer env/file; never printed)")
    parser.add_argument("--node-token-file", default=None, help="file containing node token")
    parser.add_argument("--overwrite", action="store_true", help="allow replacing a prior export at --out")
    parser.add_argument("--json", action="store_true", help="print the JSON manifest/summary")
    parser.add_argument("--max-bundle-bytes", type=int, default=TAKEOVER_BUNDLE_MAX_BYTES)
    parser.add_argument("--max-bundle-files", type=int, default=TAKEOVER_BUNDLE_MAX_FILES)
    parser.add_argument("--max-bundle-uncompressed-bytes", type=int, default=TAKEOVER_BUNDLE_MAX_UNCOMPRESSED_BYTES)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    try:
        node_token = resolve_node_token(args.node_token, token_file=args.node_token_file)
        summary = export_accepted_result(
            task_id=args.task,
            run_id=args.run,
            store_path=Path(args.store),
            workspace_root=Path(args.workspace_root),
            out_path=Path(args.out),
            source_path=Path(args.source),
            coordinator=args.coordinator,
            node_id=args.node_id,
            node_token=node_token,
            overwrite=args.overwrite,
            max_bundle_bytes=args.max_bundle_bytes,
            max_bundle_files=args.max_bundle_files,
            max_bundle_uncompressed_bytes=args.max_bundle_uncompressed_bytes,
        )
    except (ExportError, WorkspaceError, ValueError) as error:
        if args.json:
            print(json.dumps({"ok": False, "error": str(error)}, indent=2, sort_keys=True))
        else:
            print(f"error: {error}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False))
    else:
        print(f"exported accepted result: {summary['task']['taskId']} run {summary['run']['runId']}")
        print(f"  workspace: {summary['workspace']['workspaceId']} ({summary['workspace']['workspaceRev']})")
        print(f"  changes: added {summary['counts']['added']}, modified {summary['counts']['modified']}, deleted {summary['counts']['deleted']}")
        print(f"  out: {summary['outDir']}")
        for name, info in summary["files"].items():
            print(f"  {name}: {info['sha256']}")
        print("  NOTE: export only — not merge/release/writeback; apply result.patch yourself.")
    return 0
