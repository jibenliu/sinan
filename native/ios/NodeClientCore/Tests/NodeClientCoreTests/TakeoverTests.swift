import XCTest
@testable import NodeClientCore

final class TakeoverTests: XCTestCase {
    private let devConfiguration = makeDevConfiguration()
    private let trustedConfiguration = makeTrustedConfiguration()

    private func devAPI(_ transport: MockTransport) -> NodeClientAPI {
        NodeClientAPI(
            configuration: devConfiguration,
            identity: .dev(actor: "actor:U7"),
            transport: transport
        )
    }

    private func trustedAPI(_ transport: MockTransport) -> NodeClientAPI {
        NodeClientAPI(
            configuration: trustedConfiguration,
            identity: makeTrustedIdentity(),
            transport: transport
        )
    }

    private func takeoverTask(
        taskID: String = "task-1",
        phase: String = "AWAITING_ACCEPTANCE",
        rev: String = "5",
        goalVersion: String = "1",
        runID: String? = "run-1",
        epoch: String? = "1",
        control: ControlCommand? = nil,
        approvals: [Approval] = [],
        latestTakeover: JSONValue? = nil,
        latestHandoff: JSONValue? = nil,
        currentRunNodeID: String? = "N3"
    ) -> TaskDetail {
        TaskDetail(
            taskId: taskID,
            projectId: "P9",
            creator: "actor:U7",
            clientTaskId: "ios-task-1",
            goalVersion: goalVersion,
            phase: phase,
            rev: rev,
            currentRunId: runID,
            currentRunEpoch: epoch,
            currentRunNodeId: currentRunNodeID,
            latestControlCommand: control,
            latestHandoff: latestHandoff,
            latestTakeover: latestTakeover,
            goal: GoalText.sample(),
            approvals: approvals
        )
    }

