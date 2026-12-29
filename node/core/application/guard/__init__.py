"""Execution-time hard boundary for managed Codex/Claude write turns.

The guard is a defence-in-depth boundary around the isolated working copy:

1. Derive a default-deny write policy from the goal's allow/deny ``path:``
   clauses (deny wins; the allowed paths are the only write scope).
2. Reject explicitly when the harness configuration cannot prove a bounded
   write mode (for example Codex ``danger-full-access`` or Claude
   ``bypassPermissions``) or when no harness guard profile is declared.
3. Before the turn, lock every existing non-allowed file and directory
   read-only with host permissions and make only the allowed scope writable.
4. Snapshot pre-turn digests, modes and mtimes, then verify after the turn
   that only allowed paths changed, protected/denied paths stayed untouched
   and still read-only, and no new path appeared outside the allowed scope.
5. On any violation, quarantine the workspace and return a failure so the
   runtime reports ``REJECTED`` (never ``APPLIED``) with evidence.

Honest limit: this is a same-user host boundary, not a kernel/mount sandbox.
A process that can chmod its own files could temporarily bypass the read-only
bits; mode, mtime and content checks detect that tampering, but they cannot
prevent it. Codex's own workspace sandbox is additionally requested via
``workspace-write``; Claude's boundary relies on ``acceptEdits`` plus these
host permissions. Writes outside the isolated working copy are not covered by
this guard.

The implementation is split across cohesive submodules of this package and
every historical module-level name is re-exported from here:

- :mod:`node.core.application.guard.common`: shared constants, exceptions and
  path helpers.
- :mod:`node.core.application.guard.policy`: ``PathRule``/``WritePolicy`` and
  policy derivation.
- :mod:`node.core.application.guard.profile`: harness guard profile coercion
  and validation.
- :mod:`node.core.application.guard.session`: ``GuardSession``/``GuardOutcome``
  data models.
- :mod:`node.core.application.guard.execution`: ``ExecutionGuard``
  pre/post-turn checks.
"""

from __future__ import annotations

# Retained verbatim so wildcard imports and attribute access keep exposing
# every historical module-level name after the split.
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from node.core.application.guard.common import (
    ALLOWED_ALLOW_PHASES,
    ALLOWED_SUBJECTS,
    READ_ACTIONS,
    UNSAFE_WRITE_MODES,
    WRITE_ACTIONS,
    ExecutionGuardError,
    GuardPolicyError,
    GuardUnsupportedError,
    _extract_object_path,
    _normalize_rel_path,
    normalize_rel_path,
)
from node.core.application.guard.execution import (
    ExecutionGuard,
    _chmod,
    _mode,
)
from node.core.application.guard.policy import (
    PathRule,
    WritePolicy,
    _clause_label,
    _is_dir_rule,
    _normalized_action,
    _path_allowed,
    derive_write_policy,
)
from node.core.application.guard.profile import (
    coerce_guard_profile,
    harness_guard_profile,
    validate_guard_profile,
)
from node.core.application.guard.session import GuardOutcome, GuardSession
from node.core.ports.harness import HarnessGuardProfile
from node.core.ports.workspace import WorkspaceHandle
