"""Node protocol authentication: token config, route detection and node identity helpers.

Shared-token and per-node token parsing live here, together with the
``X-Node-Id`` / ``X-Node-Token`` route predicates and resource-to-node lookups
used by :class:`services.coordinator.api.CoordinatorApp`.
"""

from __future__ import annotations

import hmac
import json
from collections.abc import Mapping as MappingABC, Sequence as SequenceABC
from typing import Any, Mapping, Sequence

from .helpers import _try_json_object
from ..service import ServiceError


NODE_TOKEN_HEADER = "x-node-token"
NODE_ID_HEADER = "x-node-id"
NODE_TOKENS_ENV = "AC_NODE_TOKENS"
NODE_TOKENS_FILE_ENV = "AC_NODE_TOKENS_FILE"


def _parse_node_tokens(
    *configs: str | Sequence[str] | None,
) -> tuple[str, ...]:
    """Normalize AC_NODE_TOKEN / constructor token config.

    A single string may contain one token or a comma-separated token list;
    sequences are treated as token lists. Tokens are trimmed, empty entries
    ignored and duplicate entries removed. An empty result disables node
    token enforcement (dev/back-compat behavior).
    """
    tokens: list[str] = []
    for config in configs:
        if config is None:
            continue
        if isinstance(config, str):
            candidates: Sequence[str] = config.split(",")
        else:
            candidates = config
        for candidate in candidates:
            if not isinstance(candidate, str):
                raise ValueError("node token entries must be strings")
            token = candidate.strip()
            if "\r" in token or "\n" in token:
                raise ValueError("node tokens must not contain CR or LF")
            if token and token not in tokens:
                tokens.append(token)
    return tuple(tokens)


def _node_token_matches(provided: str, expected: Sequence[str]) -> bool:
    """Constant-time compare of a provided token against all configured ones."""
    provided_bytes = provided.encode("utf-8")
    matched = False
    for token in expected:
        if hmac.compare_digest(provided_bytes, token.encode("utf-8")):
            matched = True
    return matched


def _has_node_id_header(headers: Mapping[str, str]) -> bool:
    node_id = headers.get(NODE_ID_HEADER)
    return isinstance(node_id, str) and bool(node_id.strip())


def _parse_node_token_map_json(
    text: str,
    source: str,
) -> Mapping[str, Any]:
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f"{source} must contain a JSON object") from error
    if not isinstance(parsed, MappingABC):
        raise ValueError(f"{source} must contain a JSON object")
    return parsed


