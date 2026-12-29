import Foundation
import XCTest
@testable import NodeClientCore

final class TaskControlPlannerTests: XCTestCase {
    private func fixture(
        phase: String = "RUNNING",
        rev: String = "4",
        runId: String? = "run-1",
        epoch: String? = "1",
        control: ControlCommand? = nil,
        approvals: [Approval] = []
    ) -> TaskDetail {
        makeTaskDetail(
            taskID: "task-ctrl",
            phase: phase,
            rev: rev,
            approvals: approvals,
            control: control,
            goalVersion: "1",
            currentRunId: runId,
            currentRunEpoch: epoch
        )
    }

    // MARK: - Epoch fallbacks

    func testRunEpochFallbacks() {
        XCTAssertEqual(TaskControlPlanner.runEpoch(for: fixture(epoch: "7")), "7")

        let fromControl = fixture(epoch: nil, control: makeControl(epoch: "3"))
        XCTAssertEqual(TaskControlPlanner.runEpoch(for: fromControl), "3")

        let approval = makeApproval(boundFacts: ["runId": .string("run-1"), "epoch": .string("5")])
        let fromFacts = fixture(epoch: nil, approvals: [approval])
        XCTAssertEqual(TaskControlPlanner.runEpoch(for: fromFacts), "5")

        XCTAssertNil(TaskControlPlanner.runEpoch(for: fixture(epoch: nil, control: nil, approvals: [])))
        XCTAssertNil(TaskControlPlanner.runEpoch(for: fixture(runId: nil, epoch: nil, control: nil, approvals: [])))
    }

    // MARK: - Availability

    func testAvailabilityForNormalPhases() {
        for phase in ["PREPARING", "RUNNING", "CORRECTING", "VERIFYING", "AWAITING_ACCEPTANCE"] {
            let availability = TaskControlPlanner.availability(for: fixture(phase: phase))
            XCTAssertTrue(availability.stopAllowed, phase)
            XCTAssertTrue(availability.cancelAllowed, phase)
            XCTAssertFalse(availability.replanAllowed, phase)
            XCTAssertFalse(availability.retryAllowed, phase)
            XCTAssertTrue(availability.hasNormalActions, phase)
            XCTAssertTrue(availability.hint.contains("HTTP 202"), phase)
        }

        for phase in ["HOLDING", "WAITING_DECISION"] {
            let availability = TaskControlPlanner.availability(for: fixture(phase: phase))
            XCTAssertTrue(availability.stopAllowed, phase)
            XCTAssertTrue(availability.cancelAllowed, phase)
            XCTAssertTrue(availability.replanAllowed, phase)
            XCTAssertFalse(availability.retryAllowed, phase)
            XCTAssertTrue(availability.hasNormalActions, phase)
            XCTAssertTrue(availability.hint.contains("P3"), phase)
        }

        for phase in ["QUEUED", "DONE", "CANCELLED", "BLOCKED", "FAILED"] {
            let availability = TaskControlPlanner.availability(for: fixture(phase: phase, runId: phase == "QUEUED" ? nil : "run-1"))
            XCTAssertFalse(availability.hasAnyAction, phase)
            XCTAssertFalse(availability.stopAllowed, phase)
            XCTAssertFalse(availability.replanAllowed, phase)
            XCTAssertFalse(availability.retryAllowed, phase)
        }
    }

    func testAvailabilityDisablesNormalActionsWithoutRunOrEpoch() {
        let noRun = TaskControlPlanner.availability(for: fixture(phase: "RUNNING", runId: nil))
        XCTAssertFalse(noRun.stopAllowed)
        XCTAssertFalse(noRun.replanAllowed)
        XCTAssertTrue(noRun.hasNormalActions == false)

        let noEpoch = TaskControlPlanner.availability(for: fixture(phase: "RUNNING", epoch: nil, approvals: []))
        XCTAssertTrue(noEpoch.stopAllowed, "phase allows the button, but it is disabled until the epoch is known")
        XCTAssertNil(noEpoch.epoch)
        XCTAssertTrue(noEpoch.hint.contains("Run epoch is not available"))
        XCTAssertThrowsError(try TaskControlPlanner.prepare(task: fixture(phase: "RUNNING", epoch: nil, approvals: []), kind: "REQUEST_STOP", retry: false))
    }