    private func httpError(status: Int, code: String, message: String) -> HTTPResponse {
        jsonResponse(status: status, json: #"{"code":"\#(code)","message":"\#(message)"}"#)
    }

    // MARK: - Availability / gating

    func testSafePhasesAllowTakeoverWithRunEpochAndNoBusyControl() {
        for phase in ["HOLDING", "WAITING_DECISION", "AWAITING_ACCEPTANCE"] {
            let task = takeoverTask(phase: phase, approvals: phase == "WAITING_DECISION" ? [makeApproval()] : [])
            let availability = TakeoverPlanner.availability(for: task)
            XCTAssertTrue(availability.safePhase, phase)
            XCTAssertFalse(availability.activeTurnPhase, phase)
            XCTAssertTrue(availability.canTakeover, phase)
            XCTAssertTrue(availability.isVisible, phase)
            XCTAssertEqual(availability.runId, "run-1")
            XCTAssertEqual(availability.epoch, "1")
            XCTAssertEqual(availability.expectedRev, "5")
            XCTAssertNil(availability.anyBusyControl)
            XCTAssertTrue(availability.stateText.contains("same-node takeover is available"), availability.stateText)
            XCTAssertTrue(availability.stateText.contains("goal v1 stays unchanged"))
            XCTAssertTrue(availability.stateText.contains("pending approvals will be superseded"))
            XCTAssertTrue(availability.stateText.contains("queues a new run/thread on the current node"))
            XCTAssertTrue(availability.stateText.contains("Choose an online target node for cross-node bundle relay, or keep the same-node fork"))
            XCTAssertEqual(availability.sourceNodeID, "N3")
            XCTAssertFalse(availability.hasLatestTakeover)
            XCTAssertFalse(availability.takeoverInProgress)
            XCTAssertEqual(availability.progressState, "")
            XCTAssertTrue(availability.hint.contains("Explicit same-node takeover closes the current run"))
            XCTAssertTrue(availability.hint.contains("workspace is preserved via the node's fork/handoff"))
            XCTAssertTrue(availability.hint.contains("goal version stays unchanged"))
            XCTAssertTrue(availability.hint.contains("pending approvals are superseded and in-flight controls are expired"))
            XCTAssertTrue(availability.hint.contains("Only the task creator (same subject) may take over"))
            XCTAssertTrue(availability.hint.contains("HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE"))
            XCTAssertTrue(availability.hint.contains("stop or cancel an active turn first"))
            XCTAssertTrue(availability.hint.contains("Cross-node takeover is optional"))
            XCTAssertTrue(availability.hint.contains("EXPORT_PENDING → READY → CLAIMED"))
            XCTAssertTrue(availability.hint.contains("bundle bytes are never shown"))
        }
    }

    func testActiveTurnPhasesAndOtherPhasesAreGated() {
        for phase in ["PREPARING", "CORRECTING", "RUNNING"] {
            let availability = TakeoverPlanner.availability(for: takeoverTask(phase: phase))
            XCTAssertFalse(availability.safePhase, phase)
            XCTAssertTrue(availability.activeTurnPhase, phase)
            XCTAssertFalse(availability.canTakeover, phase)
            XCTAssertFalse(availability.isVisible, phase)
            XCTAssertTrue(availability.stateText.contains("stop or cancel the active turn first"), availability.stateText)
            XCTAssertTrue(availability.stateText.contains(phase))
        }
        for phase in ["QUEUED", "STOPPING", "CANCELLED", "DONE", "BLOCKED", "FAILED"] {
            let availability = TakeoverPlanner.availability(for: takeoverTask(phase: phase))
            XCTAssertFalse(availability.safePhase, phase)
            XCTAssertFalse(availability.activeTurnPhase, phase)
            XCTAssertFalse(availability.canTakeover, phase)
            XCTAssertFalse(availability.isVisible, phase)
            XCTAssertTrue(availability.stateText.contains("Takeover is only available in HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE"), availability.stateText)
        }
    }

    func testSafePhaseRequiresKnownRunAndEpoch() {
        let noRun = takeoverTask(phase: "HOLDING", runID: nil, epoch: nil)
        let noRunAvailability = TakeoverPlanner.availability(for: noRun)
        XCTAssertTrue(noRunAvailability.safePhase)
        XCTAssertFalse(noRunAvailability.canTakeover)
        XCTAssertTrue(noRunAvailability.stateText.contains("current run or epoch is not known yet"))

        let noEpoch = takeoverTask(phase: "HOLDING", runID: "run-1", epoch: nil)
        XCTAssertFalse(TakeoverPlanner.availability(for: noEpoch).canTakeover)

        var noEpochNoApprovals = noEpoch
        noEpochNoApprovals = TaskDetail(
            taskId: "task-1",
            projectId: "P9",
            creator: "actor:U7",
            clientTaskId: "ios-task-1",
            goalVersion: "1",
            phase: "HOLDING",
            rev: "5",
            currentRunId: "run-1",
            currentRunEpoch: nil,
            latestControlCommand: nil,
            goal: GoalText.sample(),
            approvals: []
        )
        XCTAssertFalse(TakeoverPlanner.availability(for: noEpochNoApprovals).canTakeover)

        let epochFromApprovalFacts = TaskDetail(
            taskId: "task-1",
            projectId: "P9",
            creator: "actor:U7",
            clientTaskId: "ios-task-1",
            goalVersion: "1",
            phase: "WAITING_DECISION",
            rev: "5",
            currentRunId: "run-1",
            currentRunEpoch: nil,
            latestControlCommand: nil,
            goal: GoalText.sample(),
            approvals: [
                makeApproval(
                    id: "approval-1",
                    taskID: "task-1",
                    taskRev: "5",
                    boundFacts: [
                        "taskId": .string("task-1"),
                        "runId": .string("run-1"),
                        "epoch": .string("3"),
                        "workspaceRev": .string("W0"),
                    ]
                )
            ]
        )
        let fallback = TakeoverPlanner.availability(for: epochFromApprovalFacts)
        XCTAssertEqual(fallback.epoch, "3")
        XCTAssertTrue(fallback.canTakeover)
    }

    func testAnyBusyControlBlocksTakeoverWhileTerminalDoesNot() {
        let busyControls = [
            makeControl(id: "cmd-replan", kind: "REQUEST_REPLAN", status: "PENDING"),
            makeControl(id: "cmd-steer", kind: "STEER_RUN", status: "PENDING", instruction: "go"),
            makeControl(id: "cmd-steer", kind: "STEER_RUN", status: "DELIVERED", instruction: "go"),
            makeControl(id: "cmd-steer", kind: "STEER_RUN", status: "ACCEPTED", instruction: "go"),
        ]
        for control in busyControls {
            let task = takeoverTask(phase: "WAITING_DECISION", control: control)
            let availability = TakeoverPlanner.availability(for: task)
            XCTAssertTrue(availability.safePhase)
            XCTAssertFalse(availability.canTakeover, "\(control.kind) \(control.status) must block takeover")
            XCTAssertEqual(availability.anyBusyControl?.commandId, control.commandId)
            XCTAssertTrue(availability.stateText.contains("Takeover is disabled while"), availability.stateText)
            XCTAssertTrue(availability.stateText.contains(control.commandId))
            XCTAssertTrue(availability.stateText.contains(control.status))
            XCTAssertTrue(availability.stateText.contains("stop/cancel/P3/P4 remain usable"))
        }
        for status in ["APPLIED", "REJECTED", "UNSUPPORTED", "EXPIRED", "UNKNOWN"] {
            let control = makeControl(id: "cmd-done", kind: "REQUEST_REPLAN", status: status)
            let availability = TakeoverPlanner.availability(for: takeoverTask(phase: "WAITING_DECISION", control: control))
            XCTAssertNil(availability.anyBusyControl, status)
            XCTAssertTrue(availability.canTakeover, status)
        }
    }

    // MARK: - Reason validation / confirmation

    func testReasonValidationTrimsBoundsAndRejectsNUL() {
        XCTAssertEqual(TakeoverPlanner.validateReason("  fresh thread  ").trimmed, "fresh thread")
        XCTAssertNil(TakeoverPlanner.validateReason("fresh thread").error)
        XCTAssertEqual(
            TakeoverPlanner.validateReason("   ").error,
            "Enter a non-empty takeover reason; whitespace-only reasons are not sent."
        )
        XCTAssertEqual(
            TakeoverPlanner.validateReason("").error,
            "Enter a non-empty takeover reason; whitespace-only reasons are not sent."
        )
        XCTAssertEqual(
            TakeoverPlanner.validateReason("bad\u{0000}reason").error,
            "Takeover reason must not contain NUL characters."
        )
        let maxReason = String(repeating: "😀", count: 1000) // 1000 code points, 2000 UTF-16 units
        let maxValidation = TakeoverPlanner.validateReason(maxReason)
        XCTAssertNil(maxValidation.error)
        XCTAssertEqual(maxValidation.trimmed.unicodeScalars.count, 1000)
        let tooLong = String(repeating: "x", count: 1001)
        XCTAssertEqual(
            TakeoverPlanner.validateReason(tooLong).error,
            "Takeover reason is too long: 1001 characters after trimming (max 1000)."
        )
        XCTAssertNil(TakeoverPlanner.validateReason("line one\nline two").error)
    }

    func testBoundedReasonDisplaySanitizesAndBounds() {
        XCTAssertNil(TakeoverPlanner.boundedReasonDisplay("   "))
        XCTAssertNil(TakeoverPlanner.boundedReasonDisplay(nil))
        let sanitized = TakeoverPlanner.boundedReasonDisplay("reason\u{0000}<b>x</b>\nnext")
        XCTAssertEqual(sanitized, "reason\u{FFFD}<b>x</b> next")
        let long = String(repeating: "r", count: 1200)
        let display = TakeoverPlanner.boundedReasonDisplay(long)
        XCTAssertEqual(display?.unicodeScalars.count, TakeoverPlanner.maxReasonDisplayChars)
        XCTAssertTrue(display?.hasSuffix("…") == true)
    }

    func testPrepareRequiresExplicitConfirmation() {
        let task = takeoverTask()
        XCTAssertThrowsError(try TakeoverPlanner.prepare(task: task, reason: "fresh thread", confirmed: false)) { error in
            guard let client = error as? ClientError else { return XCTFail("expected ClientError") }
            XCTAssertEqual(client.kind, .invalidRequest)
            XCTAssertEqual(client.message, "Confirm the takeover checkbox before sending; no takeover was queued.")
        }
    }

    func testPrepareBuildsSameNodeRequestAndDeterministicKey() throws {
        let task = takeoverTask(phase: "AWAITING_ACCEPTANCE", rev: "5", runID: "run-1", epoch: "1")
        let preparation = try TakeoverPlanner.prepare(task: task, reason: "  fresh thread  ", confirmed: true)
        XCTAssertEqual(preparation.taskID, "task-1")
        XCTAssertEqual(preparation.request.expectedTaskRev, "5")
        XCTAssertEqual(preparation.request.runId, "run-1")
        XCTAssertEqual(preparation.request.epoch, "1")
        XCTAssertEqual(preparation.request.reason, "fresh thread")
        XCTAssertEqual(preparation.runID, "run-1")
        XCTAssertEqual(preparation.epoch, "1")
        XCTAssertEqual(preparation.reason, "fresh thread")
        XCTAssertEqual(preparation.sourceNodeID, "N3")
        XCTAssertNil(preparation.targetNodeID)
        XCTAssertFalse(preparation.isCrossNode)
        XCTAssertNil(preparation.targetNode)
        XCTAssertTrue(preparation.confirmationText.contains("Take over run run-1 (epoch 1) on the same node?"))
        XCTAssertTrue(preparation.confirmationText.contains("as a fork of the current workspace (no workspace bundle export; the default same-node path needs no target-node picker)"))
        XCTAssertTrue(preparation.confirmationText.contains("cross-node takeover is available by selecting another online target node above"))
        XCTAssertTrue(preparation.confirmationText.contains("workspace is preserved via the node's fork/handoff"))
        XCTAssertTrue(preparation.confirmationText.contains("goal version stays v1 unchanged"))
        XCTAssertTrue(preparation.confirmationText.contains("pending approvals are superseded and in-flight controls are expired"))
        XCTAssertTrue(preparation.confirmationText.contains("Only the task creator (same subject) may take over (F25)"))
        XCTAssertTrue(preparation.confirmationText.contains("Takeover is not complete until the node claims the new START_RUN"))
        XCTAssertTrue(preparation.confirmationText.contains("the task becomes QUEUED, not done, cancelled or approved"))
        XCTAssertTrue(preparation.confirmationText.contains("Confirm with the checkbox and a reason"))
        XCTAssertTrue(preparation.idempotencyKey.hasPrefix("nodeclient-takeover:task-1:5:run-1:1:12:"))
        XCTAssertEqual(preparation.idempotencyKey, TakeoverPlanner.idempotencyKey(taskID: "task-1", expectedRev: "5", runID: "run-1", epoch: "1", reason: "fresh thread"))

        // Encoded body has exactly the four same-node fields; no targetNodeId.
        let encoded = try JSONEncoder().encode(preparation.request)
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: encoded) as? [String: Any])
        XCTAssertEqual(Set(object.keys), ["expectedTaskRev", "runId", "epoch", "reason"])
        XCTAssertNil(object["targetNodeId"])
        XCTAssertEqual(object["expectedTaskRev"] as? String, "5")
        XCTAssertEqual(object["runId"] as? String, "run-1")
        XCTAssertEqual(object["epoch"] as? String, "1")
        XCTAssertEqual(object["reason"] as? String, "fresh thread")

