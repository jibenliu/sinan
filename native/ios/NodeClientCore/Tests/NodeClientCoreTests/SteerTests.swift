import Foundation
import XCTest
@testable import NodeClientCore

final class SteerTests: XCTestCase {
    private func task(
        phase: String = "RUNNING",
        rev: String = "3",
        goalVersion: String = "1",
        runId: String? = "run-1",
        epoch: String? = "1",
        control: ControlCommand? = nil
    ) -> TaskDetail {
        makeTaskDetail(
            taskID: "task-steer",
            phase: phase,
            rev: rev,
            approvals: [],
            control: control,
            goalVersion: goalVersion,
            currentRunId: runId,
            currentRunEpoch: epoch
        )
    }

    private func steer(
        id: String = "cmd-steer-1",
        status: String = "PENDING",
        instruction: String? = "Prefer smaller edits and keep tests green.",
        receipt: ControlReceipt? = nil,
        createdAt: String? = "2026-12-23T06:00:00Z",
        runId: String? = "run-1",
        epoch: String? = "1"
    ) -> ControlCommand {
        makeControl(
            id: id,
            kind: "STEER_RUN",
            status: status,
            runId: runId,
            epoch: epoch,
            receipt: receipt,
            instruction: instruction,
            createdAt: createdAt
        )
    }

    private func accepted(
        kind: String = "STEER_RUN",
        status: String = "PENDING",
        phase: String = "RUNNING",
        taskRev: String = "3",
        commandId: String = "cmd-steer-1"
    ) -> TaskCommandAccepted {
        TaskCommandAccepted(
            taskId: "task-steer",
            commandId: commandId,
            kind: kind,
            status: status,
            phase: phase,
            taskRev: taskRev,
            commandUrl: "/v1/commands/\(commandId)"
        )
    }

    // MARK: - Availability / gating

    func testActivePhasesAllowSteerAndInactivePhasesDoNot() {
        for phase in ["PREPARING", "CORRECTING", "RUNNING"] {
            let availability = SteerPlanner.availability(for: task(phase: phase))
            XCTAssertTrue(availability.activePhase, phase)
            XCTAssertTrue(availability.canSend, phase)
            XCTAssertTrue(availability.isVisible, phase)
            XCTAssertNil(availability.hardBusy, phase)
            XCTAssertNil(availability.steerBusy, phase)
            XCTAssertTrue(availability.stateText.hasPrefix("Active turn (\(phase)) — steer is available as soft guidance."), phase)
            XCTAssertTrue(availability.note.contains("Soft guidance for the active turn only"))
            XCTAssertTrue(availability.note.contains("cannot expand permissions or override the goal, hard guard, P0 or deny rules"))
            XCTAssertTrue(availability.note.contains("F10"))
            XCTAssertTrue(availability.note.contains("queued 202 is not delivery"))
        }

        for phase in ["QUEUED", "HOLDING", "WAITING_DECISION", "VERIFYING", "AWAITING_ACCEPTANCE", "DONE", "STOPPING", "CANCELLED", "BLOCKED", "FAILED"] {
            let availability = SteerPlanner.availability(for: task(phase: phase, runId: phase == "QUEUED" ? nil : "run-1", epoch: phase == "QUEUED" ? nil : "1"))
            XCTAssertFalse(availability.activePhase, phase)
            XCTAssertFalse(availability.canSend, phase)
            XCTAssertTrue(availability.stateText.contains("steer is only available during PREPARING, CORRECTING or RUNNING"), phase)
            XCTAssertFalse(availability.isVisible, "\(phase) has no steer latest/hard busy, so the steer card is hidden")
        }
    }

    func testMissingRunOrEpochDisablesSteerWithWarning() {
        let noRun = SteerPlanner.availability(for: task(runId: nil, epoch: nil))
        XCTAssertTrue(noRun.activePhase)
        XCTAssertFalse(noRun.canSend)
        XCTAssertEqual(noRun.stateTone, .warning)
        XCTAssertTrue(noRun.stateText.contains("current run or epoch is not known yet"))
        XCTAssertTrue(noRun.isVisible)

        let noEpoch = SteerPlanner.availability(for: task(epoch: nil))
        XCTAssertTrue(noEpoch.activePhase)
        XCTAssertFalse(noEpoch.canSend)
        XCTAssertTrue(noEpoch.stateText.contains("current run or epoch is not known yet"))

        XCTAssertThrowsError(try SteerPlanner.prepare(task: task(runId: nil, epoch: nil), instruction: "go")) { error in
            XCTAssertTrue((error as? ClientError)?.message.contains("current run or epoch is not known") ?? false)
        }
    }

