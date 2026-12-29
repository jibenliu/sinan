import Foundation
import XCTest
@testable import NodeClientCore

final class GoalRevisionTests: XCTestCase {
    private func holdingTask(rev: String = "5", goalVersion: String = "2", phase: String = "HOLDING") -> TaskDetail {
        makeTaskDetail(taskID: "task-9", phase: phase, rev: rev, approvals: [], goalVersion: goalVersion)
    }

    private func revisionDraft(
        task: TaskDetail,
        rev: String? = nil,
        parent: String? = nil,
        reason: String = "tighten scope for review",
        goalText: String? = nil
    ) -> GoalRevisionDraft {
        GoalRevisionDraft(
            taskID: task.taskId,
            expectedTaskRev: rev ?? task.rev,
            parentGoalVersion: parent ?? task.goalVersion,
            reason: reason,
            goalText: goalText ?? GoalText.prettyJSON(task.goal ?? GoalText.sample())
        )
    }

    // MARK: - Prefill / eligibility

    func testDraftPrefillsFromCurrentTaskSnapshot() {
        var goal = GoalText.sample()
        goal.instructionRef = "Updated instruction"
        let task = makeTaskDetail(taskID: "task-9", phase: "HOLDING", rev: "7", approvals: [], goal: goal, goalVersion: "3")
        let draft = GoalRevisionDraft(task: task)
        XCTAssertEqual(draft.taskID, "task-9")
        XCTAssertEqual(draft.expectedTaskRev, "7")
        XCTAssertEqual(draft.parentGoalVersion, "3")
        XCTAssertEqual(draft.reason, "")
        XCTAssertEqual(try? GoalText.parse(draft.goalText), goal)
        XCTAssertTrue(GoalRevisionPlanner.canRevise(task: task))
    }

    func testDraftWithoutGoalFallsBackToSample() {
        let task = makeTaskDetail(phase: "WAITING_DECISION", approvals: [])
        let taskWithoutGoal = TaskDetail(
            taskId: task.taskId,
            projectId: task.projectId,
            creator: task.creator,
            clientTaskId: task.clientTaskId,
            goalVersion: "2",
            phase: "WAITING_DECISION",
            rev: "4",
            currentRunId: "run-1",
            currentRunEpoch: "1",
            latestControlCommand: nil,
            goal: nil,
            approvals: []
        )
        let draft = GoalRevisionDraft(task: taskWithoutGoal)
        XCTAssertEqual(try? GoalText.parse(draft.goalText), GoalText.sample())
        XCTAssertEqual(draft.parentGoalVersion, "2")
    }

    func testRevisionEligibilityMatchesWebPhases() {
        for phase in ["HOLDING", "WAITING_DECISION"] {
            XCTAssertTrue(GoalRevisionPlanner.canRevise(task: makeTaskDetail(phase: phase, approvals: [])), phase)
        }
        for phase in ["QUEUED", "PREPARING", "RUNNING", "CORRECTING", "VERIFYING", "AWAITING_ACCEPTANCE", "DONE", "STOPPING", "CANCELLED", "BLOCKED", "FAILED"] {
            XCTAssertFalse(GoalRevisionPlanner.canRevise(task: makeTaskDetail(phase: phase, approvals: [])), phase)
        }
    }

    // MARK: - Validation

    func testValidateAcceptsCompleteDraftInHoldingOrWaitingDecision() {
        for phase in ["HOLDING", "WAITING_DECISION"] {
            let task = holdingTask(phase: phase)
            XCTAssertEqual(GoalRevisionPlanner.validate(task: task, draft: revisionDraft(task: task)), [], phase)
        }
    }

