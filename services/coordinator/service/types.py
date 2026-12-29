"""Request identities, errors, results and narrow coordinator ports.

Only the service owns the store. A transaction handler can execute statements
on the supplied connection but has no transaction or commit API here."""

from __future__ import annotations

import json
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

from .values import _iso


@dataclass(frozen=True)
class Principal:
    """Authenticated request identity plus optional trusted project claims.

    ``authorized_projects`` is ``None`` when the request carries no trusted
    project-claims context, in which case the existing device-binding
    fallback applies. An empty ``frozenset`` means a trusted project-claims
    header was present but granted no projects (fail closed).

    Instances are created per request from trusted headers; they are never
    stored as global service state. Task and approval records keep storing
    the plain ``subject`` actor string for backwards compatibility.
    """

    subject: str
    authorized_projects: frozenset[str] | None = None
    roles: frozenset[str] | None = None

    @property
    def has_project_claims(self) -> bool:
        return self.authorized_projects is not None

    def allows_project(self, project_id: str) -> bool:
        return (
            self.authorized_projects is not None
            and project_id in self.authorized_projects
        )

    def has_role(self, role: str) -> bool:
        return self.roles is not None and role in self.roles


class Clock(Protocol):
    def now(self) -> datetime:
        ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(timezone.utc)


class IdGenerator(Protocol):
    def new_id(self, prefix: str) -> str:
        ...


class UuidIdGenerator:
    def new_id(self, prefix: str) -> str:
        return f"{prefix}-{uuid.uuid4().hex}"


class SequenceIdGenerator:
    """Deterministic generator for tests and local fixtures."""

    def __init__(self) -> None:
        self._counters: dict[str, int] = defaultdict(int)

    def new_id(self, prefix: str) -> str:
        self._counters[prefix] += 1
        return f"{prefix}-{self._counters[prefix]}"


class ServiceError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int = 400,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.details = details or {}


class KeyReused(ServiceError):
    def __init__(self, message: str = "idempotency key was reused with a different payload"):
        super().__init__("KEY_REUSED", message, status=409)


class TaskAlreadyExists(ServiceError):
    def __init__(self, task_id: str):
        super().__init__(
            "TASK_EXISTS",
            "a task with this project, creator and clientTaskId already exists",
            status=409,
            details={"taskId": task_id},
        )


class NotFound(ServiceError):
    def __init__(self, message: str):
        super().__init__("NOT_FOUND", message, status=404)


class Conflict(ServiceError):
    def __init__(self, code: str, message: str, *, status: int = 409):
        super().__init__(code, message, status=status)


class ValidationError(ServiceError):
    def __init__(self, message: str):
        super().__init__("INVALID_REQUEST", message, status=400)


class Unsupported(ServiceError):
    def __init__(self, message: str):
        super().__init__("UNSUPPORTED", message, status=422)


class Forbidden(ServiceError):
    def __init__(self, message: str):
        super().__init__("FORBIDDEN", message, status=403)


class Expired(ServiceError):
    def __init__(self, message: str):
        super().__init__("EXPIRED", message, status=410)


@dataclass(frozen=True)
class TaskCreateResult:
    task_id: str
    goal_version: str
    task_rev: str
    phase: str
    command_id: str

    def to_wire(self) -> dict[str, str]:
        return {
            "taskId": self.task_id,
            "goalVersion": self.goal_version,
            "taskRev": self.task_rev,
            "phase": self.phase,
            "commandId": self.command_id,
        }

    @classmethod
    def from_wire(cls, data: dict[str, Any]) -> "TaskCreateResult":
        return cls(
            task_id=data["taskId"],
            goal_version=data["goalVersion"],
            task_rev=data["taskRev"],
            phase=data["phase"],
            command_id=data["commandId"],
        )


@dataclass(frozen=True)
class IssueTaskResult:
    """Result of an idempotent external-issue task intake."""

    duplicate: bool
    response: dict[str, Any]

    def to_wire(self) -> dict[str, Any]:
        return json.loads(json.dumps(self.response))


@dataclass(frozen=True)
class ClaimResult:
    task_id: str
    command_id: str
    run_id: str
    epoch: int
    holder: str
    expires_at: datetime
    lease_less: bool = False
    activation_ref: str | None = None
    project_id: str | None = None

    def to_wire(self) -> dict[str, Any]:
        expires = _iso(self.expires_at)
        project = (
            {"projectId": self.project_id} if self.project_id is not None else {}
        )
        if self.lease_less:
            return {
                "taskId": self.task_id,
                "commandId": self.command_id,
                "runId": self.run_id,
                "epoch": str(self.epoch),
                "expiresAt": None,
                "lease": None,
                **project,
            }
        return {
            "taskId": self.task_id,
            "commandId": self.command_id,
            "runId": self.run_id,
            "epoch": str(self.epoch),
            "expiresAt": expires,
            **project,
            **({"activationRef": self.activation_ref} if self.activation_ref else {}),
            "lease": {
                **({"activationRef": self.activation_ref} if self.activation_ref else {}),
                "taskId": self.task_id,
                "runId": self.run_id,
                "epoch": str(self.epoch),
                "holder": self.holder,
                "expiresAt": expires,
            },
        }


@dataclass(frozen=True)
class ReceiptResult:
    task_id: str
    command_id: str
    task_phase: str
    task_rev: str
    command_status: str

    def to_wire(self) -> dict[str, str]:
        return {
            "taskId": self.task_id,
            "commandId": self.command_id,
            "taskPhase": self.task_phase,
            "taskRev": self.task_rev,
            "commandStatus": self.command_status,
        }


class Connection(Protocol):
    def execute(self, sql: str, params: tuple[Any, ...] = (), /) -> Any: ...


class Reader(Protocol):
    def query_one(self, sql: str, params: tuple[Any, ...] = ()) -> Any: ...

    def query_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[Any]: ...


class TaskAccess(Protocol):
    """Access checks used by writes, performed against the same snapshot."""

    enforce_device_scope: bool

    def _assert_project_access(
        self,
        conn: Connection,
        actor: str,
        project_id: str,
        action: str,
        *,
        project_claims: frozenset[str] | None = None,
    ) -> None: ...

    def _authorize_task_access(
        self,
        conn: Connection,
        task_row: Any,
        actor: str | None,
        node_id: str | None,
        action: str,
        unauthenticated_message: str,
        *,
        project_claims: frozenset[str] | None = None,
        principal: Principal | None = None,
        allow_approver: bool = False,
    ) -> None: ...

    def _is_authorized_approver(
        self,
        conn: Connection,
        actor: str,
        project_id: str,
        principal: Principal | None,
        project_claims: frozenset[str] | None,
        *,
        action: str = "approval",
    ) -> bool: ...