    func testAvailabilityWithBusyControl() {
        let pending = makeControl(id: "cmd-busy", kind: "REQUEST_STOP", status: "PENDING")
        let availability = TaskControlPlanner.availability(for: fixture(phase: "RUNNING", control: pending))
        XCTAssertEqual(availability.busyControl?.commandId, "cmd-busy")
        XCTAssertFalse(availability.retryAllowed)
        XCTAssertTrue(availability.hint.contains("already in progress"))
        XCTAssertThrowsError(try TaskControlPlanner.prepare(task: fixture(phase: "RUNNING", control: pending), kind: "CANCEL_RUN", retry: false)) { error in
            XCTAssertTrue((error as? ClientError)?.message.contains("already PENDING") ?? false)
        }
    }

    func testStoppingAvailabilityWithoutControlOffersRetry() {
        let availability = TaskControlPlanner.availability(for: fixture(phase: "STOPPING", control: nil))
        XCTAssertFalse(availability.stopAllowed)
        XCTAssertFalse(availability.replanAllowed)
        XCTAssertTrue(availability.retryAllowed)
        XCTAssertNil(availability.retryControl)
        XCTAssertNil(availability.defaultRetryKind)
        XCTAssertTrue(availability.stateText.contains("not cancelled"))
        XCTAssertTrue(availability.stateText.contains("Retry stop/cancel is available"))
        XCTAssertTrue(availability.hint.contains("choose Retry stop or Retry cancel"))
        XCTAssertTrue(availability.hint.contains("LEASE_EXPIRED"))
    }

    func testStoppingAvailabilityWithPendingControlBlocksRetry() {
        let pending = makeControl(id: "cmd-wait", kind: "REQUEST_STOP", status: "PENDING")
        let availability = TaskControlPlanner.availability(for: fixture(phase: "STOPPING", control: pending))
        XCTAssertFalse(availability.retryAllowed)
        XCTAssertEqual(availability.busyControl?.commandId, "cmd-wait")
        XCTAssertTrue(availability.stateText.contains("waiting for the node to confirm"))
        XCTAssertTrue(availability.stateText.contains("not cancelled yet"))
        XCTAssertTrue(availability.hint.contains("Retry is disabled"))
        XCTAssertThrowsError(try TaskControlPlanner.prepare(task: fixture(phase: "STOPPING", control: pending), kind: "REQUEST_STOP", retry: true))
    }

    func testStoppingAvailabilityWithDegradedControlsOffersMatchingDefaultRetry() {
        for status in ["UNSUPPORTED", "REJECTED", "UNKNOWN", "EXPIRED"] {
            for kind in ["REQUEST_STOP", "CANCEL_RUN"] {
                let degraded = makeControl(
                    id: "cmd-degraded",
                    kind: kind,
                    status: status,
                    receipt: ControlReceipt(receiptSeq: "1", status: status, reason: "test")
                )
                let availability = TaskControlPlanner.availability(for: fixture(phase: "STOPPING", control: degraded))
                XCTAssertTrue(availability.retryAllowed, "\(status)/\(kind)")
                XCTAssertEqual(availability.retryControl?.commandId, "cmd-degraded")
                XCTAssertEqual(availability.defaultRetryKind, kind)
                XCTAssertTrue(availability.stateText.contains(status))
                XCTAssertTrue(availability.stateText.contains("not cancelled"))
                XCTAssertTrue(availability.hint.contains("Default retry"))
                XCTAssertTrue(availability.hint.contains("not in a degraded terminal state") == false)
            }
        }
    }

    func testStoppingWithNonDegradedLatestControlDoesNotOfferRetry() {
        let applied = makeControl(id: "cmd-applied", kind: "CANCEL_RUN", status: "APPLIED")
        let availability = TaskControlPlanner.availability(for: fixture(phase: "STOPPING", control: applied))
        XCTAssertFalse(availability.retryAllowed)
        XCTAssertFalse(availability.hasAnyAction)
        XCTAssertTrue(availability.stateText.contains("not cancelled yet"))
        XCTAssertTrue(availability.hint.contains("no retry is available"))
    }