def _read_node_token_map_file(path: str) -> Mapping[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            content = handle.read()
    except (OSError, UnicodeDecodeError) as error:
        raise ValueError(f"node token file cannot be read: {path}") from error
    return _parse_node_token_map_json(content, f"node token file {path}")


def _normalize_node_token_map(
    raw: Mapping[Any, Any],
    *,
    source: str,
) -> dict[str, tuple[str, ...]]:
    """Validate and normalize a nodeId -> token(s) mapping.

    Each node maps to one token string (comma-separated rotation entries are
    accepted for parity with AC_NODE_TOKEN) or a sequence of token strings.
    Empty maps disable per-node mode; malformed entries raise ValueError. A
    token assigned to two different nodes is rejected so one node's token can
    never authenticate another node.
    """
    normalized: dict[str, tuple[str, ...]] = {}
    token_owners: dict[str, str] = {}
    for raw_node_id, raw_value in raw.items():
        if not isinstance(raw_node_id, str):
            raise ValueError(f"{source} node ids must be strings")
        if "\r" in raw_node_id or "\n" in raw_node_id:
            raise ValueError(f"{source} node ids must not contain CR or LF")
        node_id = raw_node_id.strip()
        if not node_id:
            raise ValueError(f"{source} node ids must be non-empty")
        if node_id in normalized:
            raise ValueError(
                f"{source} contains duplicate node id {node_id}"
            )
        if isinstance(raw_value, str):
            candidates: Sequence[Any] = raw_value.split(",")
        elif isinstance(raw_value, SequenceABC) and not isinstance(
            raw_value,
            (bytes, bytearray),
        ):
            candidates = raw_value
        else:
            raise ValueError(
                f"{source} token for node {node_id} must be a string "
                "or string list"
            )
        tokens: list[str] = []
        for candidate in candidates:
            if not isinstance(candidate, str):
                raise ValueError(
                    f"{source} token entries for node {node_id} "
                    "must be strings"
                )
            if "\r" in candidate or "\n" in candidate:
                raise ValueError(f"{source} tokens must not contain CR or LF")
            token = candidate.strip()
            if token and token not in tokens:
                tokens.append(token)
        if not tokens:
            raise ValueError(
                f"{source} node {node_id} must have at least one token"
            )
        for token in tokens:
            owner = token_owners.get(token)
            if owner is not None and owner != node_id:
                raise ValueError(f"{source} tokens must be unique per node")
            token_owners[token] = node_id
        normalized[node_id] = tuple(tokens)
    return normalized


def _load_node_token_map(
    map_config: Mapping[str, Any] | str | None,
    file_config: str | None,
) -> dict[str, tuple[str, ...]]:
    """Normalize constructor/env per-node token configuration.

    ``map_config`` may be a mapping, a JSON object string, or a path to a JSON
    object file. ``file_config`` is an optional path used when ``map_config``
    is unset or empty. An empty result disables per-node mode (legacy shared
    token behavior still applies when ``AC_NODE_TOKEN`` is configured).
    """
    raw: Mapping[Any, Any] | None = None
    source = "node token map"
    if map_config is not None:
        if isinstance(map_config, MappingABC):
            raw = map_config
        elif isinstance(map_config, str):
            stripped = map_config.strip()
            if stripped:
                if stripped.startswith("@"):
                    stripped = stripped[1:].strip()
                if stripped.startswith("{"):
                    source = "AC_NODE_TOKENS"
                    raw = _parse_node_token_map_json(stripped, source)
                else:
                    source = f"node token file {stripped}"
                    raw = _read_node_token_map_file(stripped)
        else:
            raise ValueError("node token map must be a mapping or path")
    if raw is None and file_config is not None:
        path = file_config.strip()
        if path:
            source = f"node token file {path}"
            raw = _read_node_token_map_file(path)
    if raw is None:
        return {}
    return _normalize_node_token_map(raw, source=source)


def _is_node_protocol_route(method: str, parts: list[str]) -> bool:
    """Node-facing routes that always require the node token when configured."""
    if method == "PUT" and len(parts) == 4:
        return parts[0] == "nodes" and parts[2] in {"output-receipts", "output-apply"}
    if method == "PUT" and len(parts) == 3:
        return parts[0] == "nodes" and parts[2] == "heartbeat"
    if method in {"POST", "GET"} and len(parts) == 3:
        if parts[0] == "takeovers" and parts[2] == "workspace-bundle":
            return True
    if method == "GET" and len(parts) == 3:
        return parts[0] == "nodes" and parts[2] == "commands"
    if (
        method == "POST"
        and len(parts) == 3
        and parts[0] == "nodes"
        and parts[2] == "projects"
    ):
        return True
    if (
        method == "DELETE"
        and len(parts) == 4
        and parts[0] == "nodes"
        and parts[2] == "projects"
    ):
        return True
    if (
        method == "POST"
        and len(parts) == 4
        and parts[0] == "nodes"
        and parts[2] == "development-sessions"
        and parts[3] == "reports"
    ):
        return True
    if method == "POST" and len(parts) == 3:
        if parts[0] == "commands":
            return parts[2] in {"claim", "receipts", "consume"}
        if parts[0] == "runs":
            return parts[2] in {
                "approvals",
                "events",
                "bundles",
                "context-manifests",
            }
    return False


def _is_node_marked_route(method: str, parts: list[str]) -> bool:
    """Shared read/hold routes gated only when node protocol headers appear.

    User browser traffic reaches these routes via trusted identity/device
    claims without X-Node-Id or X-Node-Token, so it keeps working while node
    clients presenting node headers must also present the node token.
    """
    if method == "GET" and len(parts) == 2:
        return parts[0] in {"tasks", "approvals", "commands"}
    if method in {"POST", "GET"} and len(parts) == 3:
        if parts[0] == "takeovers" and parts[2] == "workspace-bundle":
            return True
    if method == "GET" and len(parts) == 3:
        if parts[0] == "tasks":
            return parts[2] in {
                "events",
                "context-manifests",
                "sop",
                "evidence-bundles",
            }
        return parts[0] == "runs" and parts[2] == "handoff"
    if (
        method == "GET"
        and len(parts) == 4
        and parts[0] == "tasks"
        and parts[2] == "evidence-artifacts"
    ):
        return True
    if method == "POST" and len(parts) == 3:
        return parts[0] == "tasks" and parts[2] == "hold"
    return False


def _has_node_marker(headers: Mapping[str, str]) -> bool:
    node_id = headers.get(NODE_ID_HEADER)
    if isinstance(node_id, str) and node_id.strip():
        return True
    return NODE_TOKEN_HEADER in headers


class NodeAuthMixin:
    """Node token verification and per-node identity resolution."""

    def _require_node_token(self, headers: dict[str, str]) -> None:
        if not self.node_tokens:
            return
        provided = headers.get(NODE_TOKEN_HEADER)
        if not isinstance(provided, str) or not provided.strip():
            raise ServiceError(
                "NODE_UNAUTHENTICATED",
                "X-Node-Token header is required",
                status=401,
            )
        if not _node_token_matches(provided.strip(), self.node_tokens):
            raise ServiceError(
                "NODE_FORBIDDEN",
                "X-Node-Token header is invalid",
                status=403,
            )

    def _match_per_node_token(self, provided: str) -> str | None:
        """Return the node owning ``provided``, comparing all tokens in
        constant time (``hmac.compare_digest``) without early exit."""
        provided_bytes = provided.encode("utf-8")
        matched: str | None = None
        for node_id, tokens in self.node_token_map.items():
            for token in tokens:
                if hmac.compare_digest(provided_bytes, token.encode("utf-8")):
                    matched = node_id
        return matched

    def _authenticate_per_node(
        self,
        headers: dict[str, str],
        claims: Sequence[str],
        resource_node: str | None,
    ) -> str:
        provided = headers.get(NODE_TOKEN_HEADER)
        if not isinstance(provided, str) or not provided.strip():
            raise ServiceError(
                "NODE_UNAUTHENTICATED",
                "X-Node-Token header is required",
                status=401,
            )
        token_node = self._match_per_node_token(provided.strip())
        if token_node is None:
            raise ServiceError(
                "NODE_FORBIDDEN",
                "X-Node-Token header is invalid",
                status=403,
            )
        required = set(claims)
        if resource_node:
            required.add(resource_node)
        if required and any(node_id != token_node for node_id in required):
            raise ServiceError(
                "NODE_FORBIDDEN",
                "X-Node-Token does not authenticate the requested node",
                status=403,
            )
        return token_node

    def _node_auth_context(
        self,
        method: str,
        parts: list[str],
        headers: dict[str, str],
        body: bytes,
        *,
        p4_node_marked: bool,
    ) -> dict[str, Any]:
        """Collect the node identities claimed by a request and the node that
        owns its target resource. The per-node gate requires the token's node
        to match all of them before the handler runs."""
        claims: list[str] = []
        header_node = headers.get(NODE_ID_HEADER)
        if isinstance(header_node, str) and header_node.strip():
            claims.append(header_node.strip())
        resource_node: str | None = None
        task_id: str | None = None
        if (
            method == "PUT"
            and parts[0] == "nodes"
            and ((len(parts) == 3 and parts[2] == "heartbeat")
                 or (len(parts) == 4 and parts[2] in {"output-receipts", "output-apply"}))
        ):
            claims.append(parts[1])
            resource_node = parts[1]
        elif (
            method == "POST"
            and len(parts) == 4
            and parts[0] == "nodes"
            and parts[2] == "development-sessions"
            and parts[3] == "reports"
        ):
            claims.append(parts[1])
            resource_node = parts[1]
        elif (
            method == "GET"
            and len(parts) == 3
            and parts[0] == "nodes"
            and parts[2] == "commands"
        ):
            claims.append(parts[1])
            resource_node = parts[1]
        elif (
            method == "POST"
            and len(parts) == 3
            and parts[0] == "nodes"
            and parts[2] == "projects"
        ):
            claims.append(parts[1])
            resource_node = parts[1]
        elif (
            method == "DELETE"
            and len(parts) == 4
            and parts[0] == "nodes"
            and parts[2] == "projects"
        ):
            claims.append(parts[1])
            resource_node = parts[1]
        elif (
            method == "POST"
            and len(parts) == 3
            and parts[0] == "commands"
            and parts[2] == "claim"
        ):
            payload = _try_json_object(body)
            body_node = payload.get("nodeId")
            if isinstance(body_node, str) and body_node.strip():
                claims.append(body_node.strip())
            resource_node = self._command_node(parts[1])
        elif (
            method == "POST"
            and len(parts) == 3
            and parts[0] == "commands"
            and parts[2] in {"receipts", "consume"}
        ):
            payload = _try_json_object(body)
            resource_node = self._command_node(parts[1])
            if resource_node is None:
                run_id = payload.get("runId")
                if isinstance(run_id, str) and run_id.strip():
                    resource_node = self._run_node(run_id.strip())
        elif (
            method == "POST"
            and len(parts) == 3
            and parts[0] == "runs"
            and parts[2]
            in {"approvals", "events", "bundles", "context-manifests"}
        ):
            resource_node = self._run_node(parts[1])
        elif (
            method == "GET"
            and len(parts) == 3
            and parts[0] == "runs"
            and parts[2] == "handoff"
        ):
            resource_node = self._run_node(parts[1])
        elif (
            method == "POST"
            and len(parts) == 3
            and parts[0] == "takeovers"
            and parts[2] == "workspace-bundle"
        ):
            resource_node = self._takeover_source_node(parts[1])
        elif (
            method == "GET"
            and len(parts) == 3
            and parts[0] == "takeovers"
            and parts[2] == "workspace-bundle"
        ):
            resource_node = self._takeover_target_node(parts[1])
        elif method == "GET" and len(parts) == 2 and parts[0] == "tasks":
            task_id = parts[1]
        elif (
            method == "GET"
            and len(parts) == 3
            and parts[0] == "tasks"
            and parts[2] in {"events", "context-manifests", "sop", "evidence-bundles"}
        ):
            task_id = parts[1]
        elif (
            method == "GET"
            and len(parts) == 4
            and parts[0] == "tasks"
            and parts[2] == "evidence-artifacts"
        ):
            task_id = parts[1]
        elif (
            method == "POST"
            and len(parts) == 3
            and parts[0] == "tasks"
            and parts[2] == "hold"
        ):
            task_id = parts[1]
        elif method == "GET" and len(parts) == 2 and parts[0] == "commands":
            resource_node = self._command_node(parts[1])
        elif method == "GET" and len(parts) == 2 and parts[0] == "approvals":
            resource_node = self._approval_node(parts[1])
        elif p4_node_marked:
            task_id = parts[1]
        return {
            "claims": claims,
            "resource_node": resource_node,
            "task_id": task_id,
        }

    def _command_node(self, command_id: str) -> str | None:
        with self.service.store.transaction() as conn:
            row = conn.execute(
                """
                SELECT target_node_id, claimed_by, run_id
                FROM commands WHERE command_id = ?
                """,
                (command_id,),
            ).fetchone()
            if row is None:
                return None
            if row["target_node_id"]:
                return str(row["target_node_id"])
            if row["claimed_by"]:
                return str(row["claimed_by"])
            if row["run_id"]:
                run = conn.execute(
                    "SELECT node_id FROM runs WHERE run_id = ?",
                    (row["run_id"],),
                ).fetchone()
                if run is not None:
                    return str(run["node_id"])
            return None

    def _run_node(self, run_id: str) -> str | None:
        row = self.service.store.query_one(
            "SELECT node_id FROM runs WHERE run_id = ?",
            (run_id,),
        )
        return str(row["node_id"]) if row is not None else None

    def _approval_node(self, approval_id: str) -> str | None:
        with self.service.store.transaction() as conn:
            approval = conn.execute(
                "SELECT run_id FROM approvals WHERE approval_id = ?",
                (approval_id,),
            ).fetchone()
            if approval is None:
                return None
            run = conn.execute(
                "SELECT node_id FROM runs WHERE run_id = ?",
                (approval["run_id"],),
            ).fetchone()
            return str(run["node_id"]) if run is not None else None

    def _takeover_source_node(self, takeover_id: str) -> str | None:
        row = self.service.store.query_one(
            "SELECT source_node_id FROM takeover_requests WHERE takeover_id = ?",
            (takeover_id,),
        )
        return str(row["source_node_id"]) if row is not None else None

    def _takeover_target_node(self, takeover_id: str) -> str | None:
        row = self.service.store.query_one(
            "SELECT target_node_id FROM takeover_requests WHERE takeover_id = ?",
            (takeover_id,),
        )
        return str(row["target_node_id"]) if row is not None else None

    def _check_node_task_assignment(self, task_id: str, node_id: str) -> None:
        with self.service.store.transaction() as conn:
            task = conn.execute(
                "SELECT task_id FROM tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            if task is None:
                return
            assignment = conn.execute(
                """
                SELECT command_id FROM commands
                WHERE task_id = ? AND target_node_id = ?
                LIMIT 1
                """,
                (task_id, node_id),
            ).fetchone()
            if assignment is None:
                raise ServiceError(
                    "NODE_FORBIDDEN",
                    "node is not assigned to this task",
                    status=403,
                )