    func testPendingSteerDisablesSteerButLeavesStopCancelAvailable() throws {
        let pending = steer(status: "PENDING", instruction: "Keep the diff small.")
        let current = task(phase: "RUNNING", control: pending)
        let availability = SteerPlanner.availability(for: current)
        XCTAssertFalse(availability.canSend)
        XCTAssertEqual(availability.steerBusy?.commandId, "cmd-steer-1")
        XCTAssertNil(availability.hardBusy)
        XCTAssertEqual(availability.stateTone, .pending)
        XCTAssertTrue(availability.stateText.contains("Steer command cmd-steer-1 is PENDING — awaiting node confirmation"))
        XCTAssertTrue(availability.stateText.contains("Request stop / Cancel run remain available"))
        XCTAssertTrue(availability.isVisible)

        // Stop/cancel remain available; steer is not a hard busy control.
        let hard = TaskControlPlanner.availability(for: current)
        XCTAssertNil(hard.busyControl, "a steer must not block hard controls")
        XCTAssertTrue(hard.stopAllowed)
        XCTAssertTrue(hard.cancelAllowed)
        XCTAssertTrue(hard.hint.contains("Steer command cmd-steer-1 (PENDING) is awaiting node delivery; Request stop / Cancel run remain available independently."))

        let stop = try TaskControlPlanner.prepare(task: current, kind: "REQUEST_STOP", retry: false)
        XCTAssertEqual(stop.idempotencyKey, "nodeclient-control:task-steer:REQUEST_STOP:3:run-1:1")
        let cancel = try TaskControlPlanner.prepare(task: current, kind: "CANCEL_RUN", retry: false)
        XCTAssertEqual(cancel.idempotencyKey, "nodeclient-control:task-steer:CANCEL_RUN:3:run-1:1")

        XCTAssertThrowsError(try SteerPlanner.prepare(task: current, instruction: "second")) { error in
            XCTAssertTrue((error as? ClientError)?.message.contains("already PENDING") ?? false)
        }
    }

    func testHardControlInFlightDisablesSteerWhileHardControlsStayBusy() throws {
        let hard = makeControl(id: "cmd-hard-1", kind: "CANCEL_RUN", status: "PENDING")
        let current = task(phase: "RUNNING", control: hard)
        let availability = SteerPlanner.availability(for: current)
        XCTAssertFalse(availability.canSend)
        XCTAssertEqual(availability.hardBusy?.commandId, "cmd-hard-1")
        XCTAssertNil(availability.steerLatest)
        XCTAssertEqual(availability.stateTone, .pending)
        XCTAssertTrue(availability.stateText.contains("Steer is disabled while Cancel run command cmd-hard-1 (PENDING) is in flight."))
        XCTAssertThrowsError(try SteerPlanner.prepare(task: current, instruction: "go")) { error in
            XCTAssertTrue((error as? ClientError)?.message.contains("Cancel run command cmd-hard-1 is PENDING") ?? false)
        }
        XCTAssertEqual(TaskControlPlanner.latestHardControl(for: current)?.commandId, "cmd-hard-1")
        XCTAssertNil(TaskControlPlanner.latestSteerControl(for: current))
    }

    func testSteerDoesNotCountForStopRetryGating() throws {
        // Synthetic projection: STOPPING with a pending steer as latest command.
        // The 1.1 contract says retry eligibility ignores STEER_RUN, so no hard
        // control is considered in flight/latest and retry is available.
        let pendingSteer = steer(status: "PENDING")
        let stopping = task(phase: "STOPPING", rev: "7", control: pendingSteer)
        let hard = TaskControlPlanner.availability(for: stopping)
        XCTAssertNil(hard.busyControl)
        XCTAssertTrue(hard.retryAllowed)
        XCTAssertNil(hard.retryControl)
        XCTAssertNil(hard.defaultRetryKind)
        XCTAssertTrue(hard.hint.contains("choose Retry stop or Retry cancel"))

        let retry = try TaskControlPlanner.prepare(task: stopping, kind: "REQUEST_STOP", retry: true)
        XCTAssertEqual(retry.idempotencyKey, "nodeclient-control-retry:task-steer:REQUEST_STOP:7:run-1:1:none")
        XCTAssertEqual(retry.request.reason, "native client: retry request stop")

        // A degraded steer receipt is also ignored for hard latest/retry.
        let degradedSteer = steer(id: "cmd-steer-old", status: "REJECTED")
        let withOldSteer = task(phase: "STOPPING", rev: "7", control: degradedSteer)
        let hard2 = TaskControlPlanner.availability(for: withOldSteer)
        XCTAssertNil(hard2.busyControl)
        XCTAssertTrue(hard2.retryAllowed)
        XCTAssertNil(hard2.retryControl, "a degraded STEER_RUN must not become the hard retry default")
    }