    func testStoppingWithDegradedReplanControlOffersBothRetriesWithoutDefault() {
        let degraded = makeControl(id: "cmd-replan", kind: "REQUEST_REPLAN", status: "UNKNOWN")
        let availability = TaskControlPlanner.availability(for: fixture(phase: "STOPPING", control: degraded))
        XCTAssertTrue(availability.retryAllowed)
        XCTAssertNil(availability.defaultRetryKind)
        XCTAssertTrue(availability.hint.contains("Choose Retry stop or Retry cancel"))
    }

    func testWaitingDecisionWithPendingReplanControlIsBusyAndExplainsState() {
        let pending = makeControl(id: "cmd-replan", kind: "REQUEST_REPLAN", status: "PENDING")
        let availability = TaskControlPlanner.availability(for: fixture(phase: "WAITING_DECISION", control: pending))
        XCTAssertEqual(availability.busyControl?.commandId, "cmd-replan")
        XCTAssertTrue(availability.replanAllowed, "button visibility remains; prepare blocks while busy")
        XCTAssertTrue(availability.stateText.contains("replan command queued"))
        XCTAssertTrue(availability.stateText.contains("Pending approvals were superseded"))
        XCTAssertTrue(availability.hint.contains("already in progress"))
        XCTAssertThrowsError(try TaskControlPlanner.prepare(task: fixture(phase: "WAITING_DECISION", control: pending), kind: "REQUEST_REPLAN", retry: false))
    }

    func testWaitingDecisionWithAppliedReplanControlExplainsP3() {
        let applied = makeControl(id: "cmd-replan", kind: "REQUEST_REPLAN", status: "APPLIED")
        let availability = TaskControlPlanner.availability(for: fixture(phase: "WAITING_DECISION", control: applied))
        XCTAssertTrue(availability.stateText.contains("replan command APPLIED"))
        XCTAssertTrue(availability.stateText.contains("revise the goal (P3)"))
        XCTAssertFalse(availability.retryAllowed)
    }

    // MARK: - Prepare normal controls

    func testPrepareRequestStopBuildsRequestConfirmationAndKey() throws {
        let task = fixture(phase: "RUNNING", rev: "6", runId: "run-2", epoch: "2")
        let preparation = try TaskControlPlanner.prepare(task: task, kind: "REQUEST_STOP", retry: false)
        XCTAssertEqual(preparation.taskID, "task-ctrl")
        XCTAssertEqual(preparation.kind, "REQUEST_STOP")
        XCTAssertFalse(preparation.retry)
        XCTAssertEqual(preparation.runId, "run-2")
        XCTAssertEqual(preparation.epoch, "2")
        XCTAssertEqual(
            preparation.request,
            TaskControlRequest(
                expectedTaskRev: "6",
                runId: "run-2",
                epoch: "2",
                kind: "REQUEST_STOP",
                reason: "native client: request stop"
            )
        )
        XCTAssertEqual(preparation.idempotencyKey, "nodeclient-control:task-ctrl:REQUEST_STOP:6:run-2:2")
        XCTAssertEqual(preparation.confirmation.title, "Request stop for task task-ctrl?")
        XCTAssertEqual(preparation.confirmation.confirmLabel, "Request stop")
        XCTAssertFalse(preparation.confirmation.isDestructive)
        XCTAssertTrue(preparation.confirmation.message.contains("NOT confirmed yet"))
        XCTAssertTrue(preparation.confirmation.message.contains("APPLIED control receipt"))
        XCTAssertTrue(preparation.confirmation.message.contains("UNSUPPORTED"))
        XCTAssertTrue(preparation.confirmation.message.contains("run run-2, epoch 2"))
        XCTAssertNil(preparation.previousControl)
    }

    func testPrepareCancelRunIsDestructiveAndUsesDistinctKey() throws {
        let task = fixture(phase: "RUNNING", rev: "6", runId: "run-2", epoch: "2")
        let preparation = try TaskControlPlanner.prepare(task: task, kind: "CANCEL_RUN", retry: false, reason: "operator cancel")
        XCTAssertEqual(preparation.request.kind, "CANCEL_RUN")
        XCTAssertEqual(preparation.request.reason, "operator cancel")
        XCTAssertEqual(preparation.idempotencyKey, "nodeclient-control:task-ctrl:CANCEL_RUN:6:run-2:2")
        XCTAssertEqual(preparation.confirmation.confirmLabel, "Cancel run")
        XCTAssertTrue(preparation.confirmation.isDestructive)
        XCTAssertTrue(preparation.confirmation.message.contains("NOT cancelled immediately"))
        XCTAssertTrue(preparation.confirmation.message.contains("CANCELLED is shown only after"))
        XCTAssertNotEqual(
            preparation.idempotencyKey,
            try TaskControlPlanner.prepare(task: task, kind: "REQUEST_STOP", retry: false).idempotencyKey
        )
    }

