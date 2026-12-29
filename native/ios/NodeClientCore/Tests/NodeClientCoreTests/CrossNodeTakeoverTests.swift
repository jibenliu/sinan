import XCTest
@testable import NodeClientCore

final class CrossNodeTakeoverTests: XCTestCase {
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

    private func node(_ id: String, online: Bool? = true, lastSeen: String = "2026-12-24T09:00:00Z", capability: String = "K1") -> NodeInfo {
        NodeInfo(
            nodeId: id,
            capabilityRef: capability,
            lastSeen: lastSeen,
            online: online,
            availableActions: ["write"]
        )
    }

    private func takeoverTask(
        taskID: String = "task-1",
        phase: String = "HOLDING",
        rev: String = "4",
        goalVersion: String = "1",
        runID: String? = "run-1",
        epoch: String? = "1",
        currentRunNodeID: String? = "N3",
        control: ControlCommand? = nil,
        approvals: [Approval] = [],
        latestTakeover: JSONValue? = nil,
        latestHandoff: JSONValue? = nil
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

    private func progress(
        state: String,
        taskID: String = "task-1",
        takeoverID: String = "takeover-1",
        source: String = "N3",
        target: String = "N4",
        exportCommand: String? = "cmd-exp-1",
        startCommand: String? = "cmd-start-2",
        toRunID: String? = nil,
        bundleDigest: String? = nil,
        bundleSize: Int? = nil,
        error: String? = nil,
        reason: String = "move run to N4 for a clean thread"
    ) -> JSONValue {
        var fields: [String: JSONValue] = [
            "takeoverId": .string(takeoverID),
            "taskId": .string(taskID),
            "state": .string(state),
            "fromRunId": .string("run-1"),
            "fromEpoch": .string("1"),
            "fromGoalVersion": .string("1"),
            "sourceNodeId": .string(source),
            "targetNodeId": .string(target),
            "reason": .string(reason),
            "createdAt": .string("2026-12-24T09:10:00Z"),
            "updatedAt": .string("2026-12-24T09:12:00Z"),
        ]
        fields["exportCommandId"] = exportCommand.map { .string($0) } ?? .null
        fields["startCommandId"] = startCommand.map { .string($0) } ?? .null
        fields["toRunId"] = toRunID.map { .string($0) } ?? .null
        fields["bundleDigest"] = bundleDigest.map { .string($0) } ?? .null
        fields["bundleSize"] = bundleSize.map { .number(Double($0)) } ?? .null
        fields["error"] = error.map { .string($0) } ?? .null
        return .object(fields)
    }

    private func handoff() -> JSONValue {
        .object([
            "handoffId": .string("handoff-1"),
            "fromRunId": .string("run-1"),
            "toRunId": .string("run-2"),
        ])
    }

    // MARK: - Node directory / picker

    func testNodeDirectoryExcludesCurrentNodeAndDisablesOfflineNodes() {
        let directory = TakeoverNodeDirectory(
            projectID: "P9",
            sourceNodeID: "N3",
            nodes: [
                node("N3"),
                node("N4", online: true, capability: "K2"),
                node("N5", online: false, lastSeen: "2026-12-24T08:00:00Z", capability: "K2"),
                node("N6", online: nil, capability: "K3"),
                node("N4", online: true), // duplicate ignored
                node(""),
            ]
        )
        XCTAssertEqual(directory.nodes.map(\.nodeID), ["N3", "N4", "N5", "N6"])
        XCTAssertEqual(directory.otherNodes.map(\.nodeID), ["N4", "N5", "N6"], "current node N3 is never offered as a cross-node target")
        XCTAssertEqual(directory.otherNodes.map(\.isSelectable), [true, false, true])
        XCTAssertEqual(directory.otherNodes.map(\.statusLabel), ["online", "offline", "online status unknown"])
        XCTAssertEqual(
            directory.otherNodes[0].optionLabel,
            "Target node N4 — workspace bundle transfer · online · last seen 2026-12-24T09:00:00Z"
        )
        XCTAssertEqual(
            directory.otherNodes[1].optionLabel,
            "Target node N5 — workspace bundle transfer · offline · last seen 2026-12-24T08:00:00Z"
        )
        XCTAssertEqual(directory.normalizedSelection(""), nil)
        XCTAssertEqual(directory.normalizedSelection("  "), nil)
        XCTAssertEqual(directory.normalizedSelection("N3"), nil, "current node selection normalizes to same-node")
        XCTAssertEqual(directory.normalizedSelection("N4"), "N4")
        XCTAssertEqual(directory.normalizedSelection("N5"), nil, "offline node cannot be selected")
        XCTAssertEqual(directory.normalizedSelection("N6"), "N6", "unknown online status is selectable; coordinator is authoritative")
        XCTAssertEqual(directory.normalizedSelection("N9"), nil, "unknown node not in directory is not selectable")
        XCTAssertEqual(
            directory.selectionInfo(selectedTargetID: nil),
            "Same-node takeover selected: node N3 forks the workspace via handoff (no bundle relay). 3 other project node(s) available for cross-node takeover."
        )
        XCTAssertEqual(
            directory.selectionInfo(selectedTargetID: "N4"),
            "Cross-node takeover selected: source node N3 exports the workspace as a bundle → coordinator relay → target node N4 imports it before starting the new run/thread. Target status: online; last seen 2026-12-24T09:00:00Z."
        )
        XCTAssertEqual(
            directory.selectionInfo(selectedTargetID: "N5"),
            "Same-node takeover selected: node N3 forks the workspace via handoff (no bundle relay). 3 other project node(s) available for cross-node takeover.",
            "offline/current selection falls back to same-node"
        )
        XCTAssertNil(directory.nodesErrorText)
    }

    func testNodeDirectoryCurrentOnlyEmptyErrorAndTruncation() {
        let currentOnly = TakeoverNodeDirectory(projectID: "P9", sourceNodeID: "N3", nodes: [node("N3")])
        XCTAssertEqual(currentOnly.otherNodes, [])
        XCTAssertEqual(
            currentOnly.selectionInfo(selectedTargetID: nil),
            "Same-node takeover selected: node N3 forks the workspace via handoff (no bundle relay). No other project nodes are available for cross-node takeover (current node: N3)."
        )

        let empty = TakeoverNodeDirectory(projectID: "P9", sourceNodeID: "N3", nodes: [])
        XCTAssertTrue(empty.selectionInfo(selectedTargetID: nil).contains("No other project nodes are available for cross-node takeover (current node: N3)."))

        let noSource = TakeoverNodeDirectory(projectID: "P9", sourceNodeID: nil, nodes: [])
        XCTAssertEqual(
            noSource.selectionInfo(selectedTargetID: nil),
            "Same-node takeover selected: node unknown forks the workspace via handoff (no bundle relay). No project nodes are available for cross-node takeover."
        )

        let failed = TakeoverNodeDirectory(
            projectID: "P9",
            sourceNodeID: "N3",
            nodes: [],
            error: "nodes endpoint down"
        )
        XCTAssertEqual(
            failed.selectionInfo(selectedTargetID: nil),
            "Same-node takeover selected: node N3 forks the workspace via handoff (no bundle relay). Project nodes unavailable; only same-node is offered until Refresh nodes succeeds."
        )
        XCTAssertEqual(
            failed.nodesErrorText,
            "Project nodes could not be loaded (nodes endpoint down); same-node takeover is still available. Use Refresh nodes to retry."
        )

        let loading = TakeoverNodeDirectory(projectID: "P9", sourceNodeID: "N3", nodes: [node("N4")], loading: true)
        XCTAssertTrue(loading.selectionInfo(selectedTargetID: nil).hasSuffix(" Loading project nodes…"))
        XCTAssertTrue(loading.selectionInfo(selectedTargetID: "N4").hasSuffix(" Loading project nodes…"))

        let many = (0..<70).map { node("N\($0)") }
        let bounded = TakeoverNodeDirectory(projectID: "P9", sourceNodeID: "N0", nodes: many)
        XCTAssertEqual(bounded.nodes.count, TakeoverNodeDirectory.maxNodes)
        XCTAssertEqual(bounded.truncatedCount, 6)
        XCTAssertEqual(bounded.truncatedNote, "Showing the first 64 project nodes; 6 more omitted.")
    }

    func testSourceNodeFallsBackToLatestTakeoverWhenCurrentRunNodeMissing() {
        let withCurrent = takeoverTask(currentRunNodeID: "N4", latestTakeover: progress(state: "CLAIMED", source: "N3", target: "N4", toRunID: "run-2"))
        XCTAssertEqual(TakeoverPlanner.sourceNodeID(for: withCurrent), "N4")

        let fallback = takeoverTask(
            phase: "QUEUED",
            runID: nil,
            epoch: nil,
            currentRunNodeID: nil,
            latestTakeover: progress(state: "EXPORT_PENDING", source: "N3", target: "N4")
        )
        XCTAssertEqual(TakeoverPlanner.sourceNodeID(for: fallback), "N3")
        let directory = TakeoverNodeDirectory(
            projectID: "P9",
            sourceNodeID: TakeoverPlanner.sourceNodeID(for: fallback),
            nodes: [node("N3"), node("N4"), node("N5")]
        )
        XCTAssertEqual(directory.otherNodes.map(\.nodeID), ["N4", "N5"])

        let none = takeoverTask(currentRunNodeID: nil)
        XCTAssertEqual(TakeoverPlanner.sourceNodeID(for: none), "")
    }

    func testNodesFetchDecodesOnlineAndUsesProjectScopedRequest() async throws {
        let transport = MockTransport { request in
            XCTAssertEqual(request.method, "GET")
            XCTAssertEqual(request.path, "/api/v1/projects/P9/nodes")
            XCTAssertEqual(request.header("x-actor"), "actor:U7")
            return jsonResponse(
                json: #"{"nodes":[{"nodeId":"N3","capabilityRef":"K1","lastSeen":"2026-12-24T09:00:00Z","online":true,"availableActions":["write"]},{"nodeId":"N4","capabilityRef":"K2","lastSeen":"2026-12-24T08:00:00Z","online":false,"availableActions":["write"]},{"nodeId":"N6","capabilityRef":"K3","lastSeen":"2026-12-24T07:00:00Z","availableActions":[]}]}"#
            )
        }
        let nodes = try await devAPI(transport).fetchNodes(projectID: "P9")
        XCTAssertEqual(nodes.map(\.nodeId), ["N3", "N4", "N6"])
        XCTAssertEqual(nodes.map(\.online), [true, false, nil])
        XCTAssertEqual(nodes[0].lastSeen, "2026-12-24T09:00:00Z")
        XCTAssertEqual(nodes[1].capabilityRef, "K2")
    }

    // MARK: - Cross-node request / key / confirmation

    func testPrepareCrossNodeIncludesTargetAndTargetSpecificKey() throws {
        let task = takeoverTask(phase: "HOLDING", currentRunNodeID: "N3")
        let target = TakeoverTargetNode(nodeID: "N4", capabilityRef: "K2", lastSeen: "2026-12-24T09:00:00Z", online: true)
        let preparation = try TakeoverPlanner.prepare(
            task: task,
            reason: "  move run to N4 for a clean thread  ",
            confirmed: true,
            targetNodeID: "N4",
            targetNode: target
        )
        XCTAssertTrue(preparation.isCrossNode)
        XCTAssertEqual(preparation.sourceNodeID, "N3")
        XCTAssertEqual(preparation.targetNodeID, "N4")
        XCTAssertEqual(preparation.targetNode, target)
        XCTAssertEqual(preparation.request.targetNodeId, "N4")
        XCTAssertEqual(preparation.request.expectedTaskRev, "4")
        XCTAssertEqual(preparation.request.runId, "run-1")
        XCTAssertEqual(preparation.request.epoch, "1")
        XCTAssertEqual(preparation.request.reason, "move run to N4 for a clean thread")

        let encoded = try JSONEncoder().encode(preparation.request)
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: encoded) as? [String: Any])
        XCTAssertEqual(Set(object.keys), ["expectedTaskRev", "runId", "epoch", "reason", "targetNodeId"])
        XCTAssertEqual(object["targetNodeId"] as? String, "N4")

