"""Accepted-Result Export v0 — node-local, read-only export for DONE tasks.

`python -m node.export_result` exports the accepted workspace snapshot of a
DONE task to an out directory:

    workspace.tar.gz   bounded, deterministic bundle (bundle.json/baseline.json/work)
    changes.json       added/modified/deleted file manifest with sha256
    result.patch       applyable unified diff against the operator's baseline --source
    README.md          task/run/approval ids, hashes, apply/verify steps, limits
    manifest.json      deterministic manifest of the export

Read-only: the node SQLite store is opened with ``mode=ro``; workspace and
source trees are only read. Only the new ``--out`` directory is written.
The DONE gate is authoritative: task phase comes from a **read-only** node-scoped
coordinator GET /v1/tasks/{id}; the local node store has no task-phase mirror.

This is an export of an accepted snapshot, not a merge/release/writeback. It
does not commit, push, merge, release, or modify the coordinator, source repo
or workspace. ``--source`` must match the workspace baseline manifest exactly;
non-DONE/quarantined/ambiguous workspaces fail closed. No new dependencies
(stdlib only; git is needed later to apply the emitted patch).

The export implementation lives in the cohesive :mod:`node.export_result`
package:

* :mod:`node.export_result.common`: constants, ``ExportError``,
  digest/JSON/path and checked-read helpers.
* :mod:`node.export_result.workspace`: node workspace mapping/selection and
  read-only coordinator task-state fetch/gate validation.
* :mod:`node.export_result.patch`: text unified-diff patch and changes-document
  builders.
* :mod:`node.export_result.docs`: approval summary, README and manifest
  document builders.
* :mod:`node.export_result.run`: ``--out`` guard and
  ``export_accepted_result`` orchestration.
* :mod:`node.export_result.cli`: argparse parser and the
  ``python -m node.export_result`` entry point (``__main__.py``).

This package is the compatibility facade: every historical module-level name
remains importable from ``node.export_result``.
"""

from __future__ import annotations

# Retained verbatim so wildcard imports and attribute access keep exposing
# every historical module-level name after the split.
import argparse
import difflib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import quote

from node.adapters.sync.http import CoordinatorHttpClient, resolve_node_token
from node.core.ports.workspace import (
    TAKEOVER_BUNDLE_MAX_BYTES,
    TAKEOVER_BUNDLE_MAX_FILES,
    TAKEOVER_BUNDLE_MAX_UNCOMPRESSED_BYTES,
    WorkspaceHandle,
)
from node.export_result.cli import build_parser, main
from node.export_result.common import (
    CHANGES_KIND,
    EXPORT_FILES,
    EXPORT_KIND,
    EXPORT_SCHEMA_VERSION,
    PATCH_LIMIT_NOTE,
    PATCH_PATH_RE,
    ExportError,
    _hex_sha,
    _json_bytes,
    _read_file_checked,
    _read_source_as_baseline,
    _safe_relpath,
    _sha256_bytes,
    _sha256_file,
    _within,
)
from node.export_result.docs import (
    _approval_summary,
    _manifest_document,
    _readme_text,
)
from node.export_result.patch import (
    _changes_document,
    _patch_for_file,
    _safe_patch_path,
    _text_lines,
    build_result_patch,
)
from node.export_result.run import _out_guard, export_accepted_result
from node.export_result.workspace import (
    _accepted_workspace,
    _validate_task_gate,
    fetch_task_state,
    load_workspace_mappings,
    select_workspace,
)
from node.verification.candidates import CandidateError, load_for_export
from node.workspace.local import (
    LocalWorkspaceManager,
    WorkspaceError,
)


if __name__ == "__main__":
    sys.exit(main())