    func testPrepareReplanAllowedOnlyInHoldingOrWaitingDecision() throws {
        for phase in ["HOLDING", "WAITING_DECISION"] {
            let task = fixture(phase: phase, rev: "3", runId: "run-1", epoch: "1")
            let preparation = try TaskControlPlanner.prepare(task: task, kind: "REQUEST_REPLAN", retry: false)
            XCTAssertEqual(preparation.request.kind, "REQUEST_REPLAN")
            XCTAssertEqual(preparation.request.reason, "native client: replan")
            XCTAssertEqual(preparation.idempotencyKey, "nodeclient-control:task-ctrl:REQUEST_REPLAN:3:run-1:1")
            XCTAssertTrue(preparation.confirmation.message.contains("WAITING_DECISION"))
            XCTAssertTrue(preparation.confirmation.message.contains("superseded"))
            XCTAssertTrue(preparation.confirmation.message.contains("P3"))
            XCTAssertFalse(preparation.confirmation.isDestructive)
        }
        let running = fixture(phase: "RUNNING")
        XCTAssertThrowsError(try TaskControlPlanner.prepare(task: running, kind: "REQUEST_REPLAN", retry: false)) { error in
            XCTAssertTrue((error as? ClientError)?.message.contains("HOLDING or WAITING_DECISION") ?? false)
        }
    }

    func testPrepareNormalControlRejectsUnsupportedKindAndIneligiblePhase() {
        let running = fixture(phase: "RUNNING")
        XCTAssertThrowsError(try TaskControlPlanner.prepare(task: running, kind: "START_RUN", retry: false)) { error in
            XCTAssertTrue((error as? ClientError)?.message.contains("Unsupported control kind") ?? false)
        }
        let queued = fixture(phase: "QUEUED", runId: nil)
        XCTAssertThrowsError(try TaskControlPlanner.prepare(task: queued, kind: "REQUEST_STOP", retry: false))
        let cancelled = fixture(phase: "CANCELLED")
        XCTAssertThrowsError(try TaskControlPlanner.prepare(task: cancelled, kind: "CANCEL_RUN", retry: false))
        let emptyReason = fixture(phase: "RUNNING")
        XCTAssertThrowsError(try TaskControlPlanner.prepare(task: emptyReason, kind: "REQUEST_STOP", retry: false, reason: "   ")) { error in
            XCTAssertTrue((error as? ClientError)?.message.contains("reason must not be empty") ?? false)
        }
        XCTAssertThrowsError(try TaskControlPlanner.prepare(task: emptyReason, kind: "REQUEST_STOP", retry: false, reason: "bad\u{0001}reason"))
    }

    // MARK: - Prepare retry

