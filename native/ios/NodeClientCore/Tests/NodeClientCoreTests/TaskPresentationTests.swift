import Foundation
import XCTest
@testable import NodeClientCore

final class TaskPresentationTests: XCTestCase {
    func testExecutionMetadataPresentationDefaultsAndExplicitValues() {
        XCTAssertEqual(TaskPresentation.deliveryText(nil), "code (legacy default)")
        XCTAssertEqual(TaskPresentation.deliveryText("  "), "code (legacy default)")
        XCTAssertEqual(TaskPresentation.deliveryText("code"), "code")
        XCTAssertEqual(TaskPresentation.deliveryText(" analysis "), "analysis")
        XCTAssertEqual(TaskPresentation.workspaceText(nil), "auto (legacy default)")
        XCTAssertEqual(TaskPresentation.workspaceText(""), "auto (legacy default)")
        XCTAssertEqual(TaskPresentation.workspaceText("isolated_copy"), "isolated_copy")
        XCTAssertEqual(TaskPresentation.workspaceText("git_worktree"), "git_worktree")
        XCTAssertEqual(TaskPresentation.sessionText(nil), "—")
        XCTAssertEqual(TaskPresentation.sessionText("   "), "—")
        XCTAssertEqual(TaskPresentation.sessionText(" sess-abc123 "), "sess-abc123")
    }

    func testPendingApprovalsSortExecutableThenCorrectionThenFinalThenExpiry() {
        let approvals = [
            makeApproval(id: "f-non", kind: "FINAL", choices: ["ACCEPT", "RETURN"], executable: false, remainingSeconds: 10),
            makeApproval(id: "f-exec-late", kind: "FINAL", choices: ["ACCEPT", "RETURN"], executable: true, remainingSeconds: 600),
            makeApproval(id: "c-exec-late", kind: "CORRECTION", executable: true, remainingSeconds: 500),
            makeApproval(id: "c-exec-soon", kind: "CORRECTION", executable: true, remainingSeconds: 100),
            makeApproval(id: "decided", kind: "CORRECTION", state: "DECIDED", executable: false),
            makeApproval(id: "expired", kind: "FINAL", state: "EXPIRED", executable: false),
        ]
        let sorted = TaskPresentation.pendingApprovals(in: approvals)
        XCTAssertEqual(sorted.map(\.approvalId), ["c-exec-soon", "c-exec-late", "f-exec-late", "f-non"])
        XCTAssertEqual(TaskPresentation.actionableApproval(in: makeTaskDetail(approvals: approvals))?.approvalId, "c-exec-soon")
    }

    func testGuidancePrioritisesActionablePendingApproval() {
        let actionable = makeTaskDetail(approvals: [makeApproval(executable: true)])
        let guidance = TaskPresentation.guidance(for: actionable)
        XCTAssertEqual(guidance.tone, .pending)
        XCTAssertEqual(guidance.title, "Action needed")
        XCTAssertTrue(guidance.message.contains("CORRECTION"))

        let notExecutable = makeTaskDetail(approvals: [makeApproval(kind: "FINAL", choices: ["ACCEPT", "RETURN"], executable: false)])
        let warning = TaskPresentation.guidance(for: notExecutable)
        XCTAssertEqual(warning.tone, .warning)
        XCTAssertEqual(warning.title, "Pending approval not executable")
        XCTAssertTrue(warning.message.contains("FINAL"))
    }