        // Same state+reason -> same key; changed reason/rev/run/epoch -> new key.
        let sameAgain = try TakeoverPlanner.prepare(task: task, reason: "fresh thread", confirmed: true)
        XCTAssertEqual(sameAgain.idempotencyKey, preparation.idempotencyKey)
        let changedReason = try TakeoverPlanner.prepare(task: task, reason: "different reason", confirmed: true)
        XCTAssertNotEqual(changedReason.idempotencyKey, preparation.idempotencyKey)
        let changedRev = try TakeoverPlanner.prepare(task: takeoverTask(rev: "6"), reason: "fresh thread", confirmed: true)
        XCTAssertNotEqual(changedRev.idempotencyKey, preparation.idempotencyKey)
        let changedRun = try TakeoverPlanner.prepare(task: takeoverTask(runID: "run-2"), reason: "fresh thread", confirmed: true)
        XCTAssertNotEqual(changedRun.idempotencyKey, preparation.idempotencyKey)
        let changedEpoch = try TakeoverPlanner.prepare(task: takeoverTask(epoch: "2"), reason: "fresh thread", confirmed: true)
        XCTAssertNotEqual(changedEpoch.idempotencyKey, preparation.idempotencyKey)
    }

    func testPrepareRejectsInvalidPhasesAndBusyControls() {
        for phase in ["PREPARING", "CORRECTING", "RUNNING"] {
            XCTAssertThrowsError(try TakeoverPlanner.prepare(task: takeoverTask(phase: phase), reason: "r", confirmed: true)) { error in
                let client = error as? ClientError
                XCTAssertEqual(client?.kind, .invalidRequest)
                XCTAssertTrue(client?.message.contains("cancel/stop before takeover") == true, client?.message ?? "")
            }
        }
        for phase in ["QUEUED", "STOPPING", "DONE", "CANCELLED", "BLOCKED", "FAILED"] {
            XCTAssertThrowsError(try TakeoverPlanner.prepare(task: takeoverTask(phase: phase), reason: "r", confirmed: true)) { error in
                let client = error as? ClientError
                XCTAssertTrue(client?.message.contains("takeover requires HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE") == true, client?.message ?? "")
            }
        }
        XCTAssertThrowsError(try TakeoverPlanner.prepare(task: takeoverTask(runID: nil, epoch: nil), reason: "r", confirmed: true)) { error in
            XCTAssertTrue((error as? ClientError)?.message.contains("run or epoch is not known") == true)
        }
        let busy = takeoverTask(phase: "WAITING_DECISION", control: makeControl(id: "cmd-busy", kind: "REQUEST_REPLAN", status: "PENDING"))
        XCTAssertThrowsError(try TakeoverPlanner.prepare(task: busy, reason: "r", confirmed: true)) { error in
            XCTAssertTrue((error as? ClientError)?.message.contains("cmd-busy") == true)
            XCTAssertTrue((error as? ClientError)?.message.contains("PENDING") == true)
        }
        XCTAssertThrowsError(try TakeoverPlanner.prepare(task: takeoverTask(phase: "HOLDING", rev: "abc"), reason: "r", confirmed: false)) { error in
            XCTAssertTrue((error as? ClientError)?.message.contains("Confirm the takeover checkbox") == true)
        }
        XCTAssertThrowsError(try TakeoverPlanner.prepare(task: takeoverTask(phase: "HOLDING", rev: "abc"), reason: "r", confirmed: true)) { error in
            XCTAssertTrue((error as? ClientError)?.message.contains("not a non-negative integer") == true)
        }
    }

    // MARK: - Outcome / tracker

    func testAcceptedDecodingAndQueuedOutcomeIsNotComplete() throws {
        let json = Data("""
        {"taskId":"task-1","fromRunId":"run-1","targetNodeId":"N3","commandId":"cmd-take-1","phase":"QUEUED","taskRev":6,"goalVersion":1,"reason":"fresh thread"}
        """.utf8)
        let accepted = try JSONDecoder().decode(TakeoverAccepted.self, from: json)
        XCTAssertEqual(accepted.taskId, "task-1")
        XCTAssertEqual(accepted.fromRunId, "run-1")
        XCTAssertEqual(accepted.targetNodeId, "N3")
        XCTAssertEqual(accepted.commandId, "cmd-take-1")
        XCTAssertEqual(accepted.phase, "QUEUED")
        XCTAssertEqual(accepted.taskRev, "6")
        XCTAssertEqual(accepted.goalVersion, "1")
        XCTAssertEqual(accepted.reason, "fresh thread")
        XCTAssertNil(accepted.takeoverID)
        XCTAssertNil(accepted.state)

        let outcome = TakeoverPlanner.outcome(for: accepted, reason: "fresh thread")
        XCTAssertEqual(outcome.tone, .pending)
        XCTAssertFalse(outcome.isComplete)
        XCTAssertEqual(outcome.title, "Takeover queued — awaiting new run")
        XCTAssertTrue(outcome.message.contains("Takeover queued: task QUEUED rev 6"))
        XCTAssertTrue(outcome.message.contains("goal v1 unchanged"))
        XCTAssertTrue(outcome.message.contains("awaiting new START_RUN on N3"))
        XCTAssertTrue(outcome.message.contains("new run/thread from run-1"))
        XCTAssertTrue(outcome.message.contains("command cmd-take-1"))
        XCTAssertTrue(outcome.message.contains("This is not complete yet"))
        XCTAssertTrue(outcome.message.contains("handoff card appears after the node claims the new run"))
        XCTAssertFalse(outcome.message.contains("Takeover complete"))
        XCTAssertEqual(outcome.reason, "fresh thread")
    }

    func testTrackerClearsOnlyWhenNewRunOrHandoffAppears() {
        let accepted = TakeoverAccepted(
            taskId: "task-1",
            fromRunId: "run-1",
            targetNodeId: "N3",
            commandId: "cmd-take-1",
            phase: "QUEUED",
            taskRev: "6",
            goalVersion: "1",
            reason: "fresh thread"
        )
        let outcome = TakeoverPlanner.outcome(for: accepted, reason: "fresh thread")
        let tracker = TakeoverTracker(outcome: outcome, queuedAt: Date(timeIntervalSince1970: 1_800_000_000))
        XCTAssertTrue(tracker.stateText.contains("Takeover queued — awaiting new START_RUN on N3"))
        XCTAssertTrue(tracker.stateText.contains("not complete yet"))
        XCTAssertTrue(tracker.queuedMessage.contains("task is QUEUED at rev 6"))
        XCTAssertTrue(tracker.queuedMessage.contains("goal v1 unchanged"))
        XCTAssertTrue(tracker.queuedMessage.contains("command cmd-take-1"))
        XCTAssertTrue(tracker.queuedMessage.contains("not complete"))
        XCTAssertTrue(tracker.queuedMessage.contains("handoff card appears after the node claims the new run"))
        XCTAssertEqual(tracker.targetNodeDisplay, "N3")
        XCTAssertEqual(tracker.reasonDisplay, "fresh thread")

        // Still QUEUED, old run gone, no handoff -> tracker stays active.
        let queued = takeoverTask(taskID: "task-1", phase: "QUEUED", rev: "6", runID: nil, epoch: nil)
        XCTAssertFalse(tracker.isSatisfied(by: queued))

        // New run claimed -> satisfied.
        let preparingNewRun = takeoverTask(taskID: "task-1", phase: "PREPARING", rev: "7", runID: "run-2", epoch: "2")
        XCTAssertTrue(tracker.isSatisfied(by: preparingNewRun))

        // Handoff present -> satisfied even if currentRunId is missing in a stub.
        let withHandoff = TaskDetail(
            taskId: "task-1",
            projectId: "P9",
            creator: "actor:U7",
            clientTaskId: "ios-task-1",
            goalVersion: "1",
            phase: "QUEUED",
            rev: "6",
            currentRunId: nil,
            currentRunEpoch: nil,
            latestControlCommand: nil,
            latestHandoff: .object(["handoffId": .string("handoff-1"), "fromRunId": .string("run-1"), "toRunId": .string("run-2")]),
            goal: nil,
            approvals: []
        )
        XCTAssertTrue(tracker.isSatisfied(by: withHandoff))

        // Phase left QUEUED without a current run -> satisfied (no longer queued).
        let cancelled = takeoverTask(taskID: "task-1", phase: "CANCELLED", rev: "7", runID: nil, epoch: nil)
        XCTAssertTrue(tracker.isSatisfied(by: cancelled))

        // Different task -> satisfied (caller clears by task id).
        let otherTask = takeoverTask(taskID: "task-2", phase: "QUEUED", rev: "6", runID: nil, epoch: nil)
        XCTAssertTrue(tracker.isSatisfied(by: otherTask))
    }

    // MARK: - Failure mapping

    func testFailureMappingCoversAllTakeoverCodes() {
        let cases: [(Int, String, String, Bool)] = [
            (409, "REV_CONFLICT", "rev", true),
            (409, "RUN_CONFLICT", "run", true),
            (412, "EPOCH_STALE", "epoch", true),
            (409, "INVALID_TASK_STATE", "cancel/stop before takeover", true),
            (409, "KEY_REUSED", "key", true),
            (409, "NO_ACTIVE_RUN", "no active run", true),
            (409, "NO_NODE_TARGET", "no node", true),
            (403, "FORBIDDEN", "creator", false),
            (401, "UNAUTHENTICATED", "auth", false),
            (403, "NODE_FORBIDDEN", "node", false),
            (409, "TARGET_NODE_UNAVAILABLE", "offline", true),
        ]
        for (status, code, message, refresh) in cases {
            let error = ClientError(kind: .conflict, status: status, code: code, message: message)
            let failure = TakeoverPlanner.failure(for: error)
            XCTAssertEqual(failure.code, code)
            XCTAssertEqual(failure.title, "Takeover not queued")
            XCTAssertEqual(failure.shouldRefresh, refresh, code)
            XCTAssertFalse(failure.message.isEmpty, code)
            XCTAssertTrue(failure.message.contains(code) || failure.message.contains(message), "\(code): \(failure.message)")
        }
        let active = TakeoverPlanner.failure(for: ClientError(kind: .conflict, status: 409, code: "INVALID_TASK_STATE", message: "cancel/stop before takeover"))
        XCTAssertTrue(active.message.contains("cancel/stop before takeover"))
        let genericState = TakeoverPlanner.failure(for: ClientError(kind: .conflict, status: 409, code: "INVALID_TASK_STATE", message: "not allowed"))
        XCTAssertTrue(genericState.message.contains("HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE"))
        let forbidden = TakeoverPlanner.failure(for: ClientError(kind: .forbidden, status: 403, code: "FORBIDDEN", message: "run takeover requires the task creator subject"))
        XCTAssertTrue(forbidden.message.contains("Only the task creator (same subject) may take over"))
        XCTAssertTrue(forbidden.message.contains("target-node selection does not change authorization"))
        let node = TakeoverPlanner.failure(for: ClientError(kind: .forbidden, status: 403, code: "NODE_FORBIDDEN", message: "node headers not accepted"))
        XCTAssertTrue(node.hint?.contains("never sends node tokens or X-Node-Id") == true)
        let target = TakeoverPlanner.failure(for: ClientError(kind: .conflict, status: 409, code: "TARGET_NODE_UNAVAILABLE", message: "offline"))
        XCTAssertTrue(target.message.contains("Choose an online target node in the same project or same-node takeover"))
        XCTAssertTrue(target.message.contains("The task and node list have been refreshed"))
        XCTAssertTrue(target.hint?.contains("Refresh the project nodes") == true)
        XCTAssertTrue(target.shouldRefresh)
        let unknown = TakeoverPlanner.failure(for: ClientError(kind: .server, status: 500, code: "INTERNAL", message: "boom"))
        XCTAssertFalse(unknown.shouldRefresh)
        XCTAssertTrue(unknown.message.contains("boom"))
    }

    // MARK: - Q1 latestTakeover progress

    func testLatestTakeoverStateParsingAndProgressMessages() {
        if case .missing = TakeoverPlanner.latestState(for: nil) {} else { XCTFail("nil must be missing") }
        if case .missing = TakeoverPlanner.latestState(for: .null) {} else { XCTFail("null must be missing") }
        if case .malformed(let reason) = TakeoverPlanner.latestState(for: .string("x")) {
            XCTAssertEqual(reason, "takeover progress is not an object")
        } else {
            XCTFail("string must be malformed")
        }

        let base: [String: JSONValue] = [
            "takeoverId": .string("takeover-1"),
            "taskId": .string("task-1"),
            "fromRunId": .string("run-1"),
            "fromEpoch": .string("1"),
            "fromGoalVersion": .string("1"),
            "reason": .string("move run to N4 for a clean thread"),
            "sourceNodeId": .string("N3"),
            "targetNodeId": .string("N4"),
            "exportCommandId": .string("cmd-exp-1"),
            "startCommandId": .string("cmd-start-2"),
            "toRunId": .string("run-2"),
            "bundleDigest": .string("sha256:" + String(repeating: "a", count: 64)),
            "bundleSize": .number(2048),
            "error": .null,
            "createdAt": .string("2026-12-24T09:10:00Z"),
            "updatedAt": .string("2026-12-24T09:12:00Z"),
        ]
        let expectations: [(String, PresentationTone, String)] = [
            ("EXPORT_PENDING", .pending, "Takeover export pending"),
            ("READY", .pending, "Takeover bundle ready"),
            ("CLAIMED", .pending, "Takeover claimed"),
            ("FAILED", .error, "Takeover failed"),
        ]
        for (state, tone, title) in expectations {
            var fields = base
            fields["state"] = .string(state)
            if state == "FAILED" { fields["error"] = .string("bundle upload timed out") }
            guard case .available(let parsed) = TakeoverPlanner.latestState(for: .object(fields)) else {
                return XCTFail("expected available latestTakeover for \(state)")
            }
            XCTAssertEqual(parsed.stateLabel, state)
            XCTAssertEqual(parsed.stateKnown, true)
            XCTAssertEqual(parsed.tone, tone, state)
            XCTAssertEqual(parsed.title, title, state)
            XCTAssertEqual(parsed.takeoverID, "takeover-1")
            XCTAssertEqual(parsed.taskID, "task-1")
            XCTAssertEqual(parsed.sourceNodeID, "N3")
            XCTAssertEqual(parsed.targetNodeID, "N4")
            XCTAssertEqual(parsed.exportCommandID, "cmd-exp-1")
            XCTAssertEqual(parsed.startCommandID, "cmd-start-2")
            XCTAssertEqual(parsed.bundleDigest, "sha256:" + String(repeating: "a", count: 64))
            XCTAssertEqual(parsed.bundleSizeBytes, 2048)
            XCTAssertEqual(parsed.bundleSizeText, "2048 bytes")
            XCTAssertEqual(parsed.bundleSize, "2048 bytes")
            XCTAssertEqual(parsed.fromRunID, "run-1")
            XCTAssertEqual(parsed.fromEpoch, "1")
            XCTAssertEqual(parsed.fromGoalVersion, "1")
            XCTAssertEqual(parsed.reason, "move run to N4 for a clean thread")
            XCTAssertEqual(parsed.toRunID, "run-2")
            XCTAssertTrue(parsed.warnings.isEmpty, "unexpected warnings: \(parsed.warnings)")
        }

        guard case .available(let pending) = TakeoverPlanner.latestState(for: .object(base.merging(["state": .string("EXPORT_PENDING")]) { _, new in new })) else {
            return XCTFail("expected pending")
        }
        XCTAssertEqual(
            TakeoverPlanner.progressText(for: pending, taskPhase: "QUEUED"),
            "Takeover takeover-1: EXPORT_PENDING — exporting workspace from source node N3 to target node N4 (export command cmd-exp-1). Task is QUEUED; this is not complete yet. Awaiting workspace export/relay and the target node's new START_RUN."
        )
        XCTAssertTrue(TakeoverPlanner.progressIsInFlight(pending, currentRunID: nil))

        guard case .available(let ready) = TakeoverPlanner.latestState(for: .object(base.merging(["state": .string("READY")]) { _, new in new })) else {
            return XCTFail("expected ready")
        }
        XCTAssertEqual(
            TakeoverPlanner.progressText(for: ready, taskPhase: "QUEUED"),
            "Takeover takeover-1: READY — workspace bundle is ready (digest sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa, size 2048 bytes) and awaiting target node N4 to claim new START_RUN cmd-start-2. Task is QUEUED; this is not complete yet."
        )
        XCTAssertTrue(TakeoverPlanner.progressIsInFlight(ready, currentRunID: nil))

        guard case .available(let claimed) = TakeoverPlanner.latestState(for: .object(base.merging(["state": .string("CLAIMED")]) { _, new in new })) else {
            return XCTFail("expected claimed")
        }
        XCTAssertEqual(
            TakeoverPlanner.progressText(for: claimed, taskPhase: "PREPARING"),
            "Takeover takeover-1: CLAIMED — target node N4 claimed new run run-2 from source node N3 (start command cmd-start-2). Task is PREPARING; see the run handoff card for prior-run context. Target claim is not task completion or approval."
        )
        XCTAssertFalse(TakeoverPlanner.progressIsInFlight(claimed, currentRunID: "run-2"))
        XCTAssertTrue(TakeoverPlanner.progressIsInFlight(claimed, currentRunID: nil))

        guard case .available(let failed) = TakeoverPlanner.latestState(for: .object(base.merging(["state": .string("FAILED"), "error": .string("bundle upload timed out")]) { _, new in new })) else {
            return XCTFail("expected failed")
        }
        XCTAssertEqual(
            TakeoverPlanner.progressText(for: failed, taskPhase: "BLOCKED"),
            "Takeover takeover-1: FAILED — bundle upload timed out. Task is BLOCKED (BLOCKED, fail-closed); no new run was started and the workspace bundle relay did not complete."
        )
        XCTAssertFalse(TakeoverPlanner.progressIsInFlight(failed, currentRunID: nil))

        var missingState = base
        missingState["state"] = .null
        missingState["takeoverId"] = .null
        missingState["targetNodeId"] = .string("<script>x</script>")
        guard case .available(let degraded) = TakeoverPlanner.latestState(for: .object(missingState)) else {
            return XCTFail("expected best-effort available")
        }
        XCTAssertEqual(degraded.stateLabel, "UNKNOWN")
        XCTAssertEqual(degraded.stateKnown, false)
        XCTAssertEqual(degraded.tone, .warning)
        XCTAssertEqual(degraded.title, "Takeover state unknown")
        XCTAssertEqual(degraded.takeoverID, "—")
        XCTAssertTrue(degraded.warnings.contains(where: { $0.contains("takeover field(s) were missing or malformed") }))
        XCTAssertEqual(degraded.targetNodeID, "<script>x</script>")
        XCTAssertEqual(
            TakeoverPlanner.progressText(for: degraded, taskPhase: "QUEUED"),
            "Takeover —: state UNKNOWN — progress is not recognized; task is QUEUED; no completion is assumed."
        )

        let unknown = base.merging(["state": .string("SOMETHING_NEW")]) { _, new in new }
        guard case .available(let unknownState) = TakeoverPlanner.latestState(for: .object(unknown)) else {
            return XCTFail("expected unknown available")
        }
        XCTAssertEqual(unknownState.tone, .warning)
        XCTAssertEqual(unknownState.stateKnown, false)
        XCTAssertTrue(unknownState.title.contains("SOMETHING_NEW"))
        XCTAssertTrue(unknownState.warnings.contains(where: { $0.contains("Unknown takeover state") }))
        XCTAssertTrue(TakeoverPlanner.progressText(for: unknownState, taskPhase: "QUEUED").contains("no completion is assumed"))

        // bundleSize invalid, missing fields, long text, XSS and archive data.
        var messy = base
        messy["state"] = .string("FAILED")
        messy["bundleSize"] = .string("not-a-number")
        messy["error"] = .string("<img src=x onerror=alert(1)> " + String(repeating: "E", count: 700))
        messy["reason"] = .string("<script>alert(1)</script>" + String(repeating: "Q", count: 700))
        messy["bundleDigest"] = .string("<svg onload=alert(1)>")
        messy["archiveBase64"] = .string("TOP-SECRET-ARCHIVE")
        messy["bundleContent"] = .string("TOP-SECRET-BUNDLE")
        messy["rawManifest"] = .string("TOP-SECRET-MANIFEST")
        messy["createdAt"] = .null
        messy["sourceNodeId"] = .null
        guard case .available(let safe) = TakeoverPlanner.latestState(for: .object(messy)) else {
            return XCTFail("expected best-effort failed")
        }
        XCTAssertNil(safe.bundleSizeBytes)
        XCTAssertEqual(safe.bundleSizeText, "—")
        XCTAssertEqual(safe.errorText.unicodeScalars.count, 512)
        XCTAssertTrue(safe.errorText.hasPrefix("<img src=x onerror=alert(1)>"))
        XCTAssertTrue(safe.errorText.hasSuffix("…"))
        XCTAssertEqual(safe.reason.unicodeScalars.count, 512)
        XCTAssertTrue(safe.reason.hasPrefix("<script>alert(1)</script>"))
        XCTAssertTrue(safe.reason.hasSuffix("…"))
        XCTAssertEqual(safe.bundleDigest, "<svg onload=alert(1)>")
        XCTAssertEqual(safe.sourceNodeID, "—")
        XCTAssertEqCreatedAtPlaceholder(safe)
        XCTAssertTrue(safe.warnings.contains(where: { $0.contains("bundleSize was not a non-negative number") }))
        XCTAssertTrue(safe.warnings.contains(where: { $0.contains("Long takeover text fields were truncated") }))
        XCTAssertTrue(safe.warnings.contains(where: { $0.contains("takeover field(s) were missing or malformed") }))
        let progress = TakeoverPlanner.progressText(for: safe, taskPhase: "BLOCKED")
        XCTAssertTrue(progress.contains("FAILED"))
        XCTAssertTrue(progress.contains("BLOCKED, fail-closed"))
        XCTAssertFalse(progress.contains("TOP-SECRET-ARCHIVE"))
        XCTAssertFalse(progress.contains("TOP-SECRET-BUNDLE"))
        XCTAssertFalse(progress.contains("TOP-SECRET-MANIFEST"))
        XCTAssertTrue(progress.contains("<img src=x onerror=alert(1)>"))
        XCTAssertTrue(safe.reason.contains("<script>alert(1)</script>"))

        // taskId mismatch is advisory in progress warnings.
        let mismatch = TakeoverPlanner.progressWarnings(for: claimed, taskID: "task-OTHER")
        XCTAssertTrue(mismatch.contains(where: { $0.contains("differs from current task task-OTHER") }))
        XCTAssertTrue(TakeoverPlanner.progressWarnings(for: claimed, taskID: "task-1").isEmpty)
    }

    private func XCTAssertEqCreatedAtPlaceholder(_ state: LatestTakeoverState, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertEqual(state.createdAt, "—", file: file, line: line)
    }

    // MARK: - API

    func testTakeoverPostsSameNodeBodyAndIdempotencyKey() async throws {
        let transport = MockTransport { request in
            XCTAssertEqual(request.method, "POST")
            XCTAssertEqual(request.path, "/api/v1/tasks/task-9/takeover")
            return jsonResponse(
                status: 202,
                json: #"{"taskId":"task-9","fromRunId":"run-1","targetNodeId":"N3","commandId":"cmd-take-1","phase":"QUEUED","taskRev":"6","goalVersion":"1","reason":"fresh thread"}"#
            )
        }
        let request = TakeoverRequest(expectedTaskRev: "5", runId: "run-1", epoch: "1", reason: "fresh thread")
        let accepted = try await devAPI(transport).requestTakeover(taskID: "task-9", request: request, idempotencyKey: "nodeclient-takeover:task-9:5:run-1:1:12:abc")
        XCTAssertEqual(accepted.taskId, "task-9")
        XCTAssertEqual(accepted.fromRunId, "run-1")
        XCTAssertEqual(accepted.targetNodeId, "N3")
        XCTAssertEqual(accepted.commandId, "cmd-take-1")
        XCTAssertEqual(accepted.phase, "QUEUED")
        XCTAssertEqual(accepted.taskRev, "6")
        XCTAssertEqual(accepted.goalVersion, "1")
        XCTAssertEqual(accepted.reason, "fresh thread")

        let recorded = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(recorded.header("idempotency-key"), "nodeclient-takeover:task-9:5:run-1:1:12:abc")
        XCTAssertEqual(recorded.header("x-actor"), "actor:U7")
        XCTAssertEqual(recorded.header("content-type"), "application/json")
        XCTAssertNil(recorded.header("x-node-id"))
        XCTAssertNil(recorded.header("x-node-token"))
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: recorded.body ?? Data()) as? [String: Any])
        XCTAssertEqual(Set(body.keys), ["expectedTaskRev", "runId", "epoch", "reason"])
        XCTAssertNil(body["targetNodeId"])
        XCTAssertEqual(body["expectedTaskRev"] as? String, "5")
        XCTAssertEqual(body["runId"] as? String, "run-1")
        XCTAssertEqual(body["epoch"] as? String, "1")
        XCTAssertEqual(body["reason"] as? String, "fresh thread")
    }

    func testTakeoverTrustedModeSendsCookieOnlyAndNoNodeHeaders() async throws {
        let transport = MockTransport { request in
            XCTAssertEqual(request.path, "/api/v1/tasks/task-9/takeover")
            return jsonResponse(
                status: 202,
                json: #"{"taskId":"task-9","fromRunId":"run-1","targetNodeId":"N3","commandId":"cmd-take-1","phase":"QUEUED","taskRev":"6","goalVersion":"1","reason":"r"}"#
            )
        }
        _ = try await trustedAPI(transport).requestTakeover(
            taskID: "task-9",
            request: TakeoverRequest(expectedTaskRev: "5", runId: "run-1", epoch: "1", reason: "fresh thread"),
            idempotencyKey: "k"
        )
        let recorded = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(recorded.header("cookie"), "__Host-sinan_sso=session-cookie-value")
        XCTAssertNil(recorded.header("x-actor"), "trusted mode never sends X-Actor")
        XCTAssertNil(recorded.header("x-node-id"))
        XCTAssertNil(recorded.header("x-node-token"))
        let rawBody = String(data: recorded.body ?? Data(), encoding: .utf8) ?? ""
        XCTAssertFalse(rawBody.contains("targetNodeId"))
        XCTAssertFalse(rawBody.contains("cookie"))
        XCTAssertFalse(rawBody.contains("session-cookie"))
    }

    func testTakeoverValidationRejectsBeforeNetwork() async {
        let transport = MockTransport { _ in
            XCTFail("validation failures must not send a request")
            return jsonResponse(status: 500, json: "{}")
        }
        let api = devAPI(transport)
        let cases: [(TakeoverRequest, String)] = [
            (TakeoverRequest(expectedTaskRev: "abc", runId: "run-1", epoch: "1", reason: "r"), "expectedTaskRev"),
            (TakeoverRequest(expectedTaskRev: "5", runId: "  ", epoch: "1", reason: "r"), "runId"),
            (TakeoverRequest(expectedTaskRev: "5", runId: "run\n1", epoch: "1", reason: "r"), "runId must not contain control characters"),
            (TakeoverRequest(expectedTaskRev: "5", runId: "run-1", epoch: "x", reason: "r"), "epoch"),
            (TakeoverRequest(expectedTaskRev: "5", runId: "run-1", epoch: "1", reason: "   "), "reason"),
            (TakeoverRequest(expectedTaskRev: "5", runId: "run-1", epoch: "1", reason: "bad\u{0000}"), "NUL"),
            (TakeoverRequest(expectedTaskRev: "5", runId: "run-1", epoch: "1", reason: String(repeating: "x", count: 1001)), "at most 1000"),
            (TakeoverRequest(expectedTaskRev: "5", runId: "run-1", epoch: "1", reason: "r", targetNodeId: "  "), "targetNodeId must not be empty"),
            (TakeoverRequest(expectedTaskRev: "5", runId: "run-1", epoch: "1", reason: "r", targetNodeId: "N\n4"), "targetNodeId must not contain control characters"),
            (TakeoverRequest(expectedTaskRev: "5", runId: "run-1", epoch: "1", reason: "r", targetNodeId: String(repeating: "N", count: 129)), "targetNodeId must be at most 128"),
        ]
        for (request, expected) in cases {
            do {
                _ = try await api.requestTakeover(taskID: "task-9", request: request, idempotencyKey: "k")
                XCTFail("expected validation failure for \(expected)")
            } catch let error as ClientError {
                XCTAssertEqual(error.kind, .invalidRequest)
                XCTAssertTrue(error.message.contains(expected), "\(error.message) should contain \(expected)")
            } catch {
                XCTFail("unexpected error: \(error)")
            }
        }
        XCTAssertTrue(transport.requests.isEmpty)
    }

    func testTakeoverErrorResponsesMapToTakeoverFailures() async throws {
        let cases: [(Int, String, String, Bool)] = [
            (409, "REV_CONFLICT", "task revision changed", true),
            (409, "RUN_CONFLICT", "runId does not match", true),
            (412, "EPOCH_STALE", "epoch stale", true),
            (409, "INVALID_TASK_STATE", "cancel/stop before takeover", true),
            (409, "KEY_REUSED", "key reused", true),
            (403, "FORBIDDEN", "run takeover requires the task creator subject", false),
            (401, "UNAUTHENTICATED", "missing subject", false),
            (403, "NODE_FORBIDDEN", "node headers/tokens are not accepted", false),
            (409, "TARGET_NODE_UNAVAILABLE", "target offline", true),
        ]
        for (status, code, message, refresh) in cases {
            let response = httpError(status: status, code: code, message: message)
            let transport = MockTransport { _ in response }
            do {
                _ = try await devAPI(transport).requestTakeover(
                    taskID: "task-9",
                    request: TakeoverRequest(expectedTaskRev: "5", runId: "run-1", epoch: "1", reason: "r"),
                    idempotencyKey: "k"
                )
                XCTFail("expected error for \(code)")
            } catch let error as ClientError {
                XCTAssertEqual(error.code, code)
                let failure = TakeoverPlanner.failure(for: error)
                XCTAssertEqual(failure.code, code)
                XCTAssertEqual(failure.shouldRefresh, refresh, code)
                XCTAssertTrue(failure.message.contains(code) || failure.message.contains(message), "\(code): \(failure.message)")
            } catch {
                XCTFail("unexpected error for \(code): \(error)")
            }
        }
    }

    func testServiceSendTakeoverRequiresConfirmationThenSendsOnce() async throws {
        let transport = MockTransport { _ in
            jsonResponse(
                status: 202,
                json: #"{"taskId":"task-1","fromRunId":"run-1","targetNodeId":"N3","commandId":"cmd-take-1","phase":"QUEUED","taskRev":"6","goalVersion":"1","reason":"fresh thread"}"#
            )
        }
        let service = TaskQueryService(api: devAPI(transport))
        let task = takeoverTask(phase: "AWAITING_ACCEPTANCE", rev: "5", runID: "run-1", epoch: "1")
        do {
            _ = try await service.sendTakeover(task: task, reason: "fresh thread", confirmed: false)
            XCTFail("expected confirmation error")
        } catch let error as ClientError {
            XCTAssertTrue(error.message.contains("Confirm the takeover checkbox"))
        }
        XCTAssertTrue(transport.requests.isEmpty)

        let outcome = try await service.sendTakeover(task: task, reason: "  fresh thread  ", confirmed: true)
        XCTAssertEqual(outcome.accepted.commandId, "cmd-take-1")
        XCTAssertFalse(outcome.isComplete)
        XCTAssertEqual(outcome.tone, .pending)
        XCTAssertEqual(transport.requests.count, 1)
        XCTAssertEqual(transport.requests[0].path, "/api/v1/tasks/task-1/takeover")
        XCTAssertEqual(transport.requests[0].header("idempotency-key"), TakeoverPlanner.idempotencyKey(taskID: "task-1", expectedRev: "5", runID: "run-1", epoch: "1", reason: "fresh thread"))
    }

    func testTakeoverRequestRoundTripAndUnknownFieldsIgnored() throws {
        let encoded = try JSONEncoder().encode(TakeoverRequest(expectedTaskRev: "5", runId: "run-1", epoch: "1", reason: "r"))
        let decoded = try JSONDecoder().decode(TakeoverRequest.self, from: encoded)
        XCTAssertEqual(decoded, TakeoverRequest(expectedTaskRev: "5", runId: "run-1", epoch: "1", reason: "r"))
        let withTarget = Data(#"{"expectedTaskRev":5,"runId":"run-1","epoch":1,"reason":"r","targetNodeId":"N9","unexpected":true}"#.utf8)
        let tolerant = try JSONDecoder().decode(TakeoverRequest.self, from: withTarget)
        XCTAssertEqual(tolerant.expectedTaskRev, "5")
        XCTAssertEqual(tolerant.epoch, "1")
        XCTAssertEqual(tolerant.targetNodeId, "N9")
        let encodedCross = try JSONEncoder().encode(TakeoverRequest(expectedTaskRev: "5", runId: "run-1", epoch: "1", reason: "r", targetNodeId: "N9"))
        let crossObject = try XCTUnwrap(JSONSerialization.jsonObject(with: encodedCross) as? [String: Any])
        XCTAssertEqual(crossObject["targetNodeId"] as? String, "N9")
    }
}