    func testPrepareRetryStopAfterDegradedControl() throws {
        let degraded = makeControl(
            id: "cmd-degraded",
            kind: "REQUEST_STOP",
            status: "UNSUPPORTED",
            receipt: ControlReceipt(receiptSeq: "1", status: "UNSUPPORTED", reason: "native turn cancellation is not supported")
        )
        let task = fixture(phase: "STOPPING", rev: "7", runId: "run-2", epoch: "2", control: degraded)
        let preparation = try TaskControlPlanner.prepare(task: task, kind: "REQUEST_STOP", retry: true)
        XCTAssertTrue(preparation.retry)
        XCTAssertEqual(preparation.previousControl?.commandId, "cmd-degraded")
        XCTAssertEqual(
            preparation.request,
            TaskControlRequest(
                expectedTaskRev: "7",
                runId: "run-2",
                epoch: "2",
                kind: "REQUEST_STOP",
                reason: "native client: retry request stop after UNSUPPORTED"
            )
        )
        XCTAssertEqual(
            preparation.idempotencyKey,
            "nodeclient-control-retry:task-ctrl:REQUEST_STOP:7:run-2:2:cmd-degraded"
        )
        XCTAssertEqual(preparation.confirmation.title, "Retry stop for task task-ctrl?")
        XCTAssertEqual(preparation.confirmation.confirmLabel, "Retry stop")
        XCTAssertFalse(preparation.confirmation.isDestructive)
        XCTAssertTrue(preparation.confirmation.message.contains("cmd-degraded"))
        XCTAssertTrue(preparation.confirmation.message.contains("UNSUPPORTED"))
        XCTAssertTrue(preparation.confirmation.message.contains("NOT cancelled immediately"))
        XCTAssertTrue(preparation.confirmation.message.contains("APPLIED control receipt"))
        XCTAssertTrue(preparation.confirmation.message.contains("may report UNSUPPORTED again"))
        XCTAssertTrue(preparation.confirmation.message.contains("does not extend the node lease"))
    }

    func testPrepareRetryCancelAndAttemptTokenRotation() throws {
        let degraded = makeControl(id: "cmd-b", kind: "CANCEL_RUN", status: "REJECTED")
        let task = fixture(phase: "STOPPING", rev: "9", runId: "run-2", epoch: "2", control: degraded)
        let preparation = try TaskControlPlanner.prepare(task: task, kind: "CANCEL_RUN", retry: true)
        XCTAssertEqual(preparation.request.reason, "native client: retry cancel run after REJECTED")
        XCTAssertEqual(preparation.idempotencyKey, "nodeclient-control-retry:task-ctrl:CANCEL_RUN:9:run-2:2:cmd-b")
        XCTAssertEqual(preparation.confirmation.confirmLabel, "Retry cancel")
        XCTAssertTrue(preparation.confirmation.isDestructive)
        XCTAssertTrue(preparation.confirmation.message.contains("Cancel run"))
        XCTAssertTrue(preparation.confirmation.message.contains("REJECTED"))

        // Same degraded command and snapshot -> identical key (safe replay).
        XCTAssertEqual(
            preparation.idempotencyKey,
            try TaskControlPlanner.prepare(task: task, kind: "CANCEL_RUN", retry: true).idempotencyKey
        )

        // A different degraded command (e.g. a second failed retry) -> new key.
        let nextDegraded = makeControl(id: "cmd-c", kind: "CANCEL_RUN", status: "UNKNOWN")
        let next = try TaskControlPlanner.prepare(
            task: fixture(phase: "STOPPING", rev: "10", runId: "run-2", epoch: "2", control: nextDegraded),
            kind: "CANCEL_RUN",
            retry: true
        )
        XCTAssertEqual(next.previousControl?.commandId, "cmd-c")
        XCTAssertNotEqual(next.idempotencyKey, preparation.idempotencyKey)
        XCTAssertTrue(next.idempotencyKey.hasSuffix(":cmd-c"))
    }

    func testPrepareRetryWithNoLatestControlUsesNoneToken() throws {
        let task = fixture(phase: "STOPPING", rev: "5", runId: "run-1", epoch: "1", control: nil)
        let preparation = try TaskControlPlanner.prepare(task: task, kind: "REQUEST_STOP", retry: true)
        XCTAssertNil(preparation.previousControl)
        XCTAssertEqual(preparation.request.reason, "native client: retry request stop")
        XCTAssertEqual(preparation.idempotencyKey, "nodeclient-control-retry:task-ctrl:REQUEST_STOP:5:run-1:1:none")
        XCTAssertTrue(preparation.confirmation.message.contains("No latest control command details"))
    }