    func testGuidanceForWaitingDecisionWithoutPendingApproval() {
        let replan = makeTaskDetail(phase: "WAITING_DECISION", approvals: [
            makeApproval(state: "DECIDED", executable: false, choice: "REPLAN")
        ])
        let replanGuidance = TaskPresentation.guidance(for: replan)
        XCTAssertEqual(replanGuidance.title, "Replan recorded")
        XCTAssertTrue(replanGuidance.message.contains("P3"))
        XCTAssertTrue(replanGuidance.message.contains("Revise the goal (P3)"))
        XCTAssertFalse(replanGuidance.message.contains("web client"))

        let revision = makeTaskDetail(phase: "WAITING_DECISION", approvals: [
            makeApproval(state: "DECIDED", executable: false, choice: "REQUEST_REVISION")
        ])
        let revisionGuidance = TaskPresentation.guidance(for: revision)
        XCTAssertEqual(revisionGuidance.title, "Revision requested")
        XCTAssertTrue(revisionGuidance.message.contains("No command was queued"))
        XCTAssertTrue(revisionGuidance.message.contains("P3"))
        XCTAssertFalse(revisionGuidance.message.contains("web client"))

        let idle = makeTaskDetail(phase: "WAITING_DECISION", approvals: [])
        let idleGuidance = TaskPresentation.guidance(for: idle)
        XCTAssertEqual(idleGuidance.title, "Waiting for decision")
        XCTAssertTrue(idleGuidance.message.contains("P3"))
        XCTAssertTrue(idleGuidance.message.contains("replan"))
    }

    func testGuidanceForEachPhase() {
        let expectations: [(String, PresentationTone, String)] = [
            ("QUEUED", .info, "Queued"),
            ("PREPARING", .info, "Preparing"),
            ("RUNNING", .info, "Running"),
            ("HOLDING", .info, "Holding"),
            ("CORRECTING", .info, "Correcting"),
            ("VERIFYING", .info, "Verifying"),
            ("AWAITING_ACCEPTANCE", .info, "Awaiting final acceptance"),
            ("DONE", .success, "Done"),
            ("BLOCKED", .error, "Blocked"),
            ("FAILED", .error, "Failed"),
            ("CUSTOM_PHASE", .neutral, "Phase CUSTOM_PHASE"),
        ]
        for (phase, tone, title) in expectations {
            let guidance = TaskPresentation.guidance(for: makeTaskDetail(phase: phase, approvals: []))
            XCTAssertEqual(guidance.tone, tone, "phase \(phase)")
            XCTAssertEqual(guidance.title, title, "phase \(phase)")
            XCTAssertFalse(guidance.message.isEmpty)
        }

        let cancelled = TaskPresentation.guidance(for: makeTaskDetail(phase: "CANCELLED", approvals: []))
        XCTAssertEqual(cancelled.tone, .success)
        XCTAssertTrue(cancelled.message.contains("APPLIED"))

        let stopping = TaskPresentation.guidance(for: makeTaskDetail(phase: "STOPPING", approvals: []))
        XCTAssertEqual(stopping.tone, .pending)
        XCTAssertTrue(stopping.message.contains("NOT cancelled"))
    }

    func testStoppingGuidanceFollowsLatestControlStatus() {
        let pendingControl = ControlCommand(commandId: "c1", kind: "CANCEL_RUN", status: "PENDING")
        let pending = TaskPresentation.guidance(for: makeTaskDetail(phase: "STOPPING", approvals: [], control: pendingControl))
        XCTAssertEqual(pending.tone, .pending)
        XCTAssertTrue(pending.message.contains("not confirmed"))

        let unsupported = ControlCommand(
            commandId: "c2",
            kind: "CANCEL_RUN",
            status: "UNSUPPORTED",
            nativeReceipt: ControlReceipt(receiptSeq: "1", status: "UNSUPPORTED", reason: "native turn cancellation is not supported")
        )
        let degraded = TaskPresentation.guidance(for: makeTaskDetail(phase: "STOPPING", approvals: [], control: unsupported))
        XCTAssertEqual(degraded.tone, .warning)
        XCTAssertTrue(degraded.message.contains("UNSUPPORTED"))
        XCTAssertTrue(degraded.message.contains("not supported"))
    }

