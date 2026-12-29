import unittest

from node.core.domain.model import (
    InvalidTransition,
    RevisionConflict,
    Task,
    TaskPhase,
    TaskStateMachine,
)


def new_task() -> Task:
    return Task(
        task_id="T42",
        project_id="P9",
        creator="actor:U7",
        client_task_id="mobile-draft-81",
        goal_version="G1",
    )


class TaskStateMachineTests(unittest.TestCase):
    def test_happy_path_matches_t42_version_ledger(self):
        task = new_task()
        self.assertEqual(task.phase, TaskPhase.QUEUED)
        self.assertEqual(task.rev, 1)

        TaskStateMachine.transition(task, TaskPhase.PREPARING)
        TaskStateMachine.transition(task, TaskPhase.RUNNING)
        TaskStateMachine.transition(task, TaskPhase.HOLDING)
        TaskStateMachine.transition(task, TaskPhase.WAITING_DECISION)
        TaskStateMachine.transition(task, TaskPhase.CORRECTING)
        TaskStateMachine.transition(task, TaskPhase.RUNNING)
        TaskStateMachine.transition(task, TaskPhase.VERIFYING)
        TaskStateMachine.transition(task, TaskPhase.AWAITING_ACCEPTANCE)
        TaskStateMachine.transition(task, TaskPhase.DONE)

        self.assertEqual(task.phase, TaskPhase.DONE)
        self.assertEqual(task.rev, 10)
        self.assertTrue(task.is_terminal)

    def test_illegal_transition_is_rejected(self):
        task = new_task()
        with self.assertRaises(InvalidTransition):
            TaskStateMachine.transition(task, TaskPhase.DONE)
        self.assertEqual(task.phase, TaskPhase.QUEUED)
        self.assertEqual(task.rev, 1)

    def test_expected_revision_is_checked(self):
        task = new_task()
        with self.assertRaises(RevisionConflict):
            TaskStateMachine.transition(
                task,
                TaskPhase.PREPARING,
                expected_rev=0,
            )
        self.assertEqual(task.phase, TaskPhase.QUEUED)
        self.assertEqual(task.rev, 1)

    def test_block_and_reconcile(self):
        task = new_task()
        TaskStateMachine.transition(task, TaskPhase.PREPARING)
        TaskStateMachine.transition(task, TaskPhase.RUNNING)
        TaskStateMachine.block(task)
        self.assertEqual(task.phase, TaskPhase.BLOCKED)
        TaskStateMachine.transition(task, TaskPhase.PREPARING)
        self.assertEqual(task.phase, TaskPhase.PREPARING)

    def test_blocked_task_can_be_cancelled(self):
        task = new_task()
        TaskStateMachine.transition(task, TaskPhase.PREPARING)
        TaskStateMachine.transition(task, TaskPhase.RUNNING)
        TaskStateMachine.block(task)
        self.assertEqual(task.phase, TaskPhase.BLOCKED)
        TaskStateMachine.request_stop(task)
        self.assertEqual(task.phase, TaskPhase.STOPPING)
        TaskStateMachine.confirm_cancelled(task)
        self.assertEqual(task.phase, TaskPhase.CANCELLED)
        self.assertTrue(task.is_terminal)

    def test_stop_then_cancel(self):
        task = new_task()
        TaskStateMachine.transition(task, TaskPhase.PREPARING)
        TaskStateMachine.transition(task, TaskPhase.RUNNING)
        TaskStateMachine.request_stop(task)
        self.assertEqual(task.phase, TaskPhase.STOPPING)
        TaskStateMachine.confirm_cancelled(task)
        self.assertEqual(task.phase, TaskPhase.CANCELLED)
        self.assertTrue(task.is_terminal)

    def test_queued_task_can_cancel_directly(self):
        task = new_task()
        TaskStateMachine.confirm_cancelled(task)
        self.assertEqual(task.phase, TaskPhase.CANCELLED)

    def test_done_task_cannot_transition(self):
        task = new_task()
        task.phase = TaskPhase.DONE
        task.rev = 10
        with self.assertRaises(InvalidTransition):
            TaskStateMachine.transition(task, TaskPhase.RUNNING)
        with self.assertRaises(InvalidTransition):
            TaskStateMachine.block(task)

    def test_replan_is_a_business_change(self):
        task = new_task()
        TaskStateMachine.transition(task, TaskPhase.PREPARING)
        TaskStateMachine.transition(task, TaskPhase.RUNNING)
        TaskStateMachine.transition(task, TaskPhase.HOLDING)
        TaskStateMachine.transition(task, TaskPhase.WAITING_DECISION)
        rev = task.rev
        TaskStateMachine.transition(task, TaskPhase.WAITING_DECISION)
        self.assertEqual(task.phase, TaskPhase.WAITING_DECISION)
        self.assertEqual(task.rev, rev + 1)

    def test_goal_revision_from_holding_returns_to_queue(self):
        task = new_task()
        TaskStateMachine.transition(task, TaskPhase.PREPARING)
        TaskStateMachine.transition(task, TaskPhase.RUNNING)
        TaskStateMachine.transition(task, TaskPhase.HOLDING)
        rev = task.rev
        task.goal_version = "2"
        task.current_run_id = None
        TaskStateMachine.transition(task, TaskPhase.QUEUED)
        self.assertEqual(task.phase, TaskPhase.QUEUED)
        self.assertEqual(task.rev, rev + 1)
        self.assertEqual(task.goal_version, "2")
        self.assertIsNone(task.current_run_id)

    def test_revision_must_be_positive(self):
        with self.assertRaises(ValueError):
            Task(
                task_id="T42",
                project_id="P9",
                creator="actor:U7",
                client_task_id="mobile-draft-81",
                goal_version="G1",
                rev=0,
            )


if __name__ == "__main__":
    unittest.main()