    func testPrepareRetryRejectsIneligibleStates() {
        // Not STOPPING.
        XCTAssertThrowsError(try TaskControlPlanner.prepare(task: fixture(phase: "RUNNING"), kind: "REQUEST_STOP", retry: true)) { error in
            XCTAssertTrue((error as? ClientError)?.message.contains("while the task is STOPPING") ?? false)
        }
        // In-flight control.
        let pending = makeControl(id: "cmd-pending", kind: "REQUEST_STOP", status: "PENDING")
        XCTAssertThrowsError(try TaskControlPlanner.prepare(task: fixture(phase: "STOPPING", control: pending), kind: "REQUEST_STOP", retry: true)) { error in
            XCTAssertTrue((error as? ClientError)?.message.contains("already PENDING") ?? false)
        }
        // Non-degraded latest control.
        let applied = makeControl(id: "cmd-applied", kind: "REQUEST_STOP", status: "APPLIED")
        XCTAssertThrowsError(try TaskControlPlanner.prepare(task: fixture(phase: "STOPPING", control: applied), kind: "REQUEST_STOP", retry: true))
        // Retry replan is not a thing.
        let degraded = makeControl(id: "cmd-degraded", kind: "REQUEST_STOP", status: "UNSUPPORTED")
        XCTAssertThrowsError(try TaskControlPlanner.prepare(task: fixture(phase: "STOPPING", control: degraded), kind: "REQUEST_REPLAN", retry: true)) { error in
            XCTAssertTrue((error as? ClientError)?.message.contains("only available for REQUEST_STOP or CANCEL_RUN") ?? false)
        }
        // Missing epoch.
        let noEpoch = fixture(phase: "STOPPING", epoch: nil)
        XCTAssertThrowsError(try TaskControlPlanner.prepare(task: noEpoch, kind: "CANCEL_RUN", retry: true))
    }

    // MARK: - Outcomes

    private func accepted(
        kind: String,
        phase: String = "STOPPING",
        status: String = "PENDING",
        commandId: String = "cmd-new",
        rev: String = "8"
    ) -> TaskCommandAccepted {
        TaskCommandAccepted(
            taskId: "task-ctrl",
            commandId: commandId,
            kind: kind,
            status: status,
            phase: phase,
            taskRev: rev,
            commandUrl: "/v1/commands/\(commandId)"
        )
    }

    func testOutcomeForStopNeverClaimsCancelled() {
        let task = fixture(phase: "RUNNING", rev: "6", runId: "run-2", epoch: "2")
        let outcome = TaskControlPlanner.outcome(
            for: accepted(kind: "REQUEST_STOP"),
            originalTask: task,
            kind: "REQUEST_STOP",
            retry: false,
            previousControl: nil
        )
        XCTAssertEqual(outcome.tone, .pending)
        XCTAssertEqual(outcome.title, "Stop requested — awaiting node confirmation")
        XCTAssertTrue(outcome.message.contains("STOPPING"))
        XCTAssertTrue(outcome.message.contains("NOT cancelled until the node returns an APPLIED control receipt"))
        XCTAssertTrue(outcome.message.contains("UNSUPPORTED"))
        XCTAssertTrue(outcome.message.contains("HTTP 202 only queued the command"))
        XCTAssertTrue(outcome.message.contains("run run-2 (epoch 2)"))
        XCTAssertFalse(outcome.message.contains("Task is CANCELLED"))
        XCTAssertFalse(outcome.message.contains("Cancelled successfully"))
    }

    func testOutcomeForCancelSaysNotCancelledYet() {
        let task = fixture(phase: "AWAITING_ACCEPTANCE", rev: "6", runId: "run-2", epoch: "2")
        let outcome = TaskControlPlanner.outcome(
            for: accepted(kind: "CANCEL_RUN"),
            originalTask: task,
            kind: "CANCEL_RUN",
            retry: false,
            previousControl: nil
        )
        XCTAssertEqual(outcome.title, "Cancel requested — not cancelled yet")
        XCTAssertTrue(outcome.message.contains("NOT cancelled until the node returns an APPLIED control receipt"))
        XCTAssertFalse(outcome.message.contains("Task is CANCELLED"))
    }

    func testOutcomeForReplanKeepsWaitingDecisionAndPointsToP3() {
        let task = fixture(phase: "WAITING_DECISION", rev: "6", runId: "run-2", epoch: "2")
        let outcome = TaskControlPlanner.outcome(
            for: accepted(kind: "REQUEST_REPLAN", phase: "WAITING_DECISION"),
            originalTask: task,
            kind: "REQUEST_REPLAN",
            retry: false,
            previousControl: nil
        )
        XCTAssertEqual(outcome.tone, .pending)
        XCTAssertEqual(outcome.title, "Replan requested — waiting for node confirmation")
        XCTAssertTrue(outcome.message.contains("WAITING_DECISION"))
        XCTAssertTrue(outcome.message.contains("superseded"))
        XCTAssertTrue(outcome.message.contains("P3"))
        XCTAssertTrue(outcome.message.contains("START_RUN"))
        XCTAssertFalse(outcome.message.contains("CANCELLED"))
    }