    func testTerminalSteerAllowsNewAttemptAndChangesKey() throws {
        let instruction = "Prefer smaller edits."
        let firstTask = task(phase: "RUNNING", control: nil)
        let first = try SteerPlanner.prepare(task: firstTask, instruction: instruction)

        for status in ["APPLIED", "REJECTED", "UNSUPPORTED", "UNKNOWN", "EXPIRED"] {
            let previous = steer(id: "cmd-steer-old", status: status, instruction: instruction)
            let current = task(phase: "RUNNING", control: previous)
            let availability = SteerPlanner.availability(for: current)
            XCTAssertTrue(availability.canSend, status)
            XCTAssertNil(availability.steerBusy, status)
            XCTAssertEqual(availability.stateTone, .neutral, status)
            XCTAssertEqual(availability.steerLatest?.commandId, "cmd-steer-old", status)
            XCTAssertTrue(availability.isVisible, status)

            let next = try SteerPlanner.prepare(task: current, instruction: instruction)
            XCTAssertTrue(next.idempotencyKey.hasSuffix(":cmd-steer-old"), status)
            XCTAssertNotEqual(next.idempotencyKey, first.idempotencyKey, status)
            XCTAssertEqual(next.request.instruction, instruction)

            let different = try SteerPlanner.prepare(task: current, instruction: "Another instruction.")
            XCTAssertNotEqual(different.idempotencyKey, next.idempotencyKey)
        }
    }

    func testNonActivePhaseWithLatestSteerKeepsStatusVisible() {
        let applied = steer(status: "APPLIED", receipt: ControlReceipt(receiptSeq: "1", status: "APPLIED", nativeRef: "turn-9", observedAt: "2026-12-23T06:00:01Z", reason: "steer delivered to active turn"))
        let holding = task(phase: "HOLDING", control: applied)
        let availability = SteerPlanner.availability(for: holding)
        XCTAssertFalse(availability.activePhase)
        XCTAssertFalse(availability.canSend)
        XCTAssertTrue(availability.isVisible)
        XCTAssertTrue(availability.stateText.hasPrefix("Task is HOLDING; steer is only available during PREPARING, CORRECTING or RUNNING. Showing the latest steer outcome."))

        let stop = TaskControlPlanner.availability(for: holding)
        XCTAssertTrue(stop.stopAllowed)
        XCTAssertTrue(stop.replanAllowed)
        XCTAssertNil(stop.busyControl)
    }

    // MARK: - Instruction validation / display

    func testInstructionValidationTrimsAndEnforcesBounds() {
        XCTAssertEqual(SteerPlanner.validateInstruction("  hello\nworld  ").instruction, "hello\nworld")
        XCTAssertNil(SteerPlanner.validateInstruction("  hello\nworld  ").error)

        let empty = SteerPlanner.validateInstruction("   \n\t  ")
        XCTAssertEqual(empty.error, "Enter a non-empty steer instruction; whitespace-only instructions are not sent.")
        XCTAssertEqual(empty.instruction, "")

        let nul = SteerPlanner.validateInstruction("ok\u{0000}bad")
        XCTAssertEqual(nul.error, "Steer instruction must not contain NUL characters.")

        let max = String(repeating: "a", count: SteerPlanner.maxInstructionChars)
        XCTAssertNil(SteerPlanner.validateInstruction(max).error)
        let over = String(repeating: "a", count: SteerPlanner.maxInstructionChars + 1)
        XCTAssertEqual(SteerPlanner.validateInstruction(over).error, "Steer instruction is too long: 4001 characters after trimming (max 4000).")

        // The limit is measured in Unicode code points (matching coordinator
        // Python len()), so astral characters count as one each.
        let emoji = String(repeating: "😀", count: 4000)
        XCTAssertNil(SteerPlanner.validateInstruction(emoji).error)
        let emojiOver = String(repeating: "😀", count: 4001)
        XCTAssertNotNil(SteerPlanner.validateInstruction(emojiOver).error)

        // Trimming happens before the length check: 4000 chars + outer spaces pass.
        XCTAssertNil(SteerPlanner.validateInstruction("   " + max + "   ").error)
    }