        let expectedKey = "nodeclient-takeover:task-1:4:run-1:1:N4:33:" + String(
            format: "%016llx",
            fnvForTest("move run to N4 for a clean thread")
        )
        XCTAssertEqual(preparation.idempotencyKey, expectedKey)
        XCTAssertTrue(preparation.idempotencyKey.hasPrefix("nodeclient-takeover:task-1:4:run-1:1:N4:33:"))

        let sameNode = try TakeoverPlanner.prepare(task: task, reason: "move run to N4 for a clean thread", confirmed: true)
        XCTAssertFalse(sameNode.isCrossNode)
        XCTAssertNil(sameNode.request.targetNodeId)
        XCTAssertTrue(sameNode.idempotencyKey.hasPrefix("nodeclient-takeover:task-1:4:run-1:1:33:"))
        XCTAssertNotEqual(sameNode.idempotencyKey, preparation.idempotencyKey)
        let sameNodeObject = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(sameNode.request)) as? [String: Any])
        XCTAssertEqual(Set(sameNodeObject.keys), ["expectedTaskRev", "runId", "epoch", "reason"])

        let otherTarget = try TakeoverPlanner.prepare(
            task: task,
            reason: "move run to N4 for a clean thread",
            confirmed: true,
            targetNodeID: "N6",
            targetNode: TakeoverTargetNode(nodeID: "N6", lastSeen: "2026-12-24T09:00:00Z", online: nil)
        )
        XCTAssertNotEqual(otherTarget.idempotencyKey, preparation.idempotencyKey, "different target must use a different key")
        XCTAssertTrue(otherTarget.idempotencyKey.contains(":N6:"))

        let confirmation = preparation.confirmationText
        XCTAssertTrue(confirmation.hasPrefix("Take over run run-1 (epoch 1) from source node N3 to target node N4 (online, last seen 2026-12-24T09:00:00Z)?"))
        XCTAssertTrue(confirmation.contains("CROSS-NODE takeover (F25 same-subject binding)"))
        XCTAssertTrue(confirmation.contains("source node N3 exports the workspace as a bundle, uploads it to the coordinator relay, and target node N4 imports it before starting a NEW run/thread"))
        XCTAssertTrue(confirmation.contains("bundle relay (not a same-node fork)"))
        XCTAssertTrue(confirmation.contains("goal version stays v1 unchanged"))
        XCTAssertTrue(confirmation.contains("pending approvals are superseded and in-flight controls are expired"))
        XCTAssertTrue(confirmation.contains("only the task creator (same subject) may take over"))
        XCTAssertTrue(confirmation.contains("Bundle bytes and archives are never shown"))
        XCTAssertTrue(confirmation.contains("not complete until target node N4 claims the new START_RUN"))
        XCTAssertTrue(confirmation.contains("EXPORT_PENDING → READY → CLAIMED"))
        XCTAssertTrue(confirmation.contains("BLOCKED fail-closed"))
        XCTAssertTrue(confirmation.contains("Confirm with the checkbox and a reason to queue the cross-node takeover"))
    }

    func testCrossNodeTargetValidationAndSameNodeNormalization() throws {
        let task = takeoverTask(phase: "HOLDING", currentRunNodeID: "N3")

        // Selecting the current node is same-node: no targetNodeId and the
        // same-node key/body remain unchanged.
        let currentAsTarget = try TakeoverPlanner.prepare(
            task: task,
            reason: "same node target",
            confirmed: true,
            targetNodeID: "N3",
            targetNode: TakeoverTargetNode(nodeID: "N3", lastSeen: "2026-12-24T09:00:00Z", online: true, isCurrent: true)
        )
        XCTAssertFalse(currentAsTarget.isCrossNode)
        XCTAssertNil(currentAsTarget.targetNodeID)
        XCTAssertNil(currentAsTarget.request.targetNodeId)
        XCTAssertTrue(currentAsTarget.idempotencyKey.hasPrefix("nodeclient-takeover:task-1:4:run-1:1:16:"))
        XCTAssertTrue(currentAsTarget.confirmationText.contains("Take over run run-1 (epoch 1) on the same node?"))

        // Whitespace target -> same-node.
        let whitespace = try TakeoverPlanner.prepare(task: task, reason: "r", confirmed: true, targetNodeID: "   ")
        XCTAssertFalse(whitespace.isCrossNode)

        // Offline known target is rejected locally.
        XCTAssertThrowsError(
            try TakeoverPlanner.prepare(
                task: task,
                reason: "r",
                confirmed: true,
                targetNodeID: "N5",
                targetNode: TakeoverTargetNode(nodeID: "N5", lastSeen: "2026-12-24T08:00:00Z", online: false)
            )
        ) { error in
            let client = error as? ClientError
            XCTAssertEqual(client?.kind, .invalidRequest)
            XCTAssertTrue(client?.message.contains("Target node N5 is offline") == true, client?.message ?? "")
        }

        // Unknown target (not in directory) is allowed through; the
        // coordinator validates and returns TARGET_NODE_UNAVAILABLE.
        let unknown = try TakeoverPlanner.prepare(task: task, reason: "r", confirmed: true, targetNodeID: "N9")
        XCTAssertTrue(unknown.isCrossNode)
        XCTAssertEqual(unknown.request.targetNodeId, "N9")
        XCTAssertTrue(unknown.confirmationText.contains("not in the loaded project node list; the coordinator will validate availability"))

        // Control characters / oversize target are rejected locally.
        XCTAssertThrowsError(try TakeoverPlanner.prepare(task: task, reason: "r", confirmed: true, targetNodeID: "N\n4")) { error in
            XCTAssertTrue((error as? ClientError)?.message.contains("targetNodeId must not contain control characters") == true)
        }
        XCTAssertThrowsError(try TakeoverPlanner.prepare(task: task, reason: "r", confirmed: true, targetNodeID: String(repeating: "N", count: 129))) { error in
            XCTAssertTrue((error as? ClientError)?.message.contains("targetNodeId must be at most 128") == true)
        }

        // Cross-node in-flight progress blocks new takeover attempts.
        let inProgress = takeoverTask(
            phase: "HOLDING",
            latestTakeover: progress(state: "EXPORT_PENDING")
        )
        XCTAssertThrowsError(try TakeoverPlanner.prepare(task: inProgress, reason: "r", confirmed: true)) { error in
            XCTAssertTrue((error as? ClientError)?.message.contains("cross-node takeover is already in progress") == true)
        }
    }

    // MARK: - Outcome / tracker / progress availability

    func testCrossNodeOutcomeAndTracker() throws {
        let accepted = try JSONDecoder().decode(
            TakeoverAccepted.self,
            from: Data(#"{"taskId":"task-1","fromRunId":"run-1","targetNodeId":"N4","commandId":"cmd-exp-1","phase":"QUEUED","taskRev":"5","goalVersion":"1","reason":"move run to N4","takeoverId":"takeover-1","state":"EXPORT_PENDING"}"#.utf8)
        )
        XCTAssertEqual(accepted.takeoverID, "takeover-1")
        XCTAssertEqual(accepted.state, "EXPORT_PENDING")
        let outcome = TakeoverPlanner.outcome(for: accepted, reason: "move run to N4", sourceNodeID: "N3")
        XCTAssertTrue(outcome.isCrossNode)
        XCTAssertFalse(outcome.isComplete)
        XCTAssertEqual(outcome.tone, .pending)
        XCTAssertEqual(outcome.title, "Takeover queued — awaiting workspace relay and target claim")
        XCTAssertTrue(outcome.message.contains("cross-node EXPORT_PENDING from node N3 to target node N4"))
        XCTAssertTrue(outcome.message.contains("takeover takeover-1, export command cmd-exp-1"))
        XCTAssertTrue(outcome.message.contains("Not complete yet; awaiting workspace export/relay and target node claim"))
        XCTAssertEqual(outcome.exportCommandID, "cmd-exp-1")
        XCTAssertNil(outcome.startCommandID)
        XCTAssertEqual(outcome.takeoverID, "takeover-1")
        XCTAssertEqual(outcome.state, "EXPORT_PENDING")

        let tracker = TakeoverTracker(outcome: outcome, fromEpoch: "1", queuedAt: Date(timeIntervalSince1970: 1_800_000_000))
        XCTAssertTrue(tracker.isCrossNode)
        XCTAssertEqual(tracker.stateLabel, "EXPORT_PENDING")
        XCTAssertEqual(tracker.takeoverID, "takeover-1")
        XCTAssertEqual(tracker.sourceNodeDisplay, "N3")
        XCTAssertEqual(tracker.targetNodeDisplay, "N4")
        XCTAssertTrue(tracker.stateText.contains("cross-node EXPORT_PENDING from source node N3 to target node N4"))
        XCTAssertTrue(tracker.stateText.contains("not complete yet"))
        XCTAssertTrue(tracker.stateText.contains("EXPORT_PENDING → READY → CLAIMED"))
        XCTAssertTrue(tracker.queuedMessage.contains("cross-node EXPORT_PENDING from node N3 to target node N4 (takeover takeover-1, export command cmd-exp-1)"))
        XCTAssertTrue(tracker.queuedMessage.contains("Not complete yet; awaiting workspace export/relay and target node claim"))

        // Queued with a non-matching old latestTakeover stays tracked; matching
        // takeoverId, new run, handoff or BLOCKED satisfy/clear it.
        let queuedOld = takeoverTask(
            phase: "QUEUED",
            runID: nil,
            epoch: nil,
            currentRunNodeID: nil,
            latestTakeover: progress(state: "CLAIMED", takeoverID: "takeover-old", source: "N3", target: "N4", toRunID: "run-old")
        )
        XCTAssertFalse(tracker.isSatisfied(by: queuedOld))
        let queuedMatching = takeoverTask(
            phase: "QUEUED",
            runID: nil,
            epoch: nil,
            currentRunNodeID: nil,
            latestTakeover: progress(state: "EXPORT_PENDING", takeoverID: "takeover-1", source: "N3", target: "N4")
        )
        XCTAssertTrue(tracker.isSatisfied(by: queuedMatching))
        let claimedNewRun = takeoverTask(
            phase: "PREPARING",
            rev: "6",
            runID: "run-2",
            epoch: "2",
            currentRunNodeID: "N4",
            latestTakeover: progress(state: "CLAIMED", takeoverID: "takeover-1", source: "N3", target: "N4", toRunID: "run-2"),
            latestHandoff: handoff()
        )
        XCTAssertTrue(tracker.isSatisfied(by: claimedNewRun))
        let blocked = takeoverTask(
            phase: "BLOCKED",
            runID: nil,
            epoch: nil,
            currentRunNodeID: nil,
            latestTakeover: progress(state: "FAILED", takeoverID: "takeover-1", source: "N3", target: "N4", error: "export failed")
        )
        XCTAssertTrue(tracker.isSatisfied(by: blocked))
        let stillQueued = takeoverTask(phase: "QUEUED", runID: nil, epoch: nil, currentRunNodeID: nil)
        XCTAssertFalse(tracker.isSatisfied(by: stillQueued))
    }

    func testAvailabilityReflectsProgressStatesAndAllowsNewTakeoverAfterClaim() {
        // EXPORT_PENDING / READY on QUEUED: in progress, no new takeover.
        for state in ["EXPORT_PENDING", "READY"] {
            let task = takeoverTask(
                phase: "QUEUED",
                runID: nil,
                epoch: nil,
                currentRunNodeID: nil,
                latestTakeover: progress(state: state)
            )
            let availability = TakeoverPlanner.availability(for: task)
            XCTAssertTrue(availability.hasLatestTakeover, state)
            XCTAssertTrue(availability.isVisible, state)
            XCTAssertTrue(availability.takeoverInProgress, state)
            XCTAssertFalse(availability.canTakeover, state)
            XCTAssertEqual(availability.progressState, state)
            XCTAssertEqual(availability.sourceNodeID, "N3")
            XCTAssertTrue(availability.stateText.contains("Takeover in progress (\(state))"), availability.stateText)
            XCTAssertTrue(availability.stateText.contains("not complete yet"), availability.stateText)
        }

        // CLAIMED before a new run exists is still in progress; after run-2
        // exists it's history and a new takeover is allowed on the new node.
        let claimedNoRun = takeoverTask(
            phase: "QUEUED",
            runID: nil,
            epoch: nil,
            currentRunNodeID: nil,
            latestTakeover: progress(state: "CLAIMED", toRunID: "run-2")
        )
        XCTAssertTrue(TakeoverPlanner.availability(for: claimedNoRun).takeoverInProgress)
        XCTAssertFalse(TakeoverPlanner.availability(for: claimedNoRun).canTakeover)

        let claimedNewRun = takeoverTask(
            phase: "HOLDING",
            rev: "8",
            runID: "run-2",
            epoch: "2",
            currentRunNodeID: "N4",
            latestTakeover: progress(state: "CLAIMED", source: "N3", target: "N4", toRunID: "run-2"),
            latestHandoff: handoff()
        )
        let available = TakeoverPlanner.availability(for: claimedNewRun)
        XCTAssertTrue(available.safePhase)
        XCTAssertTrue(available.canTakeover, "CLAIMED history for an existing new run must not block a new takeover")
        XCTAssertFalse(available.takeoverInProgress)
        XCTAssertTrue(available.hasLatestTakeover)
        XCTAssertEqual(available.sourceNodeID, "N4", "current run node is the new source")
        XCTAssertTrue(available.stateText.contains("Active phase HOLDING — same-node takeover is available"), available.stateText)
        let directory = TakeoverNodeDirectory(
            projectID: "P9",
            sourceNodeID: available.sourceNodeID,
            nodes: [node("N3"), node("N4"), node("N5")]
        )
        XCTAssertEqual(directory.otherNodes.map(\.nodeID), ["N3", "N5"], "previous node N3 is selectable as the new target; N4 is current")

        // CLAIMED on a non-safe phase shows progress, not active-turn guidance.
        let claimedPreparing = takeoverTask(
            phase: "PREPARING",
            rev: "6",
            runID: "run-2",
            epoch: "2",
            currentRunNodeID: "N4",
            latestTakeover: progress(state: "CLAIMED", source: "N3", target: "N4", toRunID: "run-2")
        )
        let claimedAvailability = TakeoverPlanner.availability(for: claimedPreparing)
        XCTAssertTrue(claimedAvailability.isVisible)
        XCTAssertFalse(claimedAvailability.canTakeover)
        XCTAssertTrue(claimedAvailability.stateText.contains("Latest takeover CLAIMED by target node N4 — new run run-2 is PREPARING"))
        XCTAssertTrue(claimedAvailability.stateText.contains("not task completion or approval"))

        // FAILED + BLOCKED is visible, read-only, fail-closed wording.
        let failedBlocked = takeoverTask(
            phase: "BLOCKED",
            runID: nil,
            epoch: nil,
            currentRunNodeID: nil,
            latestTakeover: progress(state: "FAILED", source: "N3", target: "N4", error: "EXPORT_WORKSPACE receipt REJECTED: export failed")
        )
        let failedAvailability = TakeoverPlanner.availability(for: failedBlocked)
        XCTAssertTrue(failedAvailability.isVisible)
        XCTAssertTrue(failedAvailability.hasLatestTakeover)
        XCTAssertFalse(failedAvailability.canTakeover)
        XCTAssertEqual(failedAvailability.stateTone, PresentationTone.error)
        XCTAssertTrue(failedAvailability.stateText.contains("Latest takeover FAILED — task is BLOCKED (BLOCKED, fail-closed)"))
        XCTAssertTrue(failedAvailability.stateText.contains("action is unavailable"))
        XCTAssertFalse(failedAvailability.takeoverInProgress)
        XCTAssertEqual(failedAvailability.progressState, "FAILED")

        // Unknown state: warning, no completion assumed, no active takeover.
        let unknown = takeoverTask(
            phase: "BLOCKED",
            runID: nil,
            epoch: nil,
            currentRunNodeID: nil,
            latestTakeover: progress(state: "SOMETHING_NEW")
        )
        let unknownAvailability = TakeoverPlanner.availability(for: unknown)
        XCTAssertTrue(unknownAvailability.hasLatestTakeover)
        XCTAssertTrue(unknownAvailability.isVisible)
        XCTAssertFalse(unknownAvailability.canTakeover)
        XCTAssertFalse(unknownAvailability.takeoverInProgress)

        // Malformed latestTakeover: warning card visible, no crash/completion.
        let malformed = takeoverTask(
            phase: "QUEUED",
            runID: nil,
            epoch: nil,
            currentRunNodeID: nil,
            latestTakeover: .string("broken")
        )
        let malformedAvailability = TakeoverPlanner.availability(for: malformed)
        XCTAssertTrue(malformedAvailability.isVisible)
        XCTAssertTrue(malformedAvailability.hasLatestTakeover)
        XCTAssertFalse(malformedAvailability.canTakeover)
        XCTAssertTrue(malformedAvailability.stateText.contains("Takeover progress unavailable (malformed latestTakeover data)"))
        XCTAssertTrue(malformedAvailability.stateText.contains("no completion is assumed"))
    }

    // MARK: - API / service cross-node

    func testCrossNodeTakeoverPostsTargetNodeIdAndTargetKey() async throws {
        let transport = MockTransport { request in
            XCTAssertEqual(request.method, "POST")
            XCTAssertEqual(request.path, "/api/v1/tasks/task-9/takeover")
            return jsonResponse(
                status: 202,
                json: #"{"taskId":"task-9","fromRunId":"run-1","targetNodeId":"N4","commandId":"cmd-exp-1","phase":"QUEUED","taskRev":"5","goalVersion":"1","reason":"move run to N4","takeoverId":"takeover-1","state":"EXPORT_PENDING"}"#
            )
        }
        let request = TakeoverRequest(
            expectedTaskRev: "4",
            runId: "run-1",
            epoch: "1",
            reason: "move run to N4",
            targetNodeId: "N4"
        )
        let key = "nodeclient-takeover:task-9:4:run-1:1:N4:15:0123456789abcdef"
        let accepted = try await devAPI(transport).requestTakeover(taskID: "task-9", request: request, idempotencyKey: key)
        XCTAssertEqual(accepted.takeoverID, "takeover-1")
        XCTAssertEqual(accepted.state, "EXPORT_PENDING")
        XCTAssertEqual(accepted.targetNodeId, "N4")
        XCTAssertEqual(accepted.commandId, "cmd-exp-1")

        let recorded = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(recorded.header("idempotency-key"), key)
        XCTAssertEqual(recorded.header("x-actor"), "actor:U7")
        XCTAssertNil(recorded.header("x-node-id"))
        XCTAssertNil(recorded.header("x-node-token"))
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: recorded.body ?? Data()) as? [String: Any])
        XCTAssertEqual(Set(body.keys), ["expectedTaskRev", "runId", "epoch", "reason", "targetNodeId"])
        XCTAssertEqual(body["targetNodeId"] as? String, "N4")
        XCTAssertEqual(body["expectedTaskRev"] as? String, "4")
    }

    func testCrossNodeTrustedModeSendsCookieOnlyAndNoNodeSpoofing() async throws {
        let transport = MockTransport { request in
            XCTAssertEqual(request.path, "/api/v1/tasks/task-9/takeover")
            return jsonResponse(
                status: 202,
                json: #"{"taskId":"task-9","fromRunId":"run-1","targetNodeId":"N4","commandId":"cmd-exp-1","phase":"QUEUED","taskRev":"5","goalVersion":"1","reason":"r","takeoverId":"takeover-1","state":"EXPORT_PENDING"}"#
            )
        }
        _ = try await trustedAPI(transport).requestTakeover(
            taskID: "task-9",
            request: TakeoverRequest(expectedTaskRev: "4", runId: "run-1", epoch: "1", reason: "r", targetNodeId: "N4"),
            idempotencyKey: "k"
        )
        let recorded = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(recorded.header("cookie"), "__Host-sinan_sso=session-cookie-value")
        XCTAssertNil(recorded.header("x-actor"))
        XCTAssertNil(recorded.header("x-node-id"))
        XCTAssertNil(recorded.header("x-node-token"))
        let rawBody = String(data: recorded.body ?? Data(), encoding: .utf8) ?? ""
        XCTAssertTrue(rawBody.contains(#""targetNodeId":"N4""#))
        XCTAssertFalse(rawBody.contains("cookie"))
    }

    func testServiceSendTakeoverCrossNodeReturnsProgressOutcomeAndKey() async throws {
        let transport = MockTransport { request in
            XCTAssertEqual(request.path, "/api/v1/tasks/task-1/takeover")
            return jsonResponse(
                status: 202,
                json: #"{"taskId":"task-1","fromRunId":"run-1","targetNodeId":"N4","commandId":"cmd-exp-1","phase":"QUEUED","taskRev":"5","goalVersion":"1","reason":"move run to N4","takeoverId":"takeover-1","state":"EXPORT_PENDING"}"#
            )
        }
        let service = TaskQueryService(api: devAPI(transport))
        let task = takeoverTask(phase: "HOLDING", rev: "4", currentRunNodeID: "N3")
        let target = TakeoverTargetNode(nodeID: "N4", lastSeen: "2026-12-24T09:00:00Z", online: true)
        let outcome = try await service.sendTakeover(
            task: task,
            reason: "  move run to N4  ",
            confirmed: true,
            targetNodeID: "N4",
            targetNode: target
        )
        XCTAssertTrue(outcome.isCrossNode)
        XCTAssertFalse(outcome.isComplete)
        XCTAssertEqual(outcome.accepted.takeoverID, "takeover-1")
        XCTAssertEqual(outcome.accepted.state, "EXPORT_PENDING")
        XCTAssertEqual(outcome.sourceNodeID, "N3")
        XCTAssertEqual(outcome.targetNodeID, "N4")
        XCTAssertEqual(transport.requests.count, 1)
        let recorded = transport.requests[0]
        XCTAssertEqual(
            recorded.header("idempotency-key"),
            TakeoverPlanner.idempotencyKey(taskID: "task-1", expectedRev: "4", runID: "run-1", epoch: "1", reason: "move run to N4", targetNodeID: "N4")
        )
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: recorded.body ?? Data()) as? [String: Any])
        XCTAssertEqual(body["targetNodeId"] as? String, "N4")
        XCTAssertEqual(body["reason"] as? String, "move run to N4")
    }

    func testTargetNodeUnavailableErrorMapsToRefreshableNotice() async throws {
        let response = jsonResponse(
            status: 409,
            json: #"{"code":"TARGET_NODE_UNAVAILABLE","message":"target node is offline"}"#
        )
        let transport = MockTransport { _ in response }
        do {
            _ = try await devAPI(transport).requestTakeover(
                taskID: "task-9",
                request: TakeoverRequest(expectedTaskRev: "4", runId: "run-1", epoch: "1", reason: "r", targetNodeId: "N4"),
                idempotencyKey: "k"
            )
            XCTFail("expected TARGET_NODE_UNAVAILABLE")
        } catch let error as ClientError {
            XCTAssertEqual(error.code, "TARGET_NODE_UNAVAILABLE")
            let failure = TakeoverPlanner.failure(for: error)
            XCTAssertTrue(failure.shouldRefresh, "TARGET_NODE_UNAVAILABLE must refresh task + nodes")
            XCTAssertTrue(failure.message.contains("Target node unavailable (TARGET_NODE_UNAVAILABLE): target node is offline"))
            XCTAssertTrue(failure.message.contains("Choose an online target node in the same project or same-node takeover"))
            XCTAssertTrue(failure.message.contains("The task and node list have been refreshed"))
            XCTAssertTrue(failure.hint?.contains("Refresh the project nodes") == true)
        } catch {
            XCTFail("unexpected error: \(error)")
        }
    }

    func testSameNodeAndCrossNodeKeysDifferOnlyByTargetSegment() {
        let same = TakeoverPlanner.idempotencyKey(taskID: "task-1", expectedRev: "4", runID: "run-1", epoch: "1", reason: "r", targetNodeID: nil)
        let empty = TakeoverPlanner.idempotencyKey(taskID: "task-1", expectedRev: "4", runID: "run-1", epoch: "1", reason: "r", targetNodeID: "  ")
        let cross = TakeoverPlanner.idempotencyKey(taskID: "task-1", expectedRev: "4", runID: "run-1", epoch: "1", reason: "r", targetNodeID: "N4")
        XCTAssertEqual(same, empty)
        XCTAssertTrue(same.hasPrefix("nodeclient-takeover:task-1:4:run-1:1:1:"))
        XCTAssertFalse(same.contains(":N4:"))
        XCTAssertTrue(cross.hasPrefix("nodeclient-takeover:task-1:4:run-1:1:N4:1:"))
        XCTAssertEqual(same.split(separator: ":").count + 1, cross.split(separator: ":").count)
    }
}

private func fnvForTest(_ text: String) -> UInt64 {
    var hash: UInt64 = 0xcbf29ce484222325
    for byte in text.utf8 {
        hash ^= UInt64(byte)
        hash = hash &* 0x100000001b3
    }
    return hash
}