    func testOutcomeForRetryKeepsStoppingAndMentionsPreviousControl() {
        let task = fixture(phase: "STOPPING", rev: "7", runId: "run-2", epoch: "2")
        let previous = makeControl(id: "cmd-degraded", kind: "REQUEST_STOP", status: "UNSUPPORTED")
        let outcome = TaskControlPlanner.outcome(
            for: accepted(kind: "REQUEST_STOP", commandId: "cmd-retry", rev: "8"),
            originalTask: task,
            kind: "REQUEST_STOP",
            retry: true,
            previousControl: previous
        )
        XCTAssertEqual(outcome.tone, .pending)
        XCTAssertEqual(outcome.title, "Retry queued — task remains STOPPING")
        XCTAssertTrue(outcome.message.contains("cmd-degraded"))
        XCTAssertTrue(outcome.message.contains("UNSUPPORTED"))
        XCTAssertTrue(outcome.message.contains("cmd-retry"))
        XCTAssertTrue(outcome.message.contains("NOT cancelled until the node returns an APPLIED control receipt"))
        XCTAssertTrue(outcome.message.contains("may report UNSUPPORTED again"))
        XCTAssertTrue(outcome.message.contains("does not extend the node lease"))
        XCTAssertFalse(outcome.message.contains("Task is CANCELLED"))
    }

    func testOutcomeFollowsServerWhenServerReportsCancelled() {
        let task = fixture(phase: "STOPPING", rev: "7", runId: "run-2", epoch: "2")
        let outcome = TaskControlPlanner.outcome(
            for: accepted(kind: "CANCEL_RUN", phase: "CANCELLED", commandId: "cmd-applied"),
            originalTask: task,
            kind: "CANCEL_RUN",
            retry: false,
            previousControl: nil
        )
        XCTAssertEqual(outcome.tone, .success)
        XCTAssertEqual(outcome.title, "Cancellation reported by server")
        XCTAssertTrue(outcome.message.contains("server reports task phase CANCELLED"))
        XCTAssertTrue(outcome.message.contains("refresh to confirm"))
    }

    // MARK: - Failure mapping

    func testFailureMapping() {
        func failure(_ code: String, status: Int = 409, retry: Bool = false) -> MutationFailure {
            let kind: ClientError.Kind
            switch status {
            case 403: kind = .forbidden
            case 500..<600: kind = .server
            default: kind = .conflict
            }
            return TaskControlPlanner.failure(
                for: ClientError(kind: kind, status: status, code: code, message: "server"),
                retry: retry
            )
        }

        let rev = failure("REV_CONFLICT")
        XCTAssertTrue(rev.message.contains("REV_CONFLICT"))
        XCTAssertTrue(rev.shouldRefresh)

        let state = failure("INVALID_TASK_STATE")
        XCTAssertTrue(state.message.contains("not allowed in the current task phase"))
        XCTAssertTrue(state.shouldRefresh)
        let retryState = failure("INVALID_TASK_STATE", retry: true)
        XCTAssertEqual(retryState.title, "Retry not queued")
        XCTAssertTrue(retryState.message.contains("Retry is not allowed"))

        for code in ["CONTROL_IN_PROGRESS", "CONTROL_NOT_RETRYABLE", "NO_ACTIVE_RUN", "RUN_CONFLICT", "EPOCH_STALE", "KEY_REUSED"] {
            let mapped = failure(code)
            XCTAssertTrue(mapped.message.contains(code), code)
            XCTAssertTrue(mapped.shouldRefresh, code)
        }

        let forbidden = failure("FORBIDDEN", status: 403)
        XCTAssertTrue(forbidden.message.contains("Not authorized for task control"))
        XCTAssertFalse(forbidden.shouldRefresh)

        let generic = failure("INTERNAL", status: 500)
        XCTAssertEqual(generic.title, "Control not queued")
        XCTAssertFalse(generic.shouldRefresh)
        XCTAssertEqual(generic.message, "HTTP 500 INTERNAL: server")
    }