    func testBoundedInstructionDisplayCapsAndStaysLiteral() {
        XCTAssertNil(SteerPlanner.boundedInstructionDisplay(nil))
        XCTAssertNil(SteerPlanner.boundedInstructionDisplay("   "))

        let exact = String(repeating: "a", count: SteerPlanner.maxInstructionDisplayChars)
        let exactDisplay = SteerPlanner.boundedInstructionDisplay(exact)
        XCTAssertEqual(exactDisplay?.text, exact)
        XCTAssertEqual(exactDisplay?.truncated, false)
        XCTAssertEqual(exactDisplay?.originalLength, 1000)

        let xss = "<img src=x onerror=\"window.pwned=9\">"
        let long = xss + " " + String(repeating: "x", count: 1200)
        let display = SteerPlanner.boundedInstructionDisplay(long)
        XCTAssertEqual(display?.truncated, true)
        XCTAssertEqual(display?.originalLength, long.unicodeScalars.count)
        XCTAssertLessThanOrEqual(SafeDisplayText.scalarCount(display?.text ?? ""), SteerPlanner.maxInstructionDisplayChars)
        XCTAssertTrue(display?.text.hasPrefix("<img src=x onerror=") ?? false)
        XCTAssertTrue(display?.text.hasSuffix("…") ?? false)

        let controls = SteerPlanner.boundedInstructionDisplay("line1\r\nline2\u{0000}\u{0007}end")
        XCTAssertEqual(controls?.text, "line1\nline2\u{FFFD}\u{FFFD}end")
        XCTAssertEqual(controls?.truncated, false)
    }

    // MARK: - Preparation / idempotency

    func testPrepareSteerBuildsRequestAndDeterministicKey() throws {
        let current = task(phase: "RUNNING", rev: "3", runId: "run-1", epoch: "1")
        let instruction = "  Prefer smaller edits and keep tests green.  "
        let first = try SteerPlanner.prepare(task: current, instruction: instruction)
        XCTAssertEqual(first.taskID, "task-steer")
        XCTAssertEqual(first.instruction, "Prefer smaller edits and keep tests green.")
        XCTAssertEqual(first.runId, "run-1")
        XCTAssertEqual(first.epoch, "1")
        XCTAssertEqual(first.expectedRev, "3")
        XCTAssertEqual(
            first.request,
            TaskControlRequest(
                expectedTaskRev: "3",
                runId: "run-1",
                epoch: "1",
                kind: "STEER_RUN",
                reason: "native client: steer active turn",
                instruction: "Prefer smaller edits and keep tests green."
            )
        )
        XCTAssertTrue(first.idempotencyKey.hasPrefix("nodeclient-steer:task-steer:3:run-1:1:42:"))
        XCTAssertTrue(first.idempotencyKey.hasSuffix(":none"))
        let hashPattern = try NSRegularExpression(pattern: "^nodeclient-steer:task-steer:3:run-1:1:42:[0-9a-f]{16}:none$")
        XCTAssertNotNil(hashPattern.firstMatch(in: first.idempotencyKey, range: NSRange(first.idempotencyKey.startIndex..., in: first.idempotencyKey)))

        // Retrying the same attempt/state (e.g. after a network failure without
        // a recorded steer) reuses the exact key and payload.
        let retry = try SteerPlanner.prepare(task: current, instruction: instruction)
        XCTAssertEqual(retry, first)

        // Reason is part of the coordinator request digest and of the key.
        let withReason = try SteerPlanner.prepare(task: current, instruction: instruction, reason: "operator audit reason")
        XCTAssertEqual(withReason.request.reason, "operator audit reason")
        XCTAssertNotEqual(withReason.idempotencyKey, first.idempotencyKey)

        // Instruction, rev, run and epoch each change the key.
        let otherInstruction = try SteerPlanner.prepare(task: current, instruction: "Different steer.")
        XCTAssertNotEqual(otherInstruction.idempotencyKey, first.idempotencyKey)
        let otherRev = try SteerPlanner.prepare(task: task(rev: "4"), instruction: instruction)
        XCTAssertNotEqual(otherRev.idempotencyKey, first.idempotencyKey)
        let otherRun = try SteerPlanner.prepare(task: task(runId: "run-2", epoch: "2"), instruction: instruction)
        XCTAssertNotEqual(otherRun.idempotencyKey, first.idempotencyKey)
        let otherEpoch = try SteerPlanner.prepare(task: task(epoch: "2"), instruction: instruction)
        XCTAssertNotEqual(otherEpoch.idempotencyKey, first.idempotencyKey)

        // Prepares for each active phase with the unchanged task rev/phase.
        for phase in ["PREPARING", "CORRECTING"] {
            let preparation = try SteerPlanner.prepare(task: task(phase: phase), instruction: instruction)
            XCTAssertEqual(preparation.request.kind, "STEER_RUN")
            XCTAssertEqual(preparation.request.expectedTaskRev, "3")
        }
    }

