"""Built-in SOP registry and canonical digests (UI Stage 2, read-only).

Stage 2 persists immutable SOP versions and plans; there is no authoring,
publish or hot-reload API. The built-in ``timeline-change@1`` definition lives
under ``contracts/sop/v1/`` and embeds the 07-SOP/golden S00-S80 workflow
(stage/edge parity is validated at load).
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Mapping

SOP_SCHEMA_VERSION = "1"
SOP_STAGE2_PROFILE = "stage2-readonly-profile-a"
BUILTIN_CREATED_BY = "system:builtin"
SOP_REF_LOOPBACK = "S1"

SOP_ID_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
SOP_VERSION_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
SOP_REF_PATTERN = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?@[A-Za-z0-9][A-Za-z0-9._-]{0,31}$"
)
TASK_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
GATE_KINDS = frozenset(
    {"DETERMINISTIC", "APPROVAL", "EVIDENCE", "COMMAND_RECEIPT", "MANUAL"}
)
EDGE_TRIGGERS = frozenset(
    {"EVENT", "VERIFIER_RESULT", "USER_DECISION", "TIMEOUT", "MANUAL"}
)
GATE_KIND_BY_EDGE: dict[tuple[str, str], str] = {
    ("S00", "S10"): "DETERMINISTIC",
    ("S10", "S20"): "DETERMINISTIC",
    ("S20", "S30"): "DETERMINISTIC",
    ("S30", "S40"): "DETERMINISTIC",
    ("S40", "S45"): "DETERMINISTIC",
    ("S40", "S60"): "COMMAND_RECEIPT",
    ("S45", "S50"): "DETERMINISTIC",
    ("S50", "S40"): "APPROVAL",
    ("S50", "S00"): "APPROVAL",
    ("S60", "S40"): "EVIDENCE",
    ("S60", "S45"): "EVIDENCE",
    ("S60", "S70"): "EVIDENCE",
    ("S70", "S40"): "APPROVAL",
    ("S70", "S80"): "APPROVAL",
}


class SopValidationError(ValueError):
    """Invalid built-in SOP definition (startup fail-closed)."""


def canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def sha256_digest(value: Any) -> str:
    payload = (
        value
        if isinstance(value, str)
        else canonical_json(value)
    )
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def workflow_digest(workflow: Mapping[str, Any]) -> str:
    return sha256_digest(canonical_json(workflow))


def compute_plan_digest(fields: Mapping[str, Any]) -> str:
    payload = {
        "taskId": fields["task_id"],
        "goalVersion": str(fields["goal_version"]),
        "sopId": fields["sop_id"],
        "sopVersion": str(fields["sop_version"]),
        "sopRef": fields["sop_ref"],
        "planVersion": int(fields["plan_version"]),
        "planRef": fields["plan_ref"],
        "workflowDigest": fields["workflow_digest"],
        "goalDigest": fields["goal_digest"],
        "stepGraph": json.loads(fields["step_graph_json"]),
        "budget": json.loads(fields["budget_json"]),
    }
    return sha256_digest(canonical_json(payload))


def _require_nonempty_str(value: Any, name: str, max_chars: int = 8000) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SopValidationError(f"{name} must be a non-empty string")
    if len(value) > max_chars:
        raise SopValidationError(f"{name} is too long")
    return value


def validate_sop_definition(
    raw: Any,
    *,
    source: str = "sop",
) -> dict[str, Any]:
    """Validate and normalize one SOP definition (fail-closed)."""
    if not isinstance(raw, dict):
        raise SopValidationError(f"{source}: definition must be an object")
    allowed = {
        "schemaVersion",
        "id",
        "version",
        "sopRef",
        "name",
        "description",
        "publishedAt",
        "workflow",
        "gates",
        "allowedActions",
    }
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise SopValidationError(
            f"{source}: unknown properties: {', '.join(unknown)}"
        )
    missing = sorted(allowed - set(raw))
    if missing:
        raise SopValidationError(
            f"{source}: missing properties: {', '.join(missing)}"
        )
    if raw["schemaVersion"] != SOP_SCHEMA_VERSION:
        raise SopValidationError(
            f"{source}: schemaVersion must be {SOP_SCHEMA_VERSION!r}"
        )
    sop_id = raw["id"]
    version = raw["version"]
    if not isinstance(sop_id, str) or not SOP_ID_PATTERN.match(sop_id):
        raise SopValidationError(f"{source}: id must be a lowercase slug")
    if not isinstance(version, str) or not SOP_VERSION_PATTERN.match(version):
        raise SopValidationError(f"{source}: version is invalid")
    sop_ref = raw["sopRef"]
    if (
        not isinstance(sop_ref, str)
        or not SOP_REF_PATTERN.match(sop_ref)
        or sop_ref != f"{sop_id}@{version}"
    ):
        raise SopValidationError(
            f"{source}: sopRef must equal <id>@<version>"
        )
    name = _require_nonempty_str(raw["name"], f"{source}: name", 120)
    description = _require_nonempty_str(
        raw["description"], f"{source}: description", 2000
    )
    published_at = _require_nonempty_str(
        raw["publishedAt"], f"{source}: publishedAt", 64
    )
    workflow = raw["workflow"]
    if not isinstance(workflow, dict):
        raise SopValidationError(f"{source}: workflow must be an object")
    wf_allowed = {
        "id",
        "version",
        "start",
        "description",
        "maxAutoCorrections",
        "checkers",
        "steps",
        "edges",
    }
    wf_unknown = sorted(set(workflow) - wf_allowed)
    if wf_unknown:
        raise SopValidationError(
            f"{source}: workflow unknown properties: {', '.join(wf_unknown)}"
        )
    if workflow.get("id") != sop_id or str(workflow.get("version")) != version:
        raise SopValidationError(
            f"{source}: workflow id/version must match the SOP"
        )
    start = workflow.get("start")
    steps = workflow.get("steps")
    edges = workflow.get("edges")
    if not isinstance(steps, list) or not steps:
        raise SopValidationError(f"{source}: workflow.steps must be non-empty")
    if not isinstance(edges, list) or not edges:
        raise SopValidationError(f"{source}: workflow.edges must be non-empty")
    stage_ids: list[str] = []
    stage_allowed: dict[str, list[str]] = {}
    exit_by_stage: dict[str, list[str]] = {}
    for step in steps:
        if not isinstance(step, dict):
            raise SopValidationError(f"{source}: workflow step must be an object")
        step_unknown = sorted(
            set(step)
            - {
                "id",
                "title",
                "enterWhen",
                "allowed",
                "exitEvidence",
                "onFailure",
                "maxAttempts",
            }
        )
        if step_unknown:
            raise SopValidationError(
                f"{source}: workflow step has unknown properties"
            )
        stage_id = _require_nonempty_str(step.get("id"), f"{source}: step.id", 64)
        if stage_id in stage_ids:
            raise SopValidationError(f"{source}: duplicate stage id {stage_id}")
        stage_ids.append(stage_id)
        _require_nonempty_str(step.get("title"), f"{source}: step.title", 200)
        allowed_actions = step.get("allowed")
        if (
            not isinstance(allowed_actions, list)
            or not allowed_actions
            or not all(
                isinstance(action, str) and action
                for action in allowed_actions
            )
        ):
            raise SopValidationError(
                f"{source}: step.allowed must be a non-empty string array"
            )
        stage_allowed[stage_id] = list(allowed_actions)
        exit_evidence = step.get("exitEvidence", [])
        if not isinstance(exit_evidence, list) or not all(
            isinstance(item, str) and item for item in exit_evidence
        ):
            raise SopValidationError(
                f"{source}: step.exitEvidence must be a string array"
            )
        exit_by_stage[stage_id] = list(exit_evidence)
    if start not in stage_ids:
        raise SopValidationError(f"{source}: workflow.start is unknown")
    edge_pairs: list[tuple[str, str]] = []
    for edge in edges:
        if not isinstance(edge, dict):
            raise SopValidationError(f"{source}: workflow edge must be an object")
        edge_unknown = sorted(
            set(edge)
            - {
                "from",
                "to",
                "trigger",
                "when",
                "timeoutSeconds",
                "retry",
            }
        )
        if edge_unknown:
            raise SopValidationError(
                f"{source}: workflow edge has unknown properties"
            )
        source_id = edge.get("from")
        target_id = edge.get("to")
        if source_id not in stage_ids or target_id not in stage_ids:
            raise SopValidationError(
                f"{source}: workflow edge references an unknown stage"
            )
        if edge.get("trigger") not in EDGE_TRIGGERS:
            raise SopValidationError(
                f"{source}: workflow edge trigger is invalid"
            )
        edge_pairs.append((source_id, target_id))
    checkers = workflow.get("checkers", [])
    if not isinstance(checkers, list):
        raise SopValidationError(f"{source}: workflow.checkers must be an array")
    gates = raw["gates"]
    if not isinstance(gates, list) or not gates:
        raise SopValidationError(f"{source}: gates must be a non-empty array")
    gate_pairs: list[tuple[str, str]] = []
    for gate in gates:
        if not isinstance(gate, dict):
            raise SopValidationError(f"{source}: gate must be an object")
        gate_unknown = sorted(
            set(gate)
            - {
                "gateId",
                "from",
                "to",
                "trigger",
                "when",
                "kind",
                "predicate",
                "description",
            }
        )
        if gate_unknown:
            raise SopValidationError(
                f"{source}: gate has unknown properties"
            )
        gate_id = _require_nonempty_str(
            gate.get("gateId"), f"{source}: gate.gateId", 128
        )
        if gate_id != f"E-{gate.get('from')}-{gate.get('to')}":
            raise SopValidationError(
                f"{source}: gateId must be E-<from>-<to>"
            )
        if gate.get("kind") not in GATE_KINDS:
            raise SopValidationError(f"{source}: gate.kind is invalid")
        if gate.get("trigger") is not None and gate.get("trigger") not in EDGE_TRIGGERS:
            raise SopValidationError(f"{source}: gate.trigger is invalid")
        _require_nonempty_str(
            gate.get("predicate"), f"{source}: gate.predicate", 128
        )
        gate_pairs.append((gate["from"], gate["to"]))
    if sorted(gate_pairs) != sorted(edge_pairs):
        raise SopValidationError(
            f"{source}: gates must cover every workflow edge exactly once"
        )
    allowed_actions = raw["allowedActions"]
    if not isinstance(allowed_actions, list):
        raise SopValidationError(
            f"{source}: allowedActions must be an array"
        )
    for action in allowed_actions:
        if not isinstance(action, dict):
            raise SopValidationError(
                f"{source}: allowedAction must be an object"
            )
        if set(action) != {"id", "stageId", "actor"}:
            raise SopValidationError(
                f"{source}: allowedAction must be {id,stageId,actor}"
            )
        _require_nonempty_str(action["id"], f"{source}: allowedAction.id", 128)
        if action["stageId"] not in stage_ids:
            raise SopValidationError(
                f"{source}: allowedAction stageId is unknown"
            )
        if action["actor"] != "USER":
            raise SopValidationError(
                f"{source}: allowedAction actor must be USER"
            )
        if action["id"] not in stage_allowed[action["stageId"]]:
            raise SopValidationError(
                f"{source}: allowedAction is not in the stage's allowed list"
            )
    definition = {
        "schemaVersion": SOP_SCHEMA_VERSION,
        "id": sop_id,
        "version": version,
        "sopRef": sop_ref,
        "name": name,
        "description": description,
        "publishedAt": published_at,
        "workflow": workflow,
        "gates": gates,
        "allowedActions": allowed_actions,
        "workflowDigest": workflow_digest(workflow),
    }
    return definition


class SopRegistry:
    """Immutable built-in SOP catalog loaded from contracts/sop/v1."""

    def __init__(self, definitions: list[dict[str, Any]]) -> None:
        self._by_key: dict[tuple[str, str], dict[str, Any]] = {}
        self._by_ref: dict[str, dict[str, Any]] = {}
        for definition in definitions:
            key = (definition["id"], definition["version"])
            if key in self._by_key or definition["sopRef"] in self._by_ref:
                raise SopValidationError(
                    f"duplicate built-in SOP {definition['sopRef']}"
                )
            self._by_key[key] = definition
            self._by_ref[definition["sopRef"]] = definition
        self._ordered = sorted(
            self._by_key.values(),
            key=lambda item: (item["id"], item["version"]),
        )

    def list_definitions(self) -> list[dict[str, Any]]:
        return [json.loads(json.dumps(item)) for item in self._ordered]

    def get(self, sop_id: str, version: str) -> dict[str, Any] | None:
        item = self._by_key.get((sop_id, version))
        return json.loads(json.dumps(item)) if item is not None else None

    def get_by_ref(self, sop_ref: str) -> dict[str, Any] | None:
        item = self._by_ref.get(sop_ref)
        return json.loads(json.dumps(item)) if item is not None else None

    def has_ref(self, sop_ref: str) -> bool:
        return sop_ref in self._by_ref

    def count(self) -> int:
        return len(self._ordered)


def _default_sop_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "contracts" / "sop" / "v1"


def load_builtin_sops(directory: str | Path | None = None) -> SopRegistry:
    sop_dir = Path(directory) if directory is not None else _default_sop_dir()
    if not sop_dir.is_dir():
        raise SopValidationError(f"SOP definition directory not found: {sop_dir}")
    definitions: list[dict[str, Any]] = []
    for path in sorted(sop_dir.glob("*.json")):
        if path.name == "sop.schema.json":
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise SopValidationError(
                f"{path.name}: cannot read SOP definition: {error}"
            ) from error
        definitions.append(validate_sop_definition(raw, source=path.name))
    if not definitions:
        raise SopValidationError("no built-in SOP definitions found")
    return SopRegistry(definitions)


def catalog_entry(definition: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": definition["id"],
        "version": definition["version"],
        "sopRef": definition["sopRef"],
        "name": definition["name"],
        "description": definition["description"],
        "stageCount": len(definition["workflow"]["steps"]),
        "workflowDigest": definition["workflowDigest"],
    }


def definition_response(definition: Mapping[str, Any]) -> dict[str, Any]:
    workflow = definition["workflow"]
    stages = [
        {
            "stageId": step["id"],
            "title": step["title"],
            "allowed": list(step["allowed"]),
            "exitEvidence": list(step.get("exitEvidence", [])),
            **(
                {"enterWhen": step["enterWhen"]}
                if "enterWhen" in step
                else {}
            ),
            **(
                {"onFailure": step["onFailure"]}
                if "onFailure" in step
                else {}
            ),
            **(
                {"maxAttempts": step["maxAttempts"]}
                if "maxAttempts" in step
                else {}
            ),
        }
        for step in workflow["steps"]
    ]
    return {
        "schemaVersion": SOP_SCHEMA_VERSION,
        "id": definition["id"],
        "version": definition["version"],
        "sopRef": definition["sopRef"],
        "name": definition["name"],
        "description": definition["description"],
        "publishedAt": definition["publishedAt"],
        "workflowDigest": definition["workflowDigest"],
        "workflow": workflow,
        "stages": stages,
        "gates": definition["gates"],
        "allowedActions": definition["allowedActions"],
    }


def derive_gates(workflow: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Derive typed gate definitions for workflow edges (unknown edges -> MANUAL)."""
    gates: list[dict[str, Any]] = []
    for edge in workflow.get("edges", []):
        key = (edge.get("from"), edge.get("to"))
        kind = GATE_KIND_BY_EDGE.get(key, "MANUAL")
        gates.append(
            {
                "gateId": f"E-{edge.get('from')}-{edge.get('to')}",
                "from": edge.get("from"),
                "to": edge.get("to"),
                "trigger": edge.get("trigger"),
                "when": edge.get("when"),
                "kind": kind,
                "predicate": f"GATE_{edge.get('from')}_{edge.get('to')}",
                "description": f"Workflow edge {edge.get('from')} -> {edge.get('to')}",
            }
        )
    return gates