    func testTaskControlKindHelpers() {
        XCTAssertEqual(TaskControlKind.requestStop.label, "Request stop")
        XCTAssertEqual(TaskControlKind.cancelRun.label, "Cancel run")
        XCTAssertEqual(TaskControlKind.requestReplan.label, "Replan")
        XCTAssertTrue(TaskControlKind.requestStop.isStopOrCancel)
        XCTAssertTrue(TaskControlKind.cancelRun.isStopOrCancel)
        XCTAssertFalse(TaskControlKind.requestReplan.isStopOrCancel)
        XCTAssertEqual(TaskControlKind.requestStop.defaultReason, "native client: request stop")
        XCTAssertEqual(TaskControlPlanner.retryLabel("REQUEST_STOP"), "Retry stop")
        XCTAssertEqual(TaskControlPlanner.retryLabel("CANCEL_RUN"), "Retry cancel")
    }

    func testSteerLatestIsIgnoredByHardControlAvailabilityAndRetry() throws {
        let pendingSteer = makeControl(id: "cmd-steer-1", kind: "STEER_RUN", status: "PENDING", instruction: "go")
        let running = fixture(phase: "RUNNING", control: pendingSteer)
        let availability = TaskControlPlanner.availability(for: running)
        XCTAssertNil(availability.busyControl, "a pending STEER_RUN must not be treated as a hard busy control")
        XCTAssertNil(availability.latestControl, "hard latest excludes STEER_RUN")
        XCTAssertTrue(availability.stopAllowed)
        XCTAssertTrue(availability.cancelAllowed)
        XCTAssertTrue(availability.hint.contains("Steer command cmd-steer-1 (PENDING) is awaiting node delivery"))
        let prepared = try TaskControlPlanner.prepare(task: running, kind: "REQUEST_STOP", retry: false)
        XCTAssertEqual(prepared.idempotencyKey, "nodeclient-control:task-ctrl:REQUEST_STOP:4:run-1:1")
        XCTAssertEqual(TaskControlPlanner.latestSteerControl(for: running)?.commandId, "cmd-steer-1")
        XCTAssertNil(TaskControlPlanner.latestHardControl(for: running))
        XCTAssertEqual(TaskControlPlanner.activeControl(for: running)?.commandId, "cmd-steer-1")
        XCTAssertNil(TaskControlPlanner.hardActiveControl(for: running))

        let stoppingSteer = fixture(phase: "STOPPING", control: pendingSteer)
        let retry = TaskControlPlanner.availability(for: stoppingSteer)
        XCTAssertTrue(retry.retryAllowed, "STOPPING retry ignores STEER_RUN and sees no hard control")
        XCTAssertNil(retry.busyControl)
        XCTAssertNil(retry.retryControl)
        let retryPrep = try TaskControlPlanner.prepare(task: stoppingSteer, kind: "CANCEL_RUN", retry: true)
        XCTAssertEqual(retryPrep.idempotencyKey, "nodeclient-control-retry:task-ctrl:CANCEL_RUN:4:run-1:1:none")
    }

    func testHardPlannerRejectsSteerAndKindHelpersCoverSteer() {
        let running = fixture(phase: "RUNNING")
        XCTAssertThrowsError(try TaskControlPlanner.prepare(task: running, kind: "STEER_RUN", retry: false)) { error in
            XCTAssertTrue((error as? ClientError)?.message.contains("planned by the steer planner") ?? false)
        }
        XCTAssertEqual(TaskControlKind.steerRun.label, "Steer active turn")
        XCTAssertEqual(TaskControlKind.steerRun.defaultReason, "native client: steer active turn")
        XCTAssertFalse(TaskControlKind.steerRun.isStopOrCancel)
        XCTAssertFalse(TaskControlKind.steerRun.isHardControl)
        XCTAssertTrue(TaskControlKind.requestStop.isHardControl)
        XCTAssertEqual(TaskControlKind.hardKinds, [.requestStop, .cancelRun, .requestReplan])
        XCTAssertEqual(TaskControlPlanner.hardKinds, ["REQUEST_STOP", "CANCEL_RUN", "REQUEST_REPLAN"])
    }
}