    func testPrepareSteerRejectsInvalidInputsLocally() {
        let running = task(phase: "RUNNING")
        XCTAssertThrowsError(try SteerPlanner.prepare(task: running, instruction: "   ")) { error in
            XCTAssertTrue((error as? ClientError)?.message.contains("Enter a non-empty steer instruction") ?? false)
        }
        XCTAssertThrowsError(try SteerPlanner.prepare(task: running, instruction: String(repeating: "x", count: 4001))) { error in
            XCTAssertTrue((error as? ClientError)?.message.contains("too long") ?? false)
        }
        XCTAssertThrowsError(try SteerPlanner.prepare(task: running, instruction: "ok\u{0000}bad"))
        XCTAssertThrowsError(try SteerPlanner.prepare(task: running, instruction: "go", reason: "   ")) { error in
            XCTAssertTrue((error as? ClientError)?.message.contains("audit reason must not be empty") ?? false)
        }
        for phase in ["HOLDING", "WAITING_DECISION", "STOPPING", "QUEUED", "DONE", "CANCELLED", "VERIFYING", "AWAITING_ACCEPTANCE"] {
            XCTAssertThrowsError(try SteerPlanner.prepare(task: task(phase: phase), instruction: "go"), phase) { error in
                XCTAssertTrue((error as? ClientError)?.message.contains("only available in PREPARING, CORRECTING or RUNNING") ?? false, phase)
            }
        }
        let pendingSteer = steer(status: "PENDING")
        XCTAssertThrowsError(try SteerPlanner.prepare(task: task(control: pendingSteer), instruction: "go"))
        let hardBusy = makeControl(id: "cmd-hard", kind: "CANCEL_RUN", status: "PENDING")
        XCTAssertThrowsError(try SteerPlanner.prepare(task: task(control: hardBusy), instruction: "go")) { error in
            XCTAssertTrue((error as? ClientError)?.message.contains("Cancel run command cmd-hard is PENDING") ?? false)
        }
    }

    // MARK: - 202 outcome (no optimistic delivery)

    func testOutcomeFor202IsQueuedAndNeverClaimsDelivery() {
        let current = task(phase: "RUNNING", rev: "3", runId: "run-1", epoch: "1")
        let outcome = SteerPlanner.outcome(
            for: accepted(status: "PENDING", phase: "RUNNING", taskRev: "3", commandId: "cmd-steer-1"),
            instruction: "Prefer smaller edits.",
            originalTask: current
        )
        XCTAssertEqual(outcome.tone, .pending)
        XCTAssertEqual(outcome.title, "Steer queued — awaiting node delivery")
        XCTAssertTrue(outcome.message.contains("Steer command cmd-steer-1 is PENDING for run run-1 (epoch 1)"))
        XCTAssertTrue(outcome.message.contains("the task phase remains RUNNING and taskRev 3"))
        XCTAssertTrue(outcome.message.contains("It is NOT delivered yet"))
        XCTAssertTrue(outcome.message.contains("APPLIED control receipt"))
        XCTAssertTrue(outcome.message.contains("F10"))
        XCTAssertTrue(outcome.message.contains("UNSUPPORTED"))
        XCTAssertTrue(outcome.message.contains("Request stop / Cancel run remain available"))
        XCTAssertFalse(outcome.message.contains("Steer delivered"))
        XCTAssertFalse(outcome.message.contains("delivered to the active turn"))
        XCTAssertEqual(outcome.instruction, "Prefer smaller edits.")
        XCTAssertEqual(outcome.accepted.commandId, "cmd-steer-1")
    }