    func testControlSummaryForStoppingVariants() {
        func summary(_ status: String, kind: String = "CANCEL_RUN", receipt: ControlReceipt? = nil, phase: String = "STOPPING") -> ControlSummary? {
            let control = ControlCommand(commandId: "cmd-1", kind: kind, status: status, nativeReceipt: receipt)
            return TaskPresentation.controlSummary(for: makeTaskDetail(phase: phase, approvals: [], control: control))
        }

        let pending = summary("PENDING")
        XCTAssertEqual(pending?.tone, .pending)
        XCTAssertTrue(pending?.headline.contains("pending node confirmation") ?? false)
        XCTAssertTrue(pending?.detail?.contains("not confirmed yet") ?? false)

        let applied = summary("APPLIED")
        XCTAssertEqual(applied?.tone, .pending)
        XCTAssertTrue(applied?.headline.contains("awaiting task refresh") ?? false)

        let unsupported = summary("UNSUPPORTED", receipt: ControlReceipt(status: "UNSUPPORTED", reason: "native turn cancellation is not supported"))
        XCTAssertEqual(unsupported?.tone, .warning)
        XCTAssertTrue(unsupported?.headline.contains("UNSUPPORTED") ?? false)
        XCTAssertTrue(unsupported?.detail?.contains("native turn cancellation is not supported") ?? false)
        XCTAssertTrue(unsupported?.detail?.contains("not confirmed") ?? false)

        let rejected = summary("REJECTED")
        XCTAssertEqual(rejected?.tone, .error)
        XCTAssertTrue(rejected?.headline.contains("rejected") ?? false)

        let unknown = summary("UNKNOWN")
        XCTAssertEqual(unknown?.tone, .warning)
        XCTAssertTrue(unknown?.headline.contains("UNKNOWN") ?? false)

        let expired = summary("EXPIRED")
        XCTAssertEqual(expired?.tone, .warning)
        XCTAssertTrue(expired?.headline.contains("expired") ?? false)

        let weird = summary("SOMETHING")
        XCTAssertEqual(weird?.tone, .warning)
        XCTAssertTrue(weird?.headline.contains("unconfirmed") ?? false)

        XCTAssertNil(TaskPresentation.controlSummary(for: makeTaskDetail(phase: "STOPPING", approvals: [], control: nil)))
    }

    func testControlSummaryForCancelledAndReplan() {
        let cancelledControl = ControlCommand(
            commandId: "cmd-2",
            kind: "CANCEL_RUN",
            status: "APPLIED",
            nativeReceipt: ControlReceipt(status: "APPLIED", nativeRef: "native:stop")
        )
        let cancelledTask = makeTaskDetail(phase: "CANCELLED", approvals: [], control: cancelledControl)
        let cancelled = TaskPresentation.controlSummary(for: cancelledTask)
        XCTAssertEqual(cancelled?.tone, .success)
        XCTAssertTrue(cancelled?.headline.contains("Cancelled") ?? false)
        XCTAssertTrue(cancelled?.detail?.contains("native:stop") ?? false)

        let replanPending = TaskPresentation.controlSummary(for: makeTaskDetail(
            phase: "WAITING_DECISION",
            approvals: [],
            control: ControlCommand(commandId: "cmd-3", kind: "REQUEST_REPLAN", status: "PENDING")
        ))
        XCTAssertEqual(replanPending?.tone, .pending)
        XCTAssertTrue(replanPending?.headline.contains("Replan queued") ?? false)

        let replanApplied = TaskPresentation.controlSummary(for: makeTaskDetail(
            phase: "WAITING_DECISION",
            approvals: [],
            control: ControlCommand(commandId: "cmd-3", kind: "REQUEST_REPLAN", status: "APPLIED")
        ))
        XCTAssertEqual(replanApplied?.tone, .success)
        XCTAssertTrue(replanApplied?.headline.contains("Replan acknowledged") ?? false)
        XCTAssertTrue(replanApplied?.detail?.contains("P3") ?? false)

        let replanUnsupported = TaskPresentation.controlSummary(for: makeTaskDetail(
            phase: "WAITING_DECISION",
            approvals: [],
            control: ControlCommand(commandId: "cmd-3", kind: "REQUEST_REPLAN", status: "UNSUPPORTED")
        ))
        XCTAssertEqual(replanUnsupported?.tone, .warning)
        XCTAssertTrue(replanUnsupported?.headline.contains("not confirmed") ?? false)

        let replanRejected = TaskPresentation.controlSummary(for: makeTaskDetail(
            phase: "WAITING_DECISION",
            approvals: [],
            control: ControlCommand(commandId: "cmd-3", kind: "REQUEST_REPLAN", status: "REJECTED")
        ))
        XCTAssertEqual(replanRejected?.tone, .error)

        let genericPending = TaskPresentation.controlSummary(for: makeTaskDetail(
            phase: "RUNNING",
            approvals: [],
            control: ControlCommand(commandId: "cmd-4", kind: "REQUEST_STOP", status: "PENDING")
        ))
        XCTAssertEqual(genericPending?.tone, .pending)
        XCTAssertTrue(genericPending?.headline.contains("Request stop queued") ?? false)
    }

