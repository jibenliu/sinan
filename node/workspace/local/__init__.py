"""Local isolated-copy workspace manager package and public facade.

The implementation is split into cohesive submodules of this package:

* :mod:`node.workspace.local.errors` - workspace exception hierarchy;
* :mod:`node.workspace.local.common` - timestamps, digests, tar helpers,
  path/baseline validation and bundle limits;
* :mod:`node.workspace.local.archive` - deterministic takeover bundle
  archive encoding, decoding and validation;
* :mod:`node.workspace.local.bundle` - bundle import/export operations;
* :mod:`node.workspace.local.manager` - workspace lifecycle operations and
  state helpers.

This package preserves the historical import surface: ``LocalWorkspaceManager``
and every module-level name, including private helpers used or monkeypatched
by existing tooling (``_now``, ``uuid``, ``_safe_bundle_member_path``,
``_canonical_json``, ``_digest``, bundle constants), remain importable from
``node.workspace.local``.
"""

from __future__ import annotations

# Historical module-level imports re-exported for compatibility. Workspace
# creation resolves ``_now`` and ``uuid`` through this facade at call time, so
# monkeypatching ``node.workspace.local._now`` or
# ``node.workspace.local.uuid`` keeps working.
import base64
import binascii
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import stat
import tarfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from node.core.ports.workspace import (
    TAKEOVER_BUNDLE_FORMAT,
    TAKEOVER_BUNDLE_MAX_BYTES,
    TAKEOVER_BUNDLE_MAX_FILES,
    TAKEOVER_BUNDLE_MAX_UNCOMPRESSED_BYTES,
    WorkspaceHandle,
)
from node.workspace.local.bundle import LocalWorkspaceBundleMixin
from node.workspace.local.archive import (
    _BUNDLE_BASELINE_NAME,
    _BUNDLE_DIRECTORY_MULTIPLIER,
    _BUNDLE_METADATA_NAME,
    _BUNDLE_WORK_PREFIX,
    _MAX_BUNDLE_METADATA_BYTES,
)
from node.workspace.local.common import (
    _add_tar_dir,
    _add_tar_file,
    _bundle_limit,
    _canonical_json,
    _digest,
    _now,
    _safe_bundle_member_path,
    _sha256_bytes,
    _sha256_file,
    _validate_baseline_value,
)
from node.workspace.local.errors import (
    WorkspaceBundleError,
    WorkspaceError,
    WorkspaceModifiedAfterSeal,
    WorkspaceNotFound,
    WorkspaceQuarantined,
)
from node.workspace.local.manager import LocalWorkspaceLifecycleMixin
from node.workspace.manifest import (
    ManifestError,
    digest_value,
    manifest_tree,
    sha256_file,
    write_baseline_and_meta,
    write_json_atomic,
)


class LocalWorkspaceManager(LocalWorkspaceLifecycleMixin, LocalWorkspaceBundleMixin):
    """Create isolated working copies without writing the source repository.

    Phase-1 guarantees:
      * the source repository is only read;
      * the working copy is a separate directory;
      * symlinks in the source are rejected rather than followed by default;
        an explicitly configured ``symlink_policy="skip"`` omits them instead;
      * workspace revisions separate baseline W0 from a candidate W1;
      * sealed candidates are detected if their content changes;
      * quarantine is recorded without deleting evidence.
    """