    // MARK: - Latest steer status

    func testStatusForEverySteerState() {
        let applied = SteerPlanner.status(
            for: steer(
                id: "cmd-applied",
                status: "APPLIED",
                receipt: ControlReceipt(receiptSeq: "1", status: "APPLIED", nativeRef: "turn-9", observedAt: "2026-12-23T06:00:01Z", reason: "steer delivered to active turn")
            )
        )
        XCTAssertEqual(applied.tone, .success)
        XCTAssertEqual(applied.title, "Steer delivered (APPLIED)")
        XCTAssertTrue(applied.message.contains("Steer delivered — command cmd-applied APPLIED (receipt APPLIED; reason: steer delivered to active turn; nativeRef: turn-9)"))
        XCTAssertTrue(applied.message.contains("this is not goal approval or execution proof"))
        XCTAssertTrue(applied.message.contains("Queued at 2026-12-23T06:00:00Z."))
        XCTAssertEqual(applied.receiptReason, "steer delivered to active turn")
        XCTAssertEqual(applied.nativeRef, "turn-9")

        let pending = SteerPlanner.status(for: steer(id: "cmd-pending", status: "PENDING"))
        XCTAssertEqual(pending.tone, .pending)
        XCTAssertEqual(pending.title, "Steer queued — awaiting node delivery")
        XCTAssertTrue(pending.message.contains("It is NOT delivered yet"))
        XCTAssertFalse(pending.message.contains("Steer delivered"))
        XCTAssertTrue(pending.message.contains("Queued at"))

        for status in ["DELIVERED", "ACCEPTED"] {
            let info = SteerPlanner.status(for: steer(id: "cmd-\(status)", status: status))
            XCTAssertEqual(info.tone, .pending, status)
            XCTAssertTrue(info.message.contains("awaiting node receipt; delivery is not confirmed yet"), status)
            XCTAssertFalse(info.message.contains("Steer delivered"), status)
        }

        let rejectedReason = "stale steer: active turn ended/changed (F10) <img src=x onerror=\"window.pwned=8\">"
        let rejected = SteerPlanner.status(
            for: steer(
                id: "cmd-stale",
                status: "REJECTED",
                instruction: "Old steer that arrived after the turn changed.",
                receipt: ControlReceipt(receiptSeq: "1", status: "REJECTED", nativeRef: nil, observedAt: "2026-12-23T06:00:02Z", reason: rejectedReason)
            )
        )
        XCTAssertEqual(rejected.tone, .error)
        XCTAssertEqual(rejected.title, "Steer rejected (stale/ended turn)")
        XCTAssertTrue(rejected.message.contains("Steer rejected — command cmd-stale REJECTED (receipt REJECTED; reason: \(rejectedReason))"))
        XCTAssertTrue(rejected.message.contains("was not applied to the active turn (stale/ended/changed turn or F10 guard)"))
        XCTAssertFalse(rejected.message.contains("Steer delivered"))
        XCTAssertEqual(rejected.receiptReason, rejectedReason)
        XCTAssertEqual(rejected.instructionDisplay?.text, "Old steer that arrived after the turn changed.")

        let unsupported = SteerPlanner.status(
            for: steer(
                id: "cmd-unsupported",
                status: "UNSUPPORTED",
                receipt: ControlReceipt(receiptSeq: "1", status: "UNSUPPORTED", nativeRef: nil, observedAt: "2026-12-23T06:00:03Z", reason: "native steering is not supported by this harness")
            )
        )
        XCTAssertEqual(unsupported.tone, .warning)
        XCTAssertEqual(unsupported.title, "Steer unsupported")
        XCTAssertTrue(unsupported.message.contains("This node/harness does not support native active-turn steering; no instruction was delivered."))
        XCTAssertFalse(unsupported.message.contains("Steer delivered"))

        let unknown = SteerPlanner.status(for: steer(id: "cmd-unknown", status: "UNKNOWN", receipt: ControlReceipt(status: "UNKNOWN", reason: "timeout")))
        XCTAssertEqual(unknown.tone, .warning)
        XCTAssertTrue(unknown.message.contains("delivery is not confirmed"))

        let expired = SteerPlanner.status(for: steer(id: "cmd-expired", status: "EXPIRED"))
        XCTAssertEqual(expired.tone, .warning)
        XCTAssertTrue(expired.message.contains("delivery is not confirmed"))

        let weird = SteerPlanner.status(for: steer(id: "cmd-weird", status: "SOMETHING"))
        XCTAssertEqual(weird.tone, .warning)
        XCTAssertTrue(weird.message.contains("Steer command cmd-weird: SOMETHING"))
    }