    func testControlReceiptText() {
        XCTAssertEqual(TaskPresentation.controlReceiptText(nil), "")
        XCTAssertEqual(TaskPresentation.controlReceiptText(ControlReceipt()), "")
        XCTAssertEqual(
            TaskPresentation.controlReceiptText(
                ControlReceipt(receiptSeq: "1", status: "UNSUPPORTED", nativeRef: "native:1", reason: "not supported")
            ),
            "receipt UNSUPPORTED; reason: not supported; nativeRef: native:1"
        )
        XCTAssertEqual(TaskPresentation.controlReceiptText(ControlReceipt(status: "APPLIED")), "receipt APPLIED")
    }

    func testBoundFactsAreOrderedAndFormatted() {
        let approval = makeApproval(
            boundFacts: [
                "nodeId": .string("N3"),
                "goalVersion": .string("1"),
                "runId": .string("run-1"),
                "taskId": .string("task-1"),
                "allowedChoiceSet": .array([.string("CORRECT"), .string("CANCEL")]),
                "customFact": .object(["a": .number(1)]),
                "expiresAt": .string("2026-12-23T10:00:00Z"),
                "workspaceRev": .string("W0"),
            ]
        )
        let facts = TaskPresentation.boundFacts(for: approval)
        XCTAssertFalse(facts.contains { $0.key == "preview" }, "preview is rendered separately and never dumped raw into bound facts")
        XCTAssertEqual(facts.map(\.key), ["taskId", "runId", "nodeId", "goalVersion", "workspaceRev", "allowedChoiceSet", "customFact"])
        XCTAssertEqual(facts.first { $0.key == "allowedChoiceSet" }?.value, "CORRECT, CANCEL")
        XCTAssertEqual(facts.first { $0.key == "taskId" }?.label, "Task")
        XCTAssertEqual(facts.first { $0.key == "customFact" }?.value, #"{"a":1}"#)
        XCTAssertFalse(facts.contains { $0.key == "expiresAt" }, "expiresAt is shown separately on the approval card")
        let noFacts = Approval(
            approvalId: "a-no-facts",
            kind: "CORRECTION",
            state: "PENDING",
            approvalRev: "1",
            taskRev: "1",
            boundDigest: "d",
            expiresAt: "2026-12-23T10:00:00Z",
            choices: ["CORRECT"],
            executable: true
        )
        XCTAssertEqual(TaskPresentation.boundFacts(for: noFacts), [])
    }

    func testTaskListPendingText() {
        let actionable = TaskListItem(
            summary: makeTaskSummary(),
            pendingApprovals: [makeApproval(kind: "CORRECTION", executable: true)]
        )
        XCTAssertEqual(TaskPresentation.taskListPendingText(for: actionable), "Action needed: 1 pending CORRECTION")

        let twoKinds = TaskListItem(
            summary: makeTaskSummary(),
            pendingApprovals: [
                makeApproval(id: "a1", kind: "CORRECTION", executable: false),
                makeApproval(id: "a2", kind: "FINAL", executable: false),
            ]
        )
        XCTAssertEqual(TaskPresentation.taskListPendingText(for: twoKinds), "2 pending approvals (CORRECTION/FINAL)")

        let none = TaskListItem(summary: makeTaskSummary(phase: "RUNNING"), pendingApprovals: [])
        XCTAssertEqual(TaskPresentation.taskListPendingText(for: none), "No pending approvals")

        let unavailable = TaskListItem(summary: makeTaskSummary(), pendingApprovals: nil, approvalsUnavailableReason: "HTTP 500")
        XCTAssertEqual(TaskPresentation.taskListPendingText(for: unavailable), "Approvals unavailable")
    }

    func testPhaseTonesAndLabels() {
        XCTAssertEqual(TaskPresentation.phaseTone("RUNNING"), .info)
        XCTAssertEqual(TaskPresentation.phaseTone("WAITING_DECISION"), .pending)
        XCTAssertEqual(TaskPresentation.phaseTone("AWAITING_ACCEPTANCE"), .info)
        XCTAssertEqual(TaskPresentation.phaseTone("STOPPING"), .pending)
        XCTAssertEqual(TaskPresentation.phaseTone("DONE"), .success)
        XCTAssertEqual(TaskPresentation.phaseTone("CANCELLED"), .neutral)
        XCTAssertEqual(TaskPresentation.phaseTone("BLOCKED"), .error)
        XCTAssertEqual(TaskPresentation.phaseTone("FAILED"), .error)
        XCTAssertEqual(TaskPresentation.phaseTone("UNKNOWN_PHASE"), .neutral)

        XCTAssertEqual(TaskPresentation.approvalStateLabel("PENDING"), "Pending")
        XCTAssertEqual(TaskPresentation.approvalStateLabel("DECIDED"), "Decided")
        XCTAssertEqual(TaskPresentation.approvalStateLabel("WEIRD"), "WEIRD")
        XCTAssertEqual(TaskPresentation.kindLabel("CORRECTION"), "Correction")
        XCTAssertEqual(TaskPresentation.kindLabel("FINAL"), "Final")
        XCTAssertEqual(TaskPresentation.controlKindLabel("REQUEST_STOP"), "Request stop")
        XCTAssertEqual(TaskPresentation.controlKindLabel("CANCEL_RUN"), "Cancel run")
        XCTAssertEqual(TaskPresentation.controlKindLabel("REQUEST_REPLAN"), "Replan")
        XCTAssertEqual(TaskPresentation.controlKindLabel("OTHER"), "OTHER")
        XCTAssertEqual(TaskPresentation.approvalStateTone("EXPIRED"), .warning)
        XCTAssertEqual(TaskPresentation.approvalStateTone("SUPERSEDED"), .neutral)
    }

    func testRemainingSecondsText() {
        XCTAssertNil(TaskPresentation.remainingSecondsText(nil))
        XCTAssertEqual(TaskPresentation.remainingSecondsText(0), "expired")
        XCTAssertEqual(TaskPresentation.remainingSecondsText(-5), "expired")
        XCTAssertEqual(TaskPresentation.remainingSecondsText(42), "42s remaining")
        XCTAssertEqual(TaskPresentation.remainingSecondsText(90), "1m 30s remaining")
        XCTAssertEqual(TaskPresentation.remainingSecondsText(3660), "1h 1m remaining")
    }

    func testGuidanceForHoldingAndWaitingDecisionWithReplanControl() {
        let holding = TaskPresentation.guidance(for: makeTaskDetail(phase: "HOLDING", approvals: []))
        XCTAssertEqual(holding.title, "Holding")
        XCTAssertTrue(holding.message.contains("P3"))
        XCTAssertTrue(holding.message.contains("replan"))

        let replanPending = makeControl(id: "cmd-replan", kind: "REQUEST_REPLAN", status: "PENDING")
        let pendingGuidance = TaskPresentation.guidance(
            for: makeTaskDetail(phase: "WAITING_DECISION", approvals: [], control: replanPending)
        )
        XCTAssertEqual(pendingGuidance.tone, .pending)
        XCTAssertTrue(pendingGuidance.title.contains("Replan queued"))
        XCTAssertTrue(pendingGuidance.message.contains("WAITING_DECISION"))
        XCTAssertTrue(pendingGuidance.message.contains("superseded"))

        let replanApplied = makeControl(id: "cmd-replan", kind: "REQUEST_REPLAN", status: "APPLIED")
        let appliedGuidance = TaskPresentation.guidance(
            for: makeTaskDetail(phase: "WAITING_DECISION", approvals: [], control: replanApplied)
        )
        XCTAssertEqual(appliedGuidance.tone, .success)
        XCTAssertTrue(appliedGuidance.title.contains("Replan acknowledged"))
        XCTAssertTrue(appliedGuidance.message.contains("P3"))
        XCTAssertFalse(appliedGuidance.message.contains("web client"))

        let replanDegraded = makeControl(id: "cmd-replan", kind: "REQUEST_REPLAN", status: "UNKNOWN")
        let degradedGuidance = TaskPresentation.guidance(
            for: makeTaskDetail(phase: "WAITING_DECISION", approvals: [], control: replanDegraded)
        )
        XCTAssertEqual(degradedGuidance.tone, .warning)
        XCTAssertTrue(degradedGuidance.message.contains("P3"))
        XCTAssertTrue(degradedGuidance.message.contains("retry Replan"))
        XCTAssertFalse(degradedGuidance.message.contains("web client"))
    }

    func testStoppingDegradedGuidanceMentionsRetryAndNeverClaimsCancelled() {
        for status in ["UNSUPPORTED", "REJECTED", "UNKNOWN", "EXPIRED"] {
            let control = makeControl(id: "cmd-degraded", kind: "REQUEST_STOP", status: status)
            let detail = makeTaskDetail(phase: "STOPPING", approvals: [], control: control)
            let guidance = TaskPresentation.guidance(for: detail)
            XCTAssertTrue(guidance.message.contains("not confirmed"), status)
            XCTAssertTrue(guidance.message.contains("Retry stop/cancel is available"), status)
            XCTAssertTrue(guidance.message.contains("not cancelled") || guidance.message.contains("NOT cancelled") || guidance.message.contains("cancellation is not confirmed"), status)
            let summary = TaskPresentation.controlSummary(for: detail)
            XCTAssertTrue(summary?.detail?.contains("Retry stop/cancel is available") ?? false, status)
        }
    }

    func testControlSummaryForSteerRunsUsesSteerDeliverySemantics() {
        XCTAssertEqual(TaskPresentation.controlKindLabel("STEER_RUN"), "Steer active turn")

        let pending = makeControl(id: "cmd-steer-1", kind: "STEER_RUN", status: "PENDING", instruction: "Prefer smaller edits.")
        let pendingDetail = makeTaskDetail(phase: "RUNNING", approvals: [], control: pending)
        let pendingSummary = TaskPresentation.controlSummary(for: pendingDetail)
        XCTAssertEqual(pendingSummary?.tone, .pending)
        XCTAssertTrue(pendingSummary?.headline.contains("Steer queued") ?? false)
        XCTAssertTrue(pendingSummary?.detail?.contains("It is NOT delivered yet") ?? false)
        XCTAssertFalse(pendingSummary?.detail?.contains("Steer delivered") ?? true)

        let applied = makeControl(
            id: "cmd-steer-2",
            kind: "STEER_RUN",
            status: "APPLIED",
            receipt: ControlReceipt(receiptSeq: "1", status: "APPLIED", nativeRef: "turn-9", observedAt: "2026-12-23T06:00:01Z", reason: "steer delivered to active turn"),
            instruction: "Prefer smaller edits.",
            createdAt: "2026-12-23T06:00:00Z"
        )
        let appliedSummary = TaskPresentation.controlSummary(for: makeTaskDetail(phase: "RUNNING", approvals: [], control: applied))
        XCTAssertEqual(appliedSummary?.tone, .success)
        XCTAssertTrue(appliedSummary?.headline.contains("Steer delivered") ?? false)
        XCTAssertTrue(appliedSummary?.detail?.contains("not goal approval or execution proof") ?? false)
        XCTAssertTrue(appliedSummary?.detail?.contains("nativeRef: turn-9") ?? false)

        let rejected = makeControl(
            id: "cmd-steer-3",
            kind: "STEER_RUN",
            status: "REJECTED",
            receipt: ControlReceipt(receiptSeq: "1", status: "REJECTED", reason: "stale: no active turn to steer"),
            instruction: "Too late."
        )
        let rejectedSummary = TaskPresentation.controlSummary(for: makeTaskDetail(phase: "RUNNING", approvals: [], control: rejected))
        XCTAssertEqual(rejectedSummary?.tone, .error)
        XCTAssertTrue(rejectedSummary?.headline.contains("Steer rejected") ?? false)
        XCTAssertTrue(rejectedSummary?.detail?.contains("stale: no active turn to steer") ?? false)
        XCTAssertTrue(rejectedSummary?.detail?.contains("not applied") ?? false)
    }
}