def derive_allowed_actions(workflow: Mapping[str, Any]) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    for step in workflow.get("steps", []):
        for action in step.get("allowed", []):
            actions.append(
                {
                    "id": action,
                    "stageId": step.get("id"),
                    "actor": "USER",
                }
            )
    return actions


def _sop_definition_from_db_row(
    row: Any,
    workflow: Mapping[str, Any],
) -> dict[str, Any]:
    """Build the full SOP definition view from a stored sop_versions row."""
    return {
        "schemaVersion": str(row["schema_version"]),
        "id": row["sop_id"],
        "version": row["version"],
        "sopRef": row["sop_ref"],
        "name": row["name"],
        "description": row["description"],
        "publishedAt": row["published_at"],
        "workflow": workflow,
        "gates": derive_gates(workflow),
        "allowedActions": derive_allowed_actions(workflow),
        "workflowDigest": row["workflow_digest"],
    }


def seed_builtin_sops(
    conn: Any,
    registry: SopRegistry,
    *,
    now_text: str,
) -> None:
    """Idempotently seed built-in SOP definitions; digest mismatch fail-closed."""
    for definition in registry.list_definitions():
        wf_json = canonical_json(definition["workflow"])
        digest = definition["workflowDigest"]
        existing = conn.execute(
            """
            SELECT * FROM sop_versions
            WHERE sop_id = ? AND version = ?
            """,
            (definition["id"], definition["version"]),
        ).fetchone()
        if existing is not None:
            if (
                existing["sop_ref"] != definition["sopRef"]
                or existing["workflow_digest"] != digest
                or existing["workflow_json"] != wf_json
                or existing["schema_version"] != definition["schemaVersion"]
            ):
                raise SopValidationError(
                    "seeded SOP version conflicts with built-in definition: "
                    f"{definition['sopRef']} (workflow digest mismatch)"
                )
            continue
        ref_existing = conn.execute(
            "SELECT sop_id, version FROM sop_versions WHERE sop_ref = ?",
            (definition["sopRef"],),
        ).fetchone()
        if ref_existing is not None:
            raise SopValidationError(
                f"seeded SOP ref conflicts with another version: "
                f"{definition['sopRef']}"
            )
        conn.execute(
            """
            INSERT INTO sop_versions(
                sop_id, version, sop_ref, schema_version, name, description,
                workflow_json, workflow_digest, published_at, created_at,
                created_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                definition["id"],
                definition["version"],
                definition["sopRef"],
                definition["schemaVersion"],
                definition["name"],
                definition["description"],
                wf_json,
                digest,
                definition["publishedAt"],
                now_text,
                BUILTIN_CREATED_BY,
            ),
        )