    func testStatusBoundsAndSanitizesLongInstructionAndReceiptReason() {
        let longInstruction = "<img src=x onerror=\"window.pwned=9\"> " + String(repeating: "x", count: 1200)
        let reason = "stale\u{0000}reason <script>x</script> " + String(repeating: "r", count: 700)
        let info = SteerPlanner.status(
            for: steer(
                id: "cmd-long",
                status: "APPLIED",
                instruction: longInstruction,
                receipt: ControlReceipt(status: "APPLIED", nativeRef: "turn-\u{0007}9", reason: reason)
            )
        )
        let display = info.instructionDisplay
        XCTAssertEqual(display?.truncated, true)
        XCTAssertEqual(display?.originalLength, longInstruction.unicodeScalars.count)
        XCTAssertLessThanOrEqual(SafeDisplayText.scalarCount(display?.text ?? ""), SteerPlanner.maxInstructionDisplayChars)
        XCTAssertTrue(display?.text.hasPrefix("<img src=x onerror=") ?? false)
        XCTAssertTrue(display?.text.hasSuffix("…") ?? false)
        XCTAssertFalse(info.message.contains("\u{0000}"))
        XCTAssertFalse(info.message.contains("\u{0007}"))
        XCTAssertTrue(info.message.contains("\u{FFFD}"))
        XCTAssertTrue(info.message.contains("<script>x</script>"), "literal markup is displayed as plain text")
        XCTAssertLessThanOrEqual(SafeDisplayText.scalarCount(info.receiptReason ?? ""), 512)
        XCTAssertLessThanOrEqual(SafeDisplayText.scalarCount(info.nativeRef ?? ""), 128)
        XCTAssertFalse(info.nativeRef?.contains("\u{0007}") ?? true)
    }

    // MARK: - Failure mapping

    func testFailureMappingForSteerConflicts() {
        func failure(_ code: String, status: Int = 409) -> MutationFailure {
            let kind: ClientError.Kind
            switch status {
            case 403: kind = .forbidden
            case 412: kind = .preconditionFailed
            case 500..<600: kind = .server
            default: kind = .conflict
            }
            return SteerPlanner.failure(for: ClientError(kind: kind, status: status, code: code, message: "server"))
        }

        let steerInProgress = failure("STEER_IN_PROGRESS")
        XCTAssertEqual(steerInProgress.title, "Steer not sent")
        XCTAssertTrue(steerInProgress.message.contains("STEER_IN_PROGRESS"))
        XCTAssertTrue(steerInProgress.message.contains("already in flight for this run"))
        XCTAssertTrue(steerInProgress.shouldRefresh)

        let controlInProgress = failure("CONTROL_IN_PROGRESS")
        XCTAssertTrue(controlInProgress.message.contains("CONTROL_IN_PROGRESS"))
        XCTAssertTrue(controlInProgress.shouldRefresh)

        let invalid = failure("INVALID_TASK_STATE")
        XCTAssertTrue(invalid.message.contains("Steer is only available in PREPARING, CORRECTING or RUNNING"))
        XCTAssertTrue(invalid.shouldRefresh)

        let rev = failure("REV_CONFLICT")
        XCTAssertTrue(rev.message.contains("REV_CONFLICT"))
        XCTAssertTrue(rev.shouldRefresh)

        let run = failure("RUN_CONFLICT")
        XCTAssertTrue(run.message.contains("RUN_CONFLICT"))
        XCTAssertTrue(run.shouldRefresh)

        let epoch = failure("EPOCH_STALE", status: 412)
        XCTAssertTrue(epoch.message.contains("EPOCH_STALE"))
        XCTAssertTrue(epoch.shouldRefresh)

        let reused = failure("KEY_REUSED")
        XCTAssertTrue(reused.message.contains("KEY_REUSED"))
        XCTAssertTrue(reused.shouldRefresh)

        let noRun = failure("NO_ACTIVE_RUN")
        XCTAssertTrue(noRun.message.contains("NO_ACTIVE_RUN"))
        XCTAssertTrue(noRun.shouldRefresh)

        let forbidden = failure("FORBIDDEN", status: 403)
        XCTAssertTrue(forbidden.message.contains("Not authorized to steer this task (FORBIDDEN)"))
        XCTAssertFalse(forbidden.shouldRefresh)

        let generic = failure("INTERNAL", status: 500)
        XCTAssertEqual(generic.title, "Steer not sent")
        XCTAssertFalse(generic.shouldRefresh)
    }

