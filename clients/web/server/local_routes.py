"""Local (non-proxied) web endpoints.

Health, identity display, static assets, material snapshots, the read-only
delivery profile catalog and agent goal-draft drafting are all served locally
by the web server; they never reach the coordinator.  The delivery profile
document loader is also used at startup to validate the catalog.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from node.core.domain.requirement_plan import build_plan

from .. import goal_draft as _goal_draft
from .. import materials as _materials
from ..host_bridge import HostBridgeError
from .identity import parse_roles_for_display
from .routes import (
    GOAL_DRAFT_MAX_BODY_BYTES,
    MATERIALS_MAX_BODY_BYTES,
    STATIC_DIRECTORY,
    STATIC_ROUTES,
)


def load_delivery_profiles_document(path: str | Path) -> dict[str, Any]:
    """Read and shape-check the shared DeliveryProfile contract (read-only).

    The node ``node.delivery_profiles`` module performs the full strict
    validation; the web server only needs enough structure to avoid serving a
    malformed catalog. Any failure makes the endpoint return 503 so the browser
    falls back to its built-in analysis defaults.
    """

    try:
        document = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise ValueError(f"cannot read delivery profiles: {error}") from error
    if not isinstance(document, dict):
        raise ValueError("delivery profiles document must be a JSON object")
    if document.get("schemaVersion") != "1":
        raise ValueError("delivery profiles schemaVersion must be '1'")
    profiles = document.get("profiles")
    if not isinstance(profiles, list) or not profiles:
        raise ValueError("delivery profiles must contain a non-empty profiles array")
    seen: set[str] = set()
    for index, item in enumerate(profiles):
        if not isinstance(item, dict):
            raise ValueError(f"delivery profiles[{index}] must be an object")
        for field in ("id", "version", "deliveryType"):
            value = item.get(field)
            if not isinstance(value, str) or not value:
                raise ValueError(
                    f"delivery profiles[{index}].{field} must be a non-empty string"
                )
        if item["deliveryType"] not in ("code", "analysis"):
            raise ValueError(
                f"delivery profiles[{index}].deliveryType is unsupported"
            )
        key = f"{item['id']}@{item['version']}"
        if key in seen:
            raise ValueError(f"duplicate delivery profile {key}")
        seen.add(key)
    return document


class LocalRoutesMixin:
    """Request-handler mixin for endpoints served locally by the web server."""

    def _serve_healthz(self) -> None:
        self._send_json(
            200,
            {"status": "ok", "identityMode": self.server.identity_mode},
            cache_control="no-store",
        )

    def _serve_identity(self) -> None:
        mode = self.server.identity_mode
        header_name = self.server.identity_header
        project_header = self.server.project_claims_header
        roles_header = self.server.identity_roles_header
        base: dict[str, Any] = {
            "mode": mode,
            "identityHeader": header_name,
            "actor": None,
            "authenticated": False,
            "actorEditable": mode == "dev",
            "projectClaimsHeader": project_header,
            "projects": [],
            "rolesHeader": roles_header,
            "roles": [],
            "rolesSource": "none",
            "groupRolePrefix": (
                self.server.group_role_prefix or None
                if mode == "trusted-header"
                else None
            ),
        }
        if mode != "trusted-header":
            self._send_json(
                200,
                {
                    **base,
                    "identityHeader": None,
                    "projectClaimsHeader": None,
                    "rolesHeader": None,
                    "actorEditable": True,
                    "rolesSource": "none",
                    "groupRolePrefix": None,
                },
                cache_control="no-store",
            )
            return
        raw_roles, roles_error, roles_present = self._extract_trusted_roles_raw()
        direct_roles = (
            parse_roles_for_display(raw_roles)
            if raw_roles and roles_error is None
            else []
        )
        roles = direct_roles
        roles_source = "header" if roles_present else "none"
        actor, error_message = self._extract_trusted_identity()
        if actor is None:
            self._send_json(
                401,
                {
                    **base,
                    "roles": roles,
                    "rolesSource": roles_source,
                    "code": "UNAUTHENTICATED",
                    "message": error_message,
                },
                cache_control="no-store",
            )
            return
        (
            projects,
            _project_value,
            group_roles,
            project_error_code,
            project_error,
        ) = self._extract_project_claims()
        if project_error is not None:
            self._send_json(
                400,
                {
                    **base,
                    "actor": actor,
                    "authenticated": True,
                    "roles": roles,
                    "rolesSource": roles_source,
                    "projects": [],
                    "code": project_error_code or "INVALID_PROJECT_CLAIMS",
                    "message": project_error,
                },
                cache_control="no-store",
            )
            return
        if not roles_present and group_roles and roles_header:
            roles = group_roles
            roles_source = "groups"
        self._send_json(
            200,
            {
                **base,
                "actor": actor,
                "authenticated": True,
                "projects": projects,
                "roles": roles,
                "rolesSource": roles_source,
            },
            cache_control="no-store",
        )

    def _serve_static(self, path: str) -> None:
        route = STATIC_ROUTES.get(path)
        if route is None:
            self._send_json(
                404,
                {"code": "NOT_FOUND", "message": "not found"},
                cache_control="no-store",
            )
            return
        filename, content_type, cache_control = route
        file_path = STATIC_DIRECTORY / filename
        if not file_path.is_file():
            self._send_json(
                404,
                {"code": "NOT_FOUND", "message": "not found"},
                cache_control="no-store",
            )
            return
        body = file_path.read_bytes()
        self._send_bytes(
            200,
            body,
            content_type,
            cache_control=cache_control,
        )

    def _material_repo_root(self, project_id: str | None) -> Path:
        """Authorize local files before contacting Host or reading any item."""
        if not self._host_bridge_client_allowed():
            raise HostBridgeError(
                403, "HOST_BRIDGE_UNAVAILABLE", "local files require a local client"
            )
        self._host_bridge_require_origin()
        self._host_bridge_require_json()

        bridge = self.server.host_bridge
        if bridge is None:
            # Standalone dev servers can use a single operator-supplied path.
            # A disabled bridge or a trusted deployment has no such fallback.
            if (
                self.server.host_bridge_disabled_reason == "not_configured"
                and self.server.identity_mode == "dev"
                and self.server.materials_repo_root is not None
            ):
                return self.server.materials_repo_root
            raise HostBridgeError(
                503, "HOST_BRIDGE_UNAVAILABLE",
                "configure a local Host or an explicit development repository root",
            )
        if not project_id:
            raise HostBridgeError(
                422, "MATERIALS_INVALID", "select a project before resolving local files"
            )
        if self.server.identity_mode == "trusted-header":
            projects, _, _, code, message = self._extract_project_claims()
            if message:
                raise HostBridgeError(400, code or "INVALID_PROJECT_CLAIMS", message)
            if project_id not in projects:
                raise HostBridgeError(
                    403, "PROJECT_FORBIDDEN", "project access is required for local files"
                )
        return bridge.local_project_root(project_id)

    def _handle_materials_resolve(self) -> None:
        """Snapshot optional remote links / repo files for a simple-mode draft.

        Local/dev helper only: never writes a task, approval or repository file.
        """
        if not self.server.materials_enabled:
            self._send_json(
                403,
                {
                    "code": "MATERIALS_DISABLED",
                    "message": (
                        "Material resolution is disabled on this web server. "
                        "Enable AC_WEB_MATERIALS=1 only in a trusted deployment "
                        "with an explicit egress allowlist."
                    ),
                },
                cache_control="no-store",
            )
            return
        if (
            self.server.materials_store_dir is not None
            and self.server.materials_store is None
        ):
            self._send_json(
                503,
                {
                    "code": "MATERIALS_STORE_UNAVAILABLE",
                    "message": (
                        "the configured material snapshot store is unavailable: "
                        f"{self.server.materials_store_error or 'unknown error'}"
                    ),
                },
                cache_control="no-store",
            )
            return
        if self.server.identity_mode == "trusted-header":
            identity_value, error_message = self._extract_trusted_identity()
            if identity_value is None:
                self._send_json(
                    401,
                    {"code": "UNAUTHENTICATED", "message": error_message},
                    cache_control="no-store",
                )
                return
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            length = -1
        if length < 0 or length > MATERIALS_MAX_BODY_BYTES:
            self._send_json(
                413,
                {
                    "code": "MATERIALS_TOO_LARGE",
                    "message": (
                        "material request body must be at most "
                        f"{MATERIALS_MAX_BODY_BYTES} bytes"
                    ),
                },
                cache_control="no-store",
            )
            return
        raw_body = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._send_json(
                400,
                {"code": "INVALID_JSON", "message": "request body must be valid JSON"},
                cache_control="no-store",
            )
            return
        try:
            result = _materials.resolve_materials(
                payload,
                repo_root=self._material_repo_root,
                allow_private=self.server.materials_allow_private,
                store=self.server.materials_store,
            )
        except HostBridgeError as error:
            self._send_json(error.status, error.to_dict(), cache_control="no-store")
            return
        except _materials.MaterialError as error:
            self._send_json(
                422,
                {"code": "MATERIALS_INVALID", "message": str(error)},
                cache_control="no-store",
            )
            return
        except Exception as error:  # pragma: no cover - defensive boundary
            logging.exception("material resolution failed")
            self._send_json(
                502,
                {"code": "MATERIALS_FAILED", "message": "material resolution failed"},
                cache_control="no-store",
            )
            return
        self._send_json(200, result, cache_control="no-store")

    def _serve_delivery_profiles(self) -> None:
        """Serve the read-only shared DeliveryProfile contract.

        Returns the same JSON document as
        ``contracts/delivery_profiles/v1.json``. When the document is missing
        or invalid the endpoint fails with 503 so the client uses its safe
        built-in fallback instead of blocking simple mode.
        """

        if (
            self.server.delivery_profiles_document is None
            or self.server.delivery_profiles_error is not None
        ):
            self._send_json(
                503,
                {
                    "code": "DELIVERY_PROFILES_UNAVAILABLE",
                    "message": "delivery profiles are unavailable",
                },
                cache_control="no-store",
            )
            return
        self._send_json(
            200,
            self.server.delivery_profiles_document,
            cache_control="no-store",
        )

    def _handle_requirement_checks(self) -> None:
        """Pure preview. Admission repeats the calculation from the worker catalog."""
        if self.server.identity_mode == "trusted-header" and self._extract_trusted_identity()[0] is None:
            self._send_json(401, {"code": "UNAUTHENTICATED"}, cache_control="no-store")
            return
        try:
            length = int(self.headers["Content-Length"])
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict) or set(payload) != {"instruction", "checks"}:
                raise ValueError("invalid fields")
            plan, _ = build_plan(payload["instruction"], payload["checks"])
        except (ValueError, RecursionError):
            self._send_json(400, {"code": "INVALID_REQUIREMENT_EXAMPLES"}, cache_control="no-store")
            return
        self._send_json(200, {"plan": plan}, cache_control="no-store")

    def _handle_goal_draft(self) -> None:
        """Stage 25: let the selected local agent draft a goal contract.

        This local endpoint is a *drafting* helper only: it returns a
        compiler-shaped response for human review; it never creates a task,
        changes a task/approval, or bypasses preflight.
        """
        if not self.server.goal_draft_enabled:
            self._send_json(
                403,
                {
                    "code": "GOAL_DRAFT_DISABLED",
                    "message": (
                        "Agent goal drafting is disabled on this web server. "
                        "It is enabled by default in local dev mode; in trusted "
                        "deployments set AC_WEB_GOAL_DRAFT=1, ensure the agent "
                        "CLI is available on the web host, and explicitly expose "
                        "POST /api/v1/goal-drafts at the edge."
                    ),
                },
                cache_control="no-store",
            )
            return
        if self.server.identity_mode == "trusted-header":
            identity_value, error_message = self._extract_trusted_identity()
            if identity_value is None:
                self._send_json(
                    401,
                    {"code": "UNAUTHENTICATED", "message": error_message},
                    cache_control="no-store",
                )
                return
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            length = -1
        if length < 0 or length > GOAL_DRAFT_MAX_BODY_BYTES:
            self._send_json(
                413,
                {
                    "code": "GOAL_DRAFT_TOO_LARGE",
                    "message": (
                        "goal draft request body must be at most "
                        f"{GOAL_DRAFT_MAX_BODY_BYTES} bytes"
                    ),
                },
                cache_control="no-store",
            )
            return
        raw_body = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._send_json(
                400,
                {"code": "INVALID_JSON", "message": "request body must be valid JSON"},
                cache_control="no-store",
            )
            return
        if not isinstance(payload, dict):
            self._send_json(
                400,
                {"code": "INVALID_JSON", "message": "request body must be a JSON object"},
                cache_control="no-store",
            )
            return
        requirement = payload.get("requirement")
        harness = payload.get("harness")
        acceptance_refs = payload.get("acceptanceRefs")
        if not isinstance(acceptance_refs, list) or len(acceptance_refs) > 24:
            acceptance_refs = []
        materials = payload.get("materials")
        if not isinstance(materials, list) or len(materials) > 8:
            materials = []
        try:
            result = _goal_draft.generate_agent_draft(
                requirement=requirement,
                harness=harness,
                acceptance_refs=acceptance_refs,
                materials=materials,
                timeout=self.server.goal_draft_timeout,
                harness_commands=self.server.goal_draft_commands or None,
            )
        except _goal_draft.DraftError as error:
            self._send_json(
                422,
                {"code": "GOAL_DRAFT_INVALID", "message": str(error)},
                cache_control="no-store",
            )
            return
        except _goal_draft.DraftProviderError as error:
            self._send_json(
                502,
                {"code": "GOAL_DRAFT_FAILED", "message": str(error)},
                cache_control="no-store",
            )
            return
        except Exception as error:  # pragma: no cover - defensive boundary
            logging.exception("goal draft failed")
            self._send_json(
                502,
                {
                    "code": "GOAL_DRAFT_FAILED",
                    "message": "agent goal draft failed: " + str(error)[:200],
                },
                cache_control="no-store",
            )
            return
        self._send_json(200, result, cache_control="no-store")
