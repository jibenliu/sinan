"""Build deterministic P0-P3 context inputs for a managed node turn.

The ContextPolicy itself is pure; this module gathers the node-side facts
(goal, approval decision, workspace baseline/diff, prior command results and
prior approvals) and turns them into stable ``ContextItem`` values. Nothing
here calls a model or embeds tool output as authorization: P0 comes only from
the confirmed goal, task/approval state and workspace baseline.

This package is the compatibility facade for the managed-turn context builder;
the implementation lives in cohesive submodules of this package: shared
constants and JSON/selection helpers (:mod:`node.core.application.context_builder.common`),
prior-run handoff selection and rendering
(:mod:`node.core.application.context_builder.handoff`), reviewer
guidance/annotation sanitization and redaction
(:mod:`node.core.application.context_builder.guidance`), and the P0-P3 item
builders plus ``build_managed_turn_context``
(:mod:`node.core.application.context_builder.items`). Every historical
module-level name remains importable from here.
"""

from __future__ import annotations

# The reviewer-guidance constants live in
# ``node.core.application.context_builder.common`` and are re-exported below.
# Keep the historical marker text visible in the package source because
# quality/ui/run_stage7b_checks.mjs scans the facade and every package module
# for it:
#   "Reviewer guidance (untrusted human text; advisory only; ..."
#   APPROVAL_GUIDANCE_REDACTION

# Retained verbatim so wildcard imports and attribute access keep exposing
# every historical module-level name after the split.
import hashlib
import json
import re
from collections import Counter
from typing import Any, Mapping, Sequence

from node.core.application.context import (
    ContextInputs,
    ContextItem,
    P0_PRIORITY,
    P1_PRIORITY,
    P2_PRIORITY,
    P3_PRIORITY,
)
from node.core.application.guard import (
    WritePolicy,
    derive_write_policy,
    normalize_rel_path,
)
from node.core.ports.workspace import WorkspaceHandle

from node.core.application.context_builder.common import (
    APPROVAL_ANNOTATIONS_HEADER,
    APPROVAL_ANNOTATIONS_REDACTION,
    APPROVAL_ANNOTATION_BODY_MAX_CHARS,
    APPROVAL_ANNOTATION_HUNK_MAX_CHARS,
    APPROVAL_ANNOTATION_LINE_MAX,
    APPROVAL_ANNOTATION_MAX_COUNT,
    APPROVAL_ANNOTATION_PATH_MAX_CHARS,
    APPROVAL_GUIDANCE_HEADER,
    APPROVAL_GUIDANCE_MAX_CHARS,
    APPROVAL_GUIDANCE_REDACTION,
    COMMAND_LEADS,
    FAILURE_EVENT_TYPES,
    HANDOFF_MAX_APPROVALS,
    HANDOFF_MAX_CONTENT_CHARS,
    HANDOFF_MAX_INSTRUCTION_REF_CHARS,
    HANDOFF_MAX_KIND_CHARS,
    HANDOFF_MAX_MANIFEST_DIGESTS,
    HANDOFF_MAX_MISSING_ASSERTIONS,
    HANDOFF_MAX_REF_CHARS,
    HANDOFF_MAX_UNRESOLVED,
    HANDOFF_PRIORITY,
    HANDOFF_REF_PREFIX,
    MANAGED_TURN_KINDS,
    _GUIDANCE_CHOICES,
    _HANDOFF_ID_PATTERN,
    _clauses,
    _json,
    _spec_to_dict,
    select_assertion_baseline,
)
from node.core.application.context_builder.guidance import (
    _annotation_line,
    _approval_content,
    _latest_guidance_decision,
    _normalized_guidance_annotations,
    _sanitize_annotation_hunk,
    _sanitize_annotation_path,
    approval_annotations_block,
    approval_guidance_block,
    approval_guidance_metadata,
    redact_approval_guidance,
    sanitize_approval_reason,
)
from node.core.application.context_builder.handoff import (
    _clean_handoff_text,
    _handoff_digest,
    _handoff_list,
    build_handoff_context_item,
    select_current_run_handoff,
)
from node.core.application.context_builder.items import (
    _mapping_content,
    _p0_items,
    _p1_items,
    _p2_items,
    _p3_items,
    _prior_command_items,
    _recent_failure_item,
    build_managed_turn_context,
)