    // MARK: - Service integration

    func testSendSteerThroughServicePostsInstructionAndReturnsQueuedOutcome() async throws {
        let transport = MockTransport(routes: [
            "POST /api/v1/tasks/task-steer/commands": jsonResponse(
                status: 202,
                json: #"{"taskId":"task-steer","commandId":"cmd-steer-1","kind":"STEER_RUN","status":"PENDING","phase":"RUNNING","taskRev":"3","commandUrl":"/v1/commands/cmd-steer-1"}"#
            )
        ])
        let api = NodeClientAPI(configuration: makeDevConfiguration(), identity: .dev(actor: "actor:U7"), transport: transport)
        let service = TaskQueryService(api: api)
        let current = task(phase: "RUNNING", rev: "3")
        let outcome = try await service.sendSteer(task: current, instruction: "  Prefer smaller edits.  ")
        XCTAssertEqual(outcome.title, "Steer queued — awaiting node delivery")
        XCTAssertFalse(outcome.message.contains("Steer delivered"))
        XCTAssertEqual(outcome.instruction, "Prefer smaller edits.")

        let request = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(request.method, "POST")
        XCTAssertEqual(request.path, "/api/v1/tasks/task-steer/commands")
        XCTAssertEqual(request.header("x-actor"), "actor:U7")
        XCTAssertTrue(request.header("idempotency-key")?.hasPrefix("nodeclient-steer:task-steer:3:run-1:1:") ?? false)
        let body = try request.decodeBody(TaskControlRequest.self)
        XCTAssertEqual(body.kind, "STEER_RUN")
        XCTAssertEqual(body.instruction, "Prefer smaller edits.")
        XCTAssertEqual(body.reason, "native client: steer active turn")
        XCTAssertEqual(body.expectedTaskRev, "3")
        XCTAssertEqual(body.runId, "run-1")
        XCTAssertEqual(body.epoch, "1")
        let raw = try XCTUnwrap(String(data: try XCTUnwrap(request.body), encoding: .utf8))
        XCTAssertTrue(raw.contains(#""instruction":"Prefer smaller edits.""#))
    }

    func testSendSteerRejectsInactivePhaseWithoutNetwork() async {
        let transport = MockTransport(routes: [:])
        let api = NodeClientAPI(configuration: makeDevConfiguration(), identity: .dev(actor: "actor:U7"), transport: transport)
        let service = TaskQueryService(api: api)
        do {
            _ = try await service.sendSteer(task: task(phase: "HOLDING"), instruction: "go")
            XCTFail("expected invalidRequest")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .invalidRequest)
            XCTAssertTrue(error.message.contains("PREPARING, CORRECTING or RUNNING"))
        } catch {
            XCTFail("unexpected error: \(error)")
        }
        XCTAssertTrue(transport.requests.isEmpty)
    }

    func testSendSteerConflictPropagatesWithRefreshMapping() async {
        let transport = MockTransport(routes: [
            "POST /api/v1/tasks/task-steer/commands": jsonResponse(status: 409, json: #"{"code":"STEER_IN_PROGRESS","message":"steer command cmd-steer-existing is already PENDING"}"#)
        ])
        let api = NodeClientAPI(configuration: makeDevConfiguration(), identity: .dev(actor: "actor:U7"), transport: transport)
        let service = TaskQueryService(api: api)
        do {
            _ = try await service.sendSteer(task: task(phase: "RUNNING"), instruction: "go")
            XCTFail("expected conflict")
        } catch let error as ClientError {
            XCTAssertEqual(error.code, "STEER_IN_PROGRESS")
            let failure = SteerPlanner.failure(for: error)
            XCTAssertTrue(failure.shouldRefresh)
            XCTAssertTrue(failure.message.contains("STEER_IN_PROGRESS"))
        } catch {
            XCTFail("unexpected error: \(error)")
        }
        XCTAssertEqual(transport.requests.count, 1, "nothing is retried or optimistically marked delivered")
    }
}
