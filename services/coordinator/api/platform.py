"""Platform endpoints: health, scenario pack catalog and goal compilation."""

from __future__ import annotations

from typing import Any

from .helpers import (
    MAX_GOAL_COMPILE_REQUEST_BYTES,
    _json_object,
    _query_value,
    _require_fields,
)
from .node_auth import _has_node_marker
from ..identity import Principal
from ..service import ServiceError, ValidationError


class PlatformMixin:
    """Health probes, scenario pack catalog reads and stateless goal compilation."""

    def _health(
        self,
        path: str,
        headers: dict[str, str],
    ) -> tuple[int, dict[str, Any]]:
        """Health check; preserves the exact legacy body by default.

        Scenario-pack counts/warnings are exposed when the caller supplies a
        valid user identity, a custom pack directory is configured, or the
        opt-in query parameter ``scenarioPacks=1`` (also ``details=1`` /
        ``verbose=1``) is used.  The plain ``{"status":"ok"}`` body remains
        unchanged for existing node/web/deploy health consumers.
        """
        payload: dict[str, Any] = {"status": "ok"}
        expose = any(
            (_query_value(path, name) or "").strip().lower()
            in {"1", "true", "yes"}
            for name in ("scenarioPacks", "details", "verbose")
        )
        if not expose:
            if self.service.scenario_pack_registry.custom_dir:
                expose = True
            else:
                try:
                    self._principal(headers)
                    expose = True
                except ServiceError:
                    expose = False
        if expose:
            payload["scenarioPacks"] = self.service.scenario_pack_status()
        return 200, payload

    def _scenario_pack_principal(
        self,
        headers: dict[str, str],
    ) -> Principal:
        if _has_node_marker(headers):
            raise ServiceError(
                "NODE_FORBIDDEN",
                "scenario packs are a user endpoint; node headers/tokens are not accepted",
                status=403,
            )
        return self._principal(headers)

    def _list_scenario_packs(
        self,
        headers: dict[str, str],
    ) -> tuple[int, dict[str, Any]]:
        self._scenario_pack_principal(headers)
        return 200, {
            "schemaVersion": "1",
            "packs": self.service.list_scenario_packs(),
        }

    def _get_scenario_pack(
        self,
        pack_id: str,
        headers: dict[str, str],
    ) -> tuple[int, dict[str, Any]]:
        self._scenario_pack_principal(headers)
        pack = self.service.get_scenario_pack(pack_id)
        if pack is None:
            raise ServiceError(
                "NOT_FOUND",
                f"scenario pack not found: {pack_id}",
                status=404,
            )
        return 200, pack

    def _compile_goal(
        self,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        # Goal compilation is user-only (stateless): any node marker/token is
        # rejected before body parsing and never treated as user identity.
        if _has_node_marker(headers):
            raise ServiceError(
                "NODE_FORBIDDEN",
                "goal compilation is a user endpoint; node headers/tokens are not accepted",
                status=403,
            )
        principal = self._principal(headers)
        if len(body) > MAX_GOAL_COMPILE_REQUEST_BYTES:
            raise ServiceError(
                "REQUEST_TOO_LARGE",
                "request body exceeds the goal compiler limit",
                status=413,
            )
        payload = _json_object(body)
        allowed_fields = {
            "requirement",
            "baseGoal",
            "acceptanceRefs",
            "sourceRefs",
        }
        unknown = sorted(set(payload) - allowed_fields)
        if unknown:
            raise ValidationError(
                "unknown field(s): " + ", ".join(unknown)
            )
        _require_fields(payload, ("requirement",))
        result = self.service.compile_goal(
            payload["requirement"],
            base_goal=payload.get("baseGoal"),
            acceptance_refs=payload.get("acceptanceRefs"),
            source_refs=payload.get("sourceRefs"),
            principal=principal,
        )
        return 200, result
