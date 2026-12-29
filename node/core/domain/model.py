"""AgentConsistency 1.0 domain model.

The module deliberately has no database, HTTP, harness SDK or UI imports.
Phase-1 runs in Python; the same entities, invariants and state transitions
are intended to be portable to the later Rust implementation.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import ClassVar


class TaskPhase(str, Enum):
    QUEUED = "QUEUED"
    PREPARING = "PREPARING"
    RUNNING = "RUNNING"
    HOLDING = "HOLDING"
    WAITING_DECISION = "WAITING_DECISION"
    CORRECTING = "CORRECTING"
    VERIFYING = "VERIFYING"
    AWAITING_ACCEPTANCE = "AWAITING_ACCEPTANCE"
    DONE = "DONE"
    BLOCKED = "BLOCKED"
    STOPPING = "STOPPING"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"


class CommandStatus(str, Enum):
    PENDING = "PENDING"
    DELIVERED = "DELIVERED"
    ACCEPTED = "ACCEPTED"
    APPLIED = "APPLIED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    UNKNOWN = "UNKNOWN"


class ApprovalState(str, Enum):
    PENDING = "PENDING"
    DECIDED = "DECIDED"
    EXPIRED = "EXPIRED"
    SUPERSEDED = "SUPERSEDED"
    REVOKED = "REVOKED"


class ToolCallStatus(str, Enum):
    PROPOSED = "PROPOSED"
    DENIED = "DENIED"
    STARTED = "STARTED"
    RETURNED = "RETURNED"
    ERROR = "ERROR"
    UNKNOWN = "UNKNOWN"


class StepAttemptState(str, Enum):
    READY = "READY"
    ACTIVE = "ACTIVE"
    WAITING = "WAITING"
    PASSED = "PASSED"
    FAILED = "FAILED"
    INVALIDATED = "INVALIDATED"
    SKIPPED = "SKIPPED"


class Effect(str, Enum):
    NONE_CONFIRMED = "NONE_CONFIRMED"
    CHANGED = "CHANGED"
    UNKNOWN = "UNKNOWN"


class TaskEvent(str, Enum):
    LEASE_GRANTED = "lease_granted"
    SESSION_READY = "session_ready"
    HOLD_FOR_INSPECTION = "hold_for_inspection"
    SCENE_STABLE = "scene_stable"
    CORRECT_WITHIN_SCOPE = "correct_within_scope"
    REPLAN = "replan"
    NEW_GOAL_VERSION = "new_goal_version"
    NEW_TURN_CONFIRMED = "new_turn_confirmed"
    CANDIDATE_FROZEN = "candidate_frozen"
    SAME_SCOPE_REWORK = "same_scope_rework"
    REQUIRED_ITEMS_READY = "required_items_ready"
    RETURN_FOR_MODIFICATION = "return_for_modification"
    ACCEPTED = "accepted"
    RECONCILED_RETRY = "reconciled_retry"


class TaskStateError(Exception):
    """Base error for illegal task state changes."""


class InvalidTransition(TaskStateError):
    def __init__(self, current: TaskPhase, target: TaskPhase):
        super().__init__(f"illegal task transition: {current.value} -> {target.value}")
        self.current = current
        self.target = target


class RevisionConflict(TaskStateError):
    def __init__(self, expected: int, actual: int):
        super().__init__(f"task revision conflict: expected {expected}, actual {actual}")
        self.expected = expected
        self.actual = actual


@dataclass(slots=True)
class Task:
    """Task aggregate.

    ``rev`` is an internal integer. The API transports it as a non-negative
    integer string to avoid cross-language precision loss.
    """

    task_id: str
    project_id: str
    creator: str
    client_task_id: str
    goal_version: str
    phase: TaskPhase = TaskPhase.QUEUED
    rev: int = 1
    current_run_id: str | None = None

    def __post_init__(self) -> None:
        if not self.task_id:
            raise ValueError("task_id must not be empty")
        if self.rev < 1:
            raise ValueError("rev must be >= 1")

    @property
    def rev_str(self) -> str:
        return str(self.rev)

    @property
    def is_terminal(self) -> bool:
        return self.phase in {TaskPhase.DONE, TaskPhase.CANCELLED, TaskPhase.FAILED}

    @property
    def is_active(self) -> bool:
        return not self.is_terminal and self.phase is not TaskPhase.QUEUED


class TaskStateMachine:
    """Task lifecycle from the 05-Domain chapter.

    The machine is deliberately conservative: unknown transitions are errors,
    every successful business transition increments ``rev``, and a caller may
    supply the revision it observed for optimistic concurrency control.
    """

    MAIN: ClassVar[dict[tuple[TaskPhase, TaskPhase], TaskEvent]] = {
        (TaskPhase.QUEUED, TaskPhase.PREPARING): TaskEvent.LEASE_GRANTED,
        (TaskPhase.PREPARING, TaskPhase.RUNNING): TaskEvent.SESSION_READY,
        (TaskPhase.RUNNING, TaskPhase.HOLDING): TaskEvent.HOLD_FOR_INSPECTION,
        (TaskPhase.HOLDING, TaskPhase.QUEUED): TaskEvent.NEW_GOAL_VERSION,
        (TaskPhase.HOLDING, TaskPhase.WAITING_DECISION): TaskEvent.SCENE_STABLE,
        (TaskPhase.WAITING_DECISION, TaskPhase.CORRECTING): TaskEvent.CORRECT_WITHIN_SCOPE,
        (TaskPhase.WAITING_DECISION, TaskPhase.QUEUED): TaskEvent.NEW_GOAL_VERSION,
        (TaskPhase.WAITING_DECISION, TaskPhase.WAITING_DECISION): TaskEvent.REPLAN,
        (TaskPhase.CORRECTING, TaskPhase.RUNNING): TaskEvent.NEW_TURN_CONFIRMED,
        (TaskPhase.RUNNING, TaskPhase.VERIFYING): TaskEvent.CANDIDATE_FROZEN,
        (TaskPhase.VERIFYING, TaskPhase.QUEUED): TaskEvent.NEW_GOAL_VERSION,
        (TaskPhase.AWAITING_ACCEPTANCE, TaskPhase.QUEUED): TaskEvent.NEW_GOAL_VERSION,
        (TaskPhase.VERIFYING, TaskPhase.RUNNING): TaskEvent.SAME_SCOPE_REWORK,
        (TaskPhase.VERIFYING, TaskPhase.AWAITING_ACCEPTANCE): TaskEvent.REQUIRED_ITEMS_READY,
        (TaskPhase.AWAITING_ACCEPTANCE, TaskPhase.RUNNING): TaskEvent.RETURN_FOR_MODIFICATION,
        (TaskPhase.AWAITING_ACCEPTANCE, TaskPhase.DONE): TaskEvent.ACCEPTED,
        (TaskPhase.BLOCKED, TaskPhase.PREPARING): TaskEvent.RECONCILED_RETRY,
    }

    BLOCKABLE: ClassVar[frozenset[TaskPhase]] = frozenset(
        {
            TaskPhase.QUEUED,
            TaskPhase.PREPARING,
            TaskPhase.RUNNING,
            TaskPhase.HOLDING,
            TaskPhase.WAITING_DECISION,
            TaskPhase.CORRECTING,
            TaskPhase.VERIFYING,
            TaskPhase.AWAITING_ACCEPTANCE,
        }
    )

    STOPPABLE: ClassVar[frozenset[TaskPhase]] = frozenset(
        {
            TaskPhase.PREPARING,
            TaskPhase.RUNNING,
            TaskPhase.HOLDING,
            TaskPhase.WAITING_DECISION,
            TaskPhase.CORRECTING,
            TaskPhase.VERIFYING,
            TaskPhase.AWAITING_ACCEPTANCE,
            # A BLOCKED task is a dead-end for normal driving; the operator
            # must be able to cancel it explicitly (P4 cancel + lease release)
            # so it cannot hold a node or sit unresolved forever.
            TaskPhase.BLOCKED,
        }
    )

    FAILABLE: ClassVar[frozenset[TaskPhase]] = frozenset(
        {
            TaskPhase.PREPARING,
            TaskPhase.RUNNING,
            TaskPhase.HOLDING,
            TaskPhase.WAITING_DECISION,
            TaskPhase.CORRECTING,
            TaskPhase.VERIFYING,
            TaskPhase.AWAITING_ACCEPTANCE,
            TaskPhase.STOPPING,
            TaskPhase.BLOCKED,
        }
    )

    @classmethod
    def transition(
        cls,
        task: Task,
        target: TaskPhase,
        *,
        expected_rev: int | None = None,
    ) -> Task:
        if expected_rev is not None and expected_rev != task.rev:
            raise RevisionConflict(expected_rev, task.rev)
        if (task.phase, target) not in cls.MAIN:
            raise InvalidTransition(task.phase, target)
        task.phase = target
        task.rev += 1
        return task

    @classmethod
    def block(
        cls,
        task: Task,
        *,
        expected_rev: int | None = None,
    ) -> Task:
        if expected_rev is not None and expected_rev != task.rev:
            raise RevisionConflict(expected_rev, task.rev)
        if task.phase not in cls.BLOCKABLE:
            raise InvalidTransition(task.phase, TaskPhase.BLOCKED)
        task.phase = TaskPhase.BLOCKED
        task.rev += 1
        return task

    @classmethod
    def request_stop(
        cls,
        task: Task,
        *,
        expected_rev: int | None = None,
    ) -> Task:
        if expected_rev is not None and expected_rev != task.rev:
            raise RevisionConflict(expected_rev, task.rev)
        if task.phase not in cls.STOPPABLE:
            raise InvalidTransition(task.phase, TaskPhase.STOPPING)
        task.phase = TaskPhase.STOPPING
        task.rev += 1
        return task

    @classmethod
    def confirm_cancelled(
        cls,
        task: Task,
        *,
        expected_rev: int | None = None,
    ) -> Task:
        if expected_rev is not None and expected_rev != task.rev:
            raise RevisionConflict(expected_rev, task.rev)
        if task.phase is TaskPhase.QUEUED:
            task.phase = TaskPhase.CANCELLED
            task.rev += 1
            return task
        if task.phase is not TaskPhase.STOPPING:
            raise InvalidTransition(task.phase, TaskPhase.CANCELLED)
        task.phase = TaskPhase.CANCELLED
        task.rev += 1
        return task

    @classmethod
    def fail(
        cls,
        task: Task,
        *,
        expected_rev: int | None = None,
    ) -> Task:
        if expected_rev is not None and expected_rev != task.rev:
            raise RevisionConflict(expected_rev, task.rev)
        if task.phase not in cls.FAILABLE:
            raise InvalidTransition(task.phase, TaskPhase.FAILED)
        task.phase = TaskPhase.FAILED
        task.rev += 1
        return task