    func testValidateReportsPhaseRevParentReasonAndGoalIssues() {
        let running = holdingTask(phase: "RUNNING")
        let phaseIssues = GoalRevisionPlanner.validate(task: running, draft: revisionDraft(task: running))
        XCTAssertTrue(phaseIssues.contains { $0.contains("HOLDING or WAITING_DECISION") })

        let task = holdingTask()
        let badRev = GoalRevisionPlanner.validate(task: task, draft: revisionDraft(task: task, rev: "-1"))
        XCTAssertTrue(badRev.contains { $0.contains("Expected task rev must be a non-negative integer") })

        let missingRev = GoalRevisionPlanner.validate(task: task, draft: revisionDraft(task: task, rev: "  "))
        XCTAssertTrue(missingRev.contains { $0.contains("Expected task rev must be a non-negative integer") })

        let missingParent = GoalRevisionPlanner.validate(task: task, draft: revisionDraft(task: task, parent: "  "))
        XCTAssertTrue(missingParent.contains { $0.contains("Parent goal version is required") })

        let missingReason = GoalRevisionPlanner.validate(task: task, draft: revisionDraft(task: task, reason: "  "))
        XCTAssertTrue(missingReason.contains { $0.contains("A reason is required") })

        let badJSON = GoalRevisionPlanner.validate(task: task, draft: revisionDraft(task: task, goalText: "{bad"))
        XCTAssertTrue(badJSON.contains { $0.contains("Goal JSON is invalid") })

        let invalidGoal = GoalRevisionPlanner.validate(
            task: task,
            draft: revisionDraft(task: task, goalText: #"{"instructionRef":"x","allow":[],"deny":[],"acceptanceRefs":[],"sourceRefs":[]}"#)
        )
        XCTAssertFalse(invalidGoal.isEmpty)

        let controlReason = GoalRevisionPlanner.validate(task: task, draft: revisionDraft(task: task, reason: "bad\u{0007}reason"))
        XCTAssertTrue(controlReason.contains { $0.contains("Reason must not contain control characters") })

        var mismatched = revisionDraft(task: task)
        mismatched.taskID = "task-other"
        let mismatch = GoalRevisionPlanner.validate(task: task, draft: mismatched)
        XCTAssertTrue(mismatch.contains { $0.contains("does not match the loaded task") })
    }

    func testValidateAllowsStaleRevAndParentForServerConflictNotices() {
        let task = holdingTask(rev: "5", goalVersion: "2")
        let stale = revisionDraft(task: task, rev: "4", parent: "1")
        XCTAssertEqual(GoalRevisionPlanner.validate(task: task, draft: stale), [], "stale snapshot values are rejected by the server as conflicts so the UI can show REV_CONFLICT / GOAL_VERSION_CONFLICT")
        let preparation = try? GoalRevisionPlanner.prepare(task: task, draft: stale)
        XCTAssertEqual(preparation?.request.expectedTaskRev, "4")
        XCTAssertEqual(preparation?.request.parentGoalVersion, "1")
    }

    // MARK: - Preparation / idempotency

    func testPrepareBuildsFullRequestAndDeterministicKey() throws {
        let task = holdingTask(rev: "5", goalVersion: "2")
        var goal = GoalText.sample()
        goal.instructionRef = "A revised instruction with a narrowed allow list"
        goal.allow = Array(goal.allow.prefix(1))
        let draft = revisionDraft(task: task, reason: "  narrow the scope  ", goalText: GoalText.prettyJSON(goal))

        let first = try GoalRevisionPlanner.prepare(task: task, draft: draft)
        let second = try GoalRevisionPlanner.prepare(task: task, draft: draft)
        XCTAssertEqual(first, second)
        XCTAssertEqual(first.taskID, "task-9")
        XCTAssertEqual(first.request.expectedTaskRev, "5")
        XCTAssertEqual(first.request.parentGoalVersion, "2")
        XCTAssertEqual(first.request.reason, "narrow the scope")
        XCTAssertEqual(first.request.goal, goal)
        XCTAssertTrue(first.idempotencyKey.hasPrefix("nodeclient-goal:task-9:5:2:"))
        XCTAssertEqual(first.idempotencyKey, second.idempotencyKey)

        // Same payload always yields the same key.
        XCTAssertEqual(
            GoalRevisionPlanner.idempotencyKey(taskID: "task-9", request: first.request),
            first.idempotencyKey
        )

        // Any payload change yields a new key.
        var changedReason = draft
        changedReason.reason = "different reason"
        let reasonPrep = try GoalRevisionPlanner.prepare(task: task, draft: changedReason)
        XCTAssertNotEqual(reasonPrep.idempotencyKey, first.idempotencyKey)

        var changedRev = draft
        changedRev.expectedTaskRev = "6"
        let revPrep = try GoalRevisionPlanner.prepare(task: task, draft: changedRev)
        XCTAssertNotEqual(revPrep.idempotencyKey, first.idempotencyKey)

        var changedParent = draft
        changedParent.parentGoalVersion = "3"
        let parentPrep = try GoalRevisionPlanner.prepare(task: task, draft: changedParent)
        XCTAssertNotEqual(parentPrep.idempotencyKey, first.idempotencyKey)

        var changedGoal = goal
        changedGoal.instructionRef = "another instruction"
        let goalPrep = try GoalRevisionPlanner.prepare(task: task, draft: revisionDraft(task: task, reason: draft.reason, goalText: GoalText.prettyJSON(changedGoal)))
        XCTAssertNotEqual(goalPrep.idempotencyKey, first.idempotencyKey)
    }

    func testPrepareThrowsForInvalidDraft() {
        let task = holdingTask()
        XCTAssertThrowsError(try GoalRevisionPlanner.prepare(task: task, draft: revisionDraft(task: task, reason: ""))) { error in
            guard let clientError = error as? ClientError else {
                return XCTFail("expected ClientError, got \(error)")
            }
            XCTAssertEqual(clientError.kind, .invalidRequest)
            XCTAssertTrue(clientError.message.contains("A reason is required"))
        }
        XCTAssertThrowsError(try GoalRevisionPlanner.prepare(task: holdingTask(phase: "RUNNING"), draft: revisionDraft(task: holdingTask(phase: "RUNNING"))))
    }

    // MARK: - Outcome / failures

    func testOutcomeReportsQueuedGoalRevisionWithoutClaimingRunStarted() {
        let accepted = GoalRevisionAccepted(
            taskId: "task-9",
            goalVersion: "3",
            previousGoalVersion: "2",
            phase: "QUEUED",
            taskRev: "6",
            commandId: "cmd-start-2"
        )
        let outcome = GoalRevisionPlanner.outcome(for: accepted, taskID: "task-9")
        XCTAssertEqual(outcome.tone, .success)
        XCTAssertEqual(outcome.title, "Goal revised to v3")
        XCTAssertEqual(outcome.previousGoalVersion, "2")
        XCTAssertTrue(outcome.message.contains("phase QUEUED"))
        XCTAssertTrue(outcome.message.contains("START_RUN command cmd-start-2 queued"))
        XCTAssertTrue(outcome.message.contains("Previous goal v2"))
        XCTAssertTrue(outcome.message.contains("superseded"))
        XCTAssertFalse(outcome.message.lowercased().contains("run started"))
    }

    func testFailureMappingForConflictsAndForbidden() {
        func failure(_ code: String, status: Int = 409, message: String = "server message") -> MutationFailure {
            let kind: ClientError.Kind
            switch status {
            case 403: kind = .forbidden
            case 500..<600: kind = .server
            default: kind = .conflict
            }
            return GoalRevisionPlanner.failure(
                for: ClientError(kind: kind, status: status, code: code, message: message)
            )
        }

        let rev = failure("REV_CONFLICT")
        XCTAssertTrue(rev.message.contains("REV_CONFLICT"))
        XCTAssertTrue(rev.message.contains("refreshed"))
        XCTAssertTrue(rev.shouldRefresh)

        let goalVersion = failure("GOAL_VERSION_CONFLICT")
        XCTAssertTrue(goalVersion.message.contains("GOAL_VERSION_CONFLICT"))
        XCTAssertTrue(goalVersion.shouldRefresh)

        let invalid = failure("INVALID_TASK_STATE")
        XCTAssertTrue(invalid.message.contains("INVALID_TASK_STATE"))
        XCTAssertTrue(invalid.message.contains("HOLDING or WAITING_DECISION"))
        XCTAssertTrue(invalid.shouldRefresh)

        let reused = failure("KEY_REUSED")
        XCTAssertTrue(reused.message.contains("KEY_REUSED"))
        XCTAssertTrue(reused.shouldRefresh)

        let forbidden = failure("FORBIDDEN", status: 403)
        XCTAssertTrue(forbidden.message.contains("FORBIDDEN"))
        XCTAssertFalse(forbidden.shouldRefresh)

        let generic = failure("INTERNAL", status: 500)
        XCTAssertEqual(generic.title, "Goal not revised")
        XCTAssertFalse(generic.shouldRefresh)

        let runMissing = failure("RUN_NOT_FOUND")
        XCTAssertTrue(runMissing.shouldRefresh)
    }
}
