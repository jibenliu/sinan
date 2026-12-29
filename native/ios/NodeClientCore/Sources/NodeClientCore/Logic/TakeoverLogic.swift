import Foundation

/// Selectable target node for cross-node takeover, derived from the project
/// node directory (P1 `NodeView`). The current run's node is never offered as
/// a cross-node target.
public struct TakeoverTargetNode: Equatable, Sendable, Identifiable {
    public let nodeID: String
    public let capabilityRef: String
    public let lastSeen: String
    public let online: Bool?
    public let isCurrent: Bool

    public var id: String { nodeID }

    public init(
        nodeID: String,
        capabilityRef: String = "",
        lastSeen: String = "—",
        online: Bool? = nil,
        isCurrent: Bool = false
    ) {
        self.nodeID = nodeID
        self.capabilityRef = capabilityRef
        self.lastSeen = lastSeen
        self.online = online
        self.isCurrent = isCurrent
    }

    public var statusLabel: String {
        if online == true { return "online" }
        if online == false { return "offline" }
        return "online status unknown"
    }

    /// Offline nodes are disabled; unknown status stays selectable and the
    /// coordinator remains authoritative (`TARGET_NODE_UNAVAILABLE`).
    public var isSelectable: Bool {
        !isCurrent && online != false
    }

    public var optionLabel: String {
        "Target node \(nodeID) — workspace bundle transfer · \(statusLabel) · last seen \(lastSeen)"
    }

    public var targetStatusLine: String {
        "\(statusLabel); last seen \(lastSeen)"
    }
}

/// Bounded view of the project node directory for the takeover target picker.
/// Excludes the current node (`currentRunNodeId`, falling back to
/// `latestTakeover.sourceNodeId`) from the cross-node choices.
public struct TakeoverNodeDirectory: Equatable, Sendable {
    public static let maxNodes = 64

    public let projectID: String
    public let sourceNodeID: String
    public let nodes: [TakeoverTargetNode]
    public let otherNodes: [TakeoverTargetNode]
    public let loading: Bool
    public let error: String?
    public let updatedAt: Date?
    public let truncatedCount: Int

    public init(
        projectID: String,
        sourceNodeID: String?,
        nodes: [NodeInfo],
        loading: Bool = false,
        error: String? = nil,
        updatedAt: Date? = nil
    ) {
        self.projectID = projectID
        let source = (sourceNodeID ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        self.sourceNodeID = source
        var seen = Set<String>()
        var normalized: [TakeoverTargetNode] = []
        var truncated = 0
        for raw in nodes {
            let id = SafeDisplayText.sanitize(
                raw.nodeId.trimmingCharacters(in: .whitespacesAndNewlines),
                maxCharacters: 128,
                allowNewlines: false,
                appendEllipsis: true
            ).text
            if id.isEmpty || seen.contains(id) { continue }
            seen.insert(id)
            if normalized.count >= Self.maxNodes {
                truncated += 1
                continue
            }
            let capability = SafeDisplayText.sanitize(
                raw.capabilityRef,
                maxCharacters: 128,
                allowNewlines: false,
                appendEllipsis: true
            ).text
            let lastSeen = SafeDisplayText.sanitize(
                raw.lastSeen.isEmpty ? "—" : raw.lastSeen,
                maxCharacters: 64,
                allowNewlines: false,
                appendEllipsis: true
            ).text
            normalized.append(
                TakeoverTargetNode(
                    nodeID: id,
                    capabilityRef: capability,
                    lastSeen: lastSeen,
                    online: raw.online,
                    isCurrent: !source.isEmpty && id == source
                )
            )
        }
        self.nodes = normalized
        self.otherNodes = normalized.filter { !$0.isCurrent }
        self.loading = loading
        self.error = error?.trimmingCharacters(in: .whitespacesAndNewlines)
        self.updatedAt = updatedAt
        self.truncatedCount = truncated
    }

    public var sourceNodeDisplay: String {
        sourceNodeID.isEmpty ? "unknown" : sourceNodeID
    }

    public func node(for nodeID: String) -> TakeoverTargetNode? {
        nodes.first { $0.nodeID == nodeID }
    }

    /// Normalize a selected target: empty/current/offline/unknown → same-node
    /// (`nil`). Unknown-online nodes stay selectable; the coordinator remains
    /// authoritative.
    public func normalizedSelection(_ selectedTargetID: String?) -> String? {
        let target = (selectedTargetID ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !target.isEmpty, target != sourceNodeID else { return nil }
        guard let node = otherNodes.first(where: { $0.nodeID == target }) else { return nil }
        return node.isSelectable ? node.nodeID : nil
    }

    public func selectionInfo(selectedTargetID: String?) -> String {
        let loadingHint = loading ? " Loading project nodes…" : ""
        if let target = normalizedSelection(selectedTargetID), let node = node(for: target) {
            return "Cross-node takeover selected: source node \(sourceNodeDisplay) exports the workspace as a bundle → coordinator relay → target node \(node.nodeID) imports it before starting the new run/thread. Target status: \(node.statusLabel); last seen \(node.lastSeen).\(loadingHint)"
        }
        var extra = loadingHint
        if !loading {
            if error != nil {
                extra = " Project nodes unavailable; only same-node is offered until Refresh nodes succeeds."
            } else if otherNodes.isEmpty {
                extra = sourceNodeID.isEmpty
                    ? " No project nodes are available for cross-node takeover."
                    : " No other project nodes are available for cross-node takeover (current node: \(sourceNodeID))."
            } else {
                extra = " \(otherNodes.count) other project node(s) available for cross-node takeover."
            }
        }
        return "Same-node takeover selected: node \(sourceNodeDisplay) forks the workspace via handoff (no bundle relay).\(extra)"
    }

    public var nodesErrorText: String? {
        guard let error, !error.isEmpty else { return nil }
        return "Project nodes could not be loaded (\(error)); same-node takeover is still available. Use Refresh nodes to retry."
    }

    public var truncatedNote: String? {
        guard truncatedCount > 0 else { return nil }
        return "Showing the first \(Self.maxNodes) project nodes; \(truncatedCount) more omitted."
    }
}

/// Availability/summary model for the P6 takeover card (same-node and
/// cross-node).
public struct TakeoverAvailability: Equatable, Sendable {
    public let phase: String
    public let safePhase: Bool
    public let activeTurnPhase: Bool
    public let runId: String?
    public let epoch: String?
    public let expectedRev: String
    public let anyBusyControl: ControlCommand?
    public let canTakeover: Bool
    public let stateTone: PresentationTone
    public let stateText: String
    public let hint: String
    public let maxReasonChars: Int
    public let sourceNodeID: String
    public let latestTakeoverResult: LatestTakeoverStateResult
    public let latestTakeover: LatestTakeoverState?
    public let hasLatestTakeover: Bool
    public let takeoverInProgress: Bool
    public let progressState: String

    /// Card is visible in safe phases or whenever Q1 carries takeover
    /// progress/history (including FAILED+BLOCKED). The UI also shows it while
    /// a queued takeover is tracked or an error needs surfacing.
    public var isVisible: Bool { safePhase || hasLatestTakeover }
}

/// Validated takeover attempt ready to send.
public struct TakeoverPreparation: Equatable, Sendable {
    public let taskID: String
    public let request: TakeoverRequest
    public let idempotencyKey: String
    public let runID: String
    public let epoch: String
    public let reason: String
    public let confirmationText: String
    public let sourceNodeID: String
    public let targetNodeID: String?
    public let isCrossNode: Bool
    public let targetNode: TakeoverTargetNode?

    public var targetNodeDisplay: String {
        targetNodeID ?? "the current node"
    }
}

/// P6 explicit run takeover planner (F25): same-node fork or cross-node
/// workspace-bundle relay.
///
/// - Safe phases only (`HOLDING`, `WAITING_DECISION`, `AWAITING_ACCEPTANCE`),
///   known run+epoch, no in-flight control, explicit confirmation + reason.
/// - Same-node requests keep the original 4-field body and key shape.
/// - Cross-node requests include `targetNodeId`; the deterministic idempotency
///   key includes the target so a different target is a different attempt.
/// - `latestTakeover` progress is read-only metadata (archive bytes are never
///   rendered); `EXPORT_PENDING`/`READY` are not complete, `CLAIMED` is target
///   claim (not task completion), `FAILED` blocks the task fail-closed.
public enum TakeoverPlanner {
    public static let kind = "TAKEOVER"
    public static let safePhases: Set<String> = ["HOLDING", "WAITING_DECISION", "AWAITING_ACCEPTANCE"]
    public static let activeTurnPhases: Set<String> = ["PREPARING", "CORRECTING", "RUNNING"]
    public static let takeoverProgressStates: Set<String> = ["EXPORT_PENDING", "READY", "CLAIMED", "FAILED"]
    public static let maxReasonChars = 1000
    public static let maxReasonDisplayChars = 1000
    public static let maxTargetNodeIDChars = 128
    public static let title = "Take over run (new thread)"

    public static let hint =
        "Explicit same-node takeover closes the current run and queues a new run/thread on the same node. The workspace is preserved via the node's fork/handoff, the goal version stays unchanged, pending approvals are superseded and in-flight controls are expired. Only the task creator (same subject) may take over. Takeover is available only in HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE — stop or cancel an active turn first. Cross-node takeover is optional: select another online node in the same project as the target; the source node exports the workspace as a bundle, relays it through the coordinator, and the target node imports it before starting the new run/thread. The task stays QUEUED while progress moves EXPORT_PENDING → READY → CLAIMED, and failures block the task fail-closed; bundle bytes are never shown."

    public static let advisoryNote =
        "Advisory confirmation: takeover closes the current run and queues a new run/thread (same-node fork, or cross-node workspace bundle relay via the coordinator). It is not completion, cancellation or approval; the task becomes QUEUED until the target/node claims the new START_RUN. Same-node preservation is via the node's fork/handoff; cross-node preservation is via the exported workspace bundle relay. The goal version is unchanged; pending approvals are superseded and in-flight controls are expired. Only the task creator may take over; bundle bytes/archives and workspace contents are never shown."

    // MARK: - Source node / target directory helpers

    /// Current run's node (`currentRunNodeId`), falling back to
    /// `latestTakeover.sourceNodeId` when the current run node is not known
    /// (for example right after a cross-node takeover).
    public static func sourceNodeID(for task: TaskDetail) -> String {
        if let current = trimmed(task.currentRunNodeId ?? "").nilIfEmpty {
            return current
        }
        if let raw = task.latestTakeover?.objectValue,
           let source = raw["sourceNodeId"]?.stringValue,
           let value = trimmed(source).nilIfEmpty {
            return value
        }
        return ""
    }

    // MARK: - Availability

    public static func availability(for task: TaskDetail) -> TakeoverAvailability {
        let phase = task.phase
        let safePhase = safePhases.contains(phase)
        let activeTurnPhase = activeTurnPhases.contains(phase)
        let runId = trimmed(task.currentRunId ?? "").nilIfEmpty
        let epoch = TaskControlPlanner.runEpoch(for: task)
        let busy = SteerPlanner.busy(task.latestControlCommand)
        let expectedRev = trimmed(task.rev)
        let sourceNodeID = sourceNodeID(for: task)
        let latestResult = latestState(for: task)
        let latest = latestResult.state
        let hasLatestRaw: Bool = {
            guard let raw = task.latestTakeover else { return false }
            if case .null = raw { return false }
            return true
        }()
        let progressState: String = {
            if let latest { return latest.stateLabel }
            if case .malformed = latestResult { return "MALFORMED" }
            return ""
        }()
        let takeoverInProgress: Bool = {
            guard let latest else { return false }
            let state = latest.stateLabel.uppercased()
            if state == "EXPORT_PENDING" || state == "READY" { return true }
            if state == "CLAIMED", (task.currentRunId ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                return true
            }
            return false
        }()
        let canTakeover = safePhase
            && runId != nil
            && epoch != nil
            && busy == nil
            && !takeoverInProgress

        let state: (tone: PresentationTone, text: String) = availabilityState(
            task: task,
            safePhase: safePhase,
            activeTurnPhase: activeTurnPhase,
            runId: runId,
            epoch: epoch,
            busy: busy,
            canTakeover: canTakeover,
            latest: latest,
            latestResult: latestResult
        )

        return TakeoverAvailability(
            phase: phase,
            safePhase: safePhase,
            activeTurnPhase: activeTurnPhase,
            runId: runId,
            epoch: epoch,
            expectedRev: expectedRev,
            anyBusyControl: busy,
            canTakeover: canTakeover,
            stateTone: state.tone,
            stateText: state.text,
            hint: hint,
            maxReasonChars: maxReasonChars,
            sourceNodeID: sourceNodeID,
            latestTakeoverResult: latestResult,
            latestTakeover: latest,
            hasLatestTakeover: hasLatestRaw || latestResult.rawPresent,
            takeoverInProgress: takeoverInProgress,
            progressState: progressState
        )
    }

    private static func availabilityState(
        task: TaskDetail,
        safePhase: Bool,
        activeTurnPhase: Bool,
        runId: String?,
        epoch: String?,
        busy: ControlCommand?,
        canTakeover: Bool,
        latest: LatestTakeoverState?,
        latestResult: LatestTakeoverStateResult
    ) -> (tone: PresentationTone, text: String) {
        let phase = task.phase
        let goal = task.goalVersion.isEmpty ? "?" : task.goalVersion
        let inProgressPhase = phase == "QUEUED" || !safePhase
        if let latest, latest.stateKnown {
            switch latest.stateLabel.uppercased() {
            case "EXPORT_PENDING" where inProgressPhase:
                return (
                    .pending,
                    "Takeover in progress (EXPORT_PENDING) — exporting workspace from node \(latest.sourceNodeID) to node \(latest.targetNodeID); task is \(phase). This is not complete yet; the run handoff card appears after the target node claims the new run."
                )
            case "READY" where inProgressPhase:
                return (
                    .pending,
                    "Takeover in progress (READY) — workspace bundle ready and awaiting target node \(latest.targetNodeID) to claim the new START_RUN. Task is \(phase); this is not complete yet; the run handoff card appears after the new run starts."
                )
            case "CLAIMED" where !(safePhase && canTakeover):
                return (
                    .pending,
                    "Latest takeover CLAIMED by target node \(latest.targetNodeID) — new run \(latest.toRunID) is \(phase). This is takeover progress, not task completion or approval; see the handoff card."
                )
            case "FAILED" where !(safePhase && canTakeover):
                let blocked = phase == "BLOCKED" ? " (BLOCKED, fail-closed)" : ""
                return (
                    .error,
                    "Latest takeover FAILED — task is \(phase)\(blocked); action is unavailable. See failure details below."
                )
            default:
                break
            }
        }
        if !safePhase {
            if case .malformed = latestResult {
                return (
                    .warning,
                    "Takeover progress unavailable (malformed latestTakeover data); task is \(phase); no completion is assumed."
                )
            }
            if activeTurnPhase {
                return (
                    .warning,
                    "Takeover is only available in HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE; stop or cancel the active turn first (current phase \(phase))."
                )
            }
            return (
                .warning,
                "Takeover is only available in HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE (current phase \(phase))."
            )
        }
        if runId == nil || epoch == nil {
            return (
                .warning,
                "Takeover unavailable: current run or epoch is not known yet; auto-refresh will enable it when known."
            )
        }
        if let busy {
            return (
                .pending,
                "Takeover is disabled while \(TaskPresentation.controlKindLabel(busy.kind)) command \(busy.commandId) (\(busy.status)) is in flight; stop/cancel/P3/P4 remain usable."
            )
        }
        return (
            .neutral,
            "Active phase \(phase) — same-node takeover is available. It queues a new run/thread on the current node; goal v\(goal) stays unchanged; pending approvals will be superseded. Choose an online target node for cross-node bundle relay, or keep the same-node fork."
        )
    }

    // MARK: - Reason validation / confirmation

    /// Trim/validate the takeover reason: 1..1000 Unicode code points, no NUL.
    /// Mirrors coordinator `_normalize_takeover_reason`.
    public static func validateReason(_ raw: String) -> (trimmed: String, error: String?) {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if raw.unicodeScalars.contains(where: { $0.value == 0 }) || trimmed.unicodeScalars.contains(where: { $0.value == 0 }) {
            return (trimmed, "Takeover reason must not contain NUL characters.")
        }
        if trimmed.isEmpty {
            return (trimmed, "Enter a non-empty takeover reason; whitespace-only reasons are not sent.")
        }
        let length = trimmed.unicodeScalars.count
        if length > maxReasonChars {
            return (trimmed, "Takeover reason is too long: \(length) characters after trimming (max \(maxReasonChars)).")
        }
        return (trimmed, nil)
    }

    public static func boundedReasonDisplay(_ raw: String?) -> String? {
        guard let raw else { return nil }
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        return SafeDisplayText.sanitize(
            trimmed,
            maxCharacters: maxReasonDisplayChars,
            allowNewlines: false,
            appendEllipsis: true
        ).text
    }

    /// Adaptive confirmation text. Same-node keeps the fork wording; cross-node
    /// explains the source export → coordinator relay → target import bundle
    /// flow, progress states and fail-closed BLOCKED behavior.
    public static func confirmationText(
        task: TaskDetail,
        runID: String,
        epoch: String,
        sourceNodeID: String = "",
        targetNodeID: String? = nil,
        targetNode: TakeoverTargetNode? = nil
    ) -> String {
        let goal = task.goalVersion.isEmpty ? "?" : task.goalVersion
        let rawTarget = trimmed(targetNodeID ?? "")
        let source = trimmed(sourceNodeID)
        let effectiveTarget: String? = {
            guard !rawTarget.isEmpty, rawTarget != source else { return nil }
            return rawTarget
        }()
        guard let target = effectiveTarget else {
            return "Take over run \(runID) (epoch \(epoch)) on the same node?\n\n"
                + "This closes the current run and queues a NEW run/thread on the same node as a fork of the current workspace (no workspace bundle export; the default same-node path needs no target-node picker). The workspace is preserved via the node's fork/handoff; the goal version stays v\(goal) unchanged; pending approvals are superseded and in-flight controls are expired. Only the task creator (same subject) may take over (F25); cross-node takeover is available by selecting another online target node above. Takeover is not complete until the node claims the new START_RUN — the task becomes QUEUED, not done, cancelled or approved.\n\n"
                + "Confirm with the checkbox and a reason to queue the takeover."
        }
        let sourceDisplay = source.isEmpty ? "the current node" : source
        let targetNote: String = {
            if let node = targetNode, node.nodeID == target {
                return " (\(node.statusLabel), last seen \(node.lastSeen))"
            }
            return " (not in the loaded project node list; the coordinator will validate availability)"
        }()
        return "Take over run \(runID) (epoch \(epoch)) from source node \(sourceDisplay) to target node \(target)\(targetNote)?\n\n"
            + "This closes the current run and queues a CROSS-NODE takeover (F25 same-subject binding): source node \(sourceDisplay) exports the workspace as a bundle, uploads it to the coordinator relay, and target node \(target) imports it before starting a NEW run/thread. The workspace is preserved via this bundle relay (not a same-node fork). The goal version stays v\(goal) unchanged; pending approvals are superseded and in-flight controls are expired; only the task creator (same subject) may take over. Bundle bytes and archives are never shown in this client.\n\n"
            + "Takeover is not complete until target node \(target) claims the new START_RUN — the task becomes QUEUED and progress is reported as EXPORT_PENDING → READY → CLAIMED; if export, upload/import or claim fails the task becomes BLOCKED fail-closed. This is not done, cancelled or approved.\n\n"
            + "Confirm with the checkbox and a reason to queue the cross-node takeover."
    }

    // MARK: - Preparation

    /// Validate and build a takeover request + deterministic idempotency key.
    ///
    /// Key shape:
    /// `nodeclient-takeover:<taskId>:<expectedRev>:<runId>:<epoch>[:<targetNodeId>]:<reasonLength>:<hash>`
    /// where `hash` is FNV-1a 64 over the trimmed reason and the optional
    /// target segment is present only for cross-node attempts. Same-node keys
    /// are byte-identical to the previous same-node-only client; a different
    /// target yields a different key (and the coordinator digest includes it).
    public static func prepare(
        task: TaskDetail,
        reason: String,
        confirmed: Bool,
        targetNodeID: String? = nil,
        targetNode: TakeoverTargetNode? = nil
    ) throws -> TakeoverPreparation {
        guard confirmed else {
            throw ClientError(
                kind: .invalidRequest,
                message: "Confirm the takeover checkbox before sending; no takeover was queued."
            )
        }
        let validation = validateReason(reason)
        if let error = validation.error {
            throw ClientError(kind: .invalidRequest, message: error)
        }
        let trimmedReason = validation.trimmed
        let availability = availability(for: task)
        if !availability.safePhase {
            if availability.activeTurnPhase {
                throw ClientError(
                    kind: .invalidRequest,
                    message: "Cannot take over an active turn (phase \(task.phase)): cancel/stop before takeover. Refresh the task and retry."
                )
            }
            throw ClientError(
                kind: .invalidRequest,
                message: "Cannot take over: takeover requires HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE (current phase \(task.phase)). Refresh the task and retry."
            )
        }
        if availability.takeoverInProgress {
            throw ClientError(
                kind: .invalidRequest,
                message: "Cannot take over: a cross-node takeover is already in progress (\(availability.progressState)); wait for it to reach CLAIMED or FAILED."
            )
        }
        let expectedRev = trimmed(task.rev)
        guard MutationSupport.isNonNegativeInteger(expectedRev) else {
            throw ClientError(kind: .invalidRequest, message: "The loaded task revision is not a non-negative integer; refresh the task.")
        }
        guard let runId = availability.runId, let epoch = availability.epoch else {
            throw ClientError(kind: .invalidRequest, message: "Cannot take over: the current run or epoch is not known yet. Refresh the task and retry.")
        }
        if let busy = availability.anyBusyControl {
            throw ClientError(
                kind: .invalidRequest,
                message: "Cannot take over: \(TaskPresentation.controlKindLabel(busy.kind)) command \(busy.commandId) is \(busy.status); wait for its terminal receipt."
            )
        }
        let source = sourceNodeID(for: task)
        let rawTarget = trimmed(targetNodeID ?? "")
        var resolvedTarget: String?
        if rawTarget.isEmpty {
            resolvedTarget = nil
        } else if rawTarget == source {
            // Selecting the current node is same-node; omit targetNodeId so the
            // request/response/key stay identical to the same-node path.
            resolvedTarget = nil
        } else {
            if MutationSupport.containsControlCharacters(rawTarget) {
                throw ClientError(kind: .invalidRequest, message: "targetNodeId must not contain control characters.")
            }
            if rawTarget.unicodeScalars.count > maxTargetNodeIDChars {
                throw ClientError(kind: .invalidRequest, message: "targetNodeId must be at most \(maxTargetNodeIDChars) characters.")
            }
            if let targetNode, targetNode.nodeID == rawTarget, targetNode.online == false {
                throw ClientError(
                    kind: .invalidRequest,
                    message: "Target node \(rawTarget) is offline; choose an online target node or same-node takeover."
                )
            }
            resolvedTarget = rawTarget
        }
        let matchingTargetNode: TakeoverTargetNode? = {
            guard let resolvedTarget, let targetNode, targetNode.nodeID == resolvedTarget else { return nil }
            return targetNode
        }()
        let request = TakeoverRequest(
            expectedTaskRev: expectedRev,
            runId: runId,
            epoch: epoch,
            reason: trimmedReason,
            targetNodeId: resolvedTarget
        )
        let key = idempotencyKey(
            taskID: task.taskId,
            expectedRev: expectedRev,
            runID: runId,
            epoch: epoch,
            reason: trimmedReason,
            targetNodeID: resolvedTarget
        )
        return TakeoverPreparation(
            taskID: task.taskId,
            request: request,
            idempotencyKey: key,
            runID: runId,
            epoch: epoch,
            reason: trimmedReason,
            confirmationText: confirmationText(
                task: task,
                runID: runId,
                epoch: epoch,
                sourceNodeID: source,
                targetNodeID: resolvedTarget,
                targetNode: matchingTargetNode
            ),
            sourceNodeID: source,
            targetNodeID: resolvedTarget,
            isCrossNode: resolvedTarget != nil,
            targetNode: matchingTargetNode
        )
    }

    public static func idempotencyKey(
        taskID: String,
        expectedRev: String,
        runID: String,
        epoch: String,
        reason: String,
        targetNodeID: String? = nil
    ) -> String {
        let hash = MutationSupport.fnv1a64Hex(reason)
        let target = trimmed(targetNodeID ?? "")
        let targetSegment = target.isEmpty ? "" : ":\(target)"
        return "nodeclient-takeover:\(taskID):\(expectedRev):\(runID):\(epoch)\(targetSegment):\(SafeDisplayText.scalarCount(reason)):\(hash)"
    }

    // MARK: - Outcome (202)

    /// Interpret the 202 response. A queued 202 is never completion:
    /// - same-node: a new START_RUN is queued for the same node; the task is
    ///   QUEUED until the node claims it and the handoff appears.
    /// - cross-node: an EXPORT_WORKSPACE command is queued; the task is QUEUED
    ///   (EXPORT_PENDING → READY → CLAIMED) until the target claims the new
    ///   START_RUN, and failures block fail-closed.
    public static func outcome(
        for accepted: TakeoverAccepted,
        reason: String,
        sourceNodeID: String = ""
    ) -> TakeoverOutcome {
        let goal = accepted.goalVersion.isEmpty ? "?" : accepted.goalVersion
        let phase = accepted.phase.isEmpty ? "QUEUED" : accepted.phase
        let source = trimmed(sourceNodeID)
        let target = trimmed(accepted.targetNodeId)
        let takeoverID = accepted.trimmedTakeoverID
        let normalizedState = accepted.trimmedState?.uppercased()
        let isCross = takeoverID != nil
            || normalizedState == "EXPORT_PENDING"
            || (!source.isEmpty && !target.isEmpty && target != source)
        let stateLabel = normalizedState ?? (isCross ? "EXPORT_PENDING" : nil)
        if isCross {
            let sourceDisplay = source.isEmpty ? "unknown" : source
            let targetDisplay = target.isEmpty ? "unknown" : target
            let takeoverDisplay = takeoverID ?? "pending"
            let message =
                "Takeover queued: task \(phase) rev \(accepted.taskRev); cross-node \(stateLabel ?? "EXPORT_PENDING") from node \(sourceDisplay) to target node \(targetDisplay) (takeover \(takeoverDisplay), export command \(accepted.commandId)). Not complete yet; awaiting workspace export/relay and target node claim."
            return TakeoverOutcome(
                tone: .pending,
                title: "Takeover queued — awaiting workspace relay and target claim",
                message: message,
                accepted: accepted,
                reason: boundedReasonDisplay(reason) ?? "",
                isComplete: false,
                isCrossNode: true,
                sourceNodeID: source,
                takeoverID: takeoverID,
                state: stateLabel
            )
        }
        let node = target.isEmpty ? "the current node" : target
        let message =
            "Takeover queued: task \(phase) rev \(accepted.taskRev); goal v\(goal) unchanged; awaiting new START_RUN on \(node) (new run/thread from \(accepted.fromRunId); command \(accepted.commandId)). This is not complete yet: the handoff card appears after the node claims the new run."
        return TakeoverOutcome(
            tone: .pending,
            title: "Takeover queued — awaiting new run",
            message: message,
            accepted: accepted,
            reason: boundedReasonDisplay(reason) ?? "",
            isComplete: false,
            isCrossNode: false,
            sourceNodeID: source,
            takeoverID: nil,
            state: nil
        )
    }

    // MARK: - Failure mapping

    /// Map P6/server errors to explicit notices. Refresh-worthy codes mirror
    /// the web client: `REV_CONFLICT`, `RUN_CONFLICT`, `EPOCH_STALE`,
    /// `INVALID_TASK_STATE`, `TARGET_NODE_UNAVAILABLE`, `KEY_REUSED`,
    /// `NO_ACTIVE_RUN`, `NO_NODE_TARGET`.
    public static func failure(for error: ClientError) -> MutationFailure {
        let code = error.code ?? ""
        let title = "Takeover not queued"
        switch code {
        case "REV_CONFLICT":
            return MutationFailure(
                title: title,
                message: "Conflict (REV_CONFLICT): the task revision changed. The task has been refreshed; reopen takeover and retry.",
                code: code,
                shouldRefresh: true
            )
        case "RUN_CONFLICT":
            return MutationFailure(
                title: title,
                message: "Takeover failed: runId does not match the current run (RUN_CONFLICT). The task has been refreshed; retry.",
                code: code,
                shouldRefresh: true
            )
        case "EPOCH_STALE":
            return MutationFailure(
                title: title,
                message: "Takeover failed: the run epoch is stale (EPOCH_STALE). The task has been refreshed; retry.",
                code: code,
                shouldRefresh: true
            )
        case "INVALID_TASK_STATE":
            let message: String
            if error.message.lowercased().contains("cancel/stop before takeover") {
                message = "Takeover is not allowed in the current task state (INVALID_TASK_STATE): cancel/stop before takeover. Takeover requires HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE; the task has been refreshed."
            } else {
                message = "Takeover is not allowed in the current task state (INVALID_TASK_STATE). Takeover requires HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE; stop/cancel an active turn before takeover. The task has been refreshed."
            }
            return MutationFailure(title: title, message: message, code: code, shouldRefresh: true)
        case "TARGET_NODE_UNAVAILABLE":
            return MutationFailure(
                title: title,
                message: "Target node unavailable (TARGET_NODE_UNAVAILABLE): \(error.message). Choose an online target node in the same project or same-node takeover. The task and node list have been refreshed; reopen takeover and retry.",
                hint: "Refresh the project nodes and pick an online target, or keep the same-node fork.",
                code: code,
                shouldRefresh: true
            )
        case "FORBIDDEN":
            return MutationFailure(
                title: title,
                message: "Not authorized for run takeover (FORBIDDEN): \(error.message). Only the task creator (same subject) may take over; target-node selection does not change authorization.",
                hint: error.recoverySuggestion,
                code: code,
                shouldRefresh: false
            )
        case "UNAUTHENTICATED":
            return MutationFailure(
                title: title,
                message: "Not authenticated for run takeover (UNAUTHENTICATED): \(error.message)",
                hint: error.recoverySuggestion,
                code: code,
                shouldRefresh: false
            )
        case "NODE_FORBIDDEN":
            return MutationFailure(
                title: title,
                message: "Run takeover rejects node credentials (NODE_FORBIDDEN): \(error.message)",
                hint: "Takeover is a user-only endpoint; this client never sends node tokens or X-Node-Id headers.",
                code: code,
                shouldRefresh: false
            )
        case "KEY_REUSED":
            return MutationFailure(
                title: title,
                message: "Conflict (KEY_REUSED): the takeover idempotency key was reused with a different payload. The task has been refreshed; reopen takeover and retry.",
                code: code,
                shouldRefresh: true
            )
        case "NO_ACTIVE_RUN":
            return MutationFailure(
                title: title,
                message: "Takeover failed: the task has no active run (NO_ACTIVE_RUN). The task has been refreshed.",
                code: code,
                shouldRefresh: true
            )
        case "NO_NODE_TARGET":
            return MutationFailure(
                title: title,
                message: "Takeover failed: the current run has no target node (NO_NODE_TARGET). The task has been refreshed.",
                code: code,
                shouldRefresh: true
            )
        default:
            return MutationFailure(
                title: title,
                message: error.userFacingMessage,
                hint: error.recoverySuggestion,
                code: error.code,
                shouldRefresh: error.isStaleConflict
            )
        }
    }

    // MARK: - latestTakeover progress parser

    public static func latestState(for task: TaskDetail) -> LatestTakeoverStateResult {
        latestState(for: task.latestTakeover)
    }

    /// Normalize Q1 `latestTakeover` (cross-node progress) with web-parity
    /// bounds and notices. Raw archive/bundle/manifest fields are ignored even
    /// when present.
    public static func latestState(for raw: JSONValue?) -> LatestTakeoverStateResult {
        guard let raw else { return .missing }
        if case .null = raw { return .missing }
        guard case .object(let object) = raw else {
            return .malformed(reason: "takeover progress is not an object")
        }
        var warnings: [String] = []
        var cut = false
        var missing = 0

        func text(_ key: String, max: Int = 512, required: Bool = false) -> String {
            guard let value = object[key], !(value == .null) else {
                if required { missing += 1 }
                return "—"
            }
            let string: String
            switch value {
            case .string(let s):
                string = s
            case .number(let n) where n.isFinite && n >= 0 && n.rounded() == n && n <= Double(Int.max):
                string = String(Int(n))
            case .bool(let b):
                string = b ? "true" : "false"
            default:
                missing += 1
                return "—"
            }
            if string.isEmpty {
                if required { missing += 1 }
                return "—"
            }
            let safe = SafeDisplayText.sanitize(string, maxCharacters: max, allowNewlines: false, appendEllipsis: true)
            if safe.truncated { cut = true }
            return safe.text
        }

        let stateRaw: String = {
            guard let value = object["state"], !(value == .null) else {
                missing += 1
                return ""
            }
            guard case .string(let raw) = value else {
                missing += 1
                return ""
            }
            let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed.isEmpty { missing += 1 }
            return SafeDisplayText.sanitize(trimmed, maxCharacters: 64, allowNewlines: false, appendEllipsis: true).text
        }()
        let state = stateRaw
        let stateKnown = takeoverProgressStates.contains(state)
        if !stateRaw.isEmpty, !stateKnown {
            warnings.append("Unknown takeover state \"\(state)\"; showing progress best-effort without assuming completion.")
        }

        let takeoverID = text("takeoverId", max: 128, required: true)
        let taskID = text("taskId", max: 128)
        let fromRunID = text("fromRunId", max: 128)
        let fromEpoch = text("fromEpoch", max: 32)
        let fromGoalVersion = text("fromGoalVersion", max: 32)
        let sourceNodeID = text("sourceNodeId", max: 128, required: true)
        let targetNodeID = text("targetNodeId", max: 128, required: true)
        let exportCommandID = text("exportCommandId", max: 128)
        let startCommandID = text("startCommandId", max: 128)
        let toRunID = text("toRunId", max: 128)
        let bundleDigest = text("bundleDigest", max: 128)
        let errorText = text("error", max: 512)
        let reason = text("reason", max: 512)
        let createdAt = text("createdAt", max: 64, required: true)
        let updatedAt = text("updatedAt", max: 64)

        var bundleSizeBytes: Int?
        if let value = object["bundleSize"], !(value == .null) {
            if case .number(let n) = value, n.isFinite, n >= 0, n.rounded() == n, n <= Double(Int.max) {
                bundleSizeBytes = Int(n)
            } else {
                warnings.append("bundleSize was not a non-negative number and was omitted.")
            }
        }
        let bundleSizeText = bundleSizeBytes.map { "\($0) bytes" } ?? "—"
        if cut {
            warnings.append("Long takeover text fields were truncated for display.")
        }
        if missing > 0 {
            warnings.append("\(missing) takeover field(s) were missing or malformed and displayed as —.")
        }
        if warnings.count > 20 { warnings = Array(warnings.prefix(20)) }

        let tone: PresentationTone
        let title: String
        switch state.uppercased() {
        case "EXPORT_PENDING":
            tone = .pending
            title = "Takeover export pending"
        case "READY":
            tone = .pending
            title = "Takeover bundle ready"
        case "CLAIMED":
            tone = .pending
            title = "Takeover claimed"
        case "FAILED":
            tone = .error
            title = "Takeover failed"
        case "":
            tone = .warning
            title = "Takeover state unknown"
        default:
            tone = .warning
            title = "Takeover state \(state)"
        }
        return .available(
            LatestTakeoverState(
                takeoverID: takeoverID,
                taskID: taskID,
                state: state,
                stateKnown: stateKnown,
                fromRunID: fromRunID,
                fromEpoch: fromEpoch,
                fromGoalVersion: fromGoalVersion,
                sourceNodeID: sourceNodeID,
                targetNodeID: targetNodeID,
                exportCommandID: exportCommandID,
                startCommandID: startCommandID,
                toRunID: toRunID,
                bundleDigest: bundleDigest,
                bundleSizeBytes: bundleSizeBytes,
                bundleSizeText: bundleSizeText,
                errorText: errorText,
                reason: reason,
                createdAt: createdAt,
                updatedAt: updatedAt,
                warnings: warnings,
                tone: tone,
                title: title
            )
        )
    }

    // MARK: - Progress text / warnings (read-only)

    public static func progressText(for state: LatestTakeoverState, taskPhase: String) -> String {
        let phase = taskPhase.isEmpty ? "UNKNOWN" : taskPhase
        let id = state.takeoverID
        let source = state.sourceNodeID
        let target = state.targetNodeID
        let exportID = state.exportCommandID
        let startID = state.startCommandID
        let toRun = state.toRunID
        switch state.stateLabel.uppercased() {
        case "EXPORT_PENDING":
            let exportNote = exportID != "—" ? " (export command \(exportID))" : ""
            return "Takeover \(id): EXPORT_PENDING — exporting workspace from source node \(source) to target node \(target)\(exportNote). Task is \(phase); this is not complete yet. Awaiting workspace export/relay and the target node's new START_RUN."
        case "READY":
            return "Takeover \(id): READY — workspace bundle is ready (digest \(state.bundleDigest), size \(state.bundleSizeText)) and awaiting target node \(target) to claim new START_RUN \(startID). Task is \(phase); this is not complete yet."
        case "CLAIMED":
            let startNote = startID != "—" ? " (start command \(startID))" : ""
            return "Takeover \(id): CLAIMED — target node \(target) claimed new run \(toRun) from source node \(source)\(startNote). Task is \(phase); see the run handoff card for prior-run context. Target claim is not task completion or approval."
        case "FAILED":
            let error = state.errorText != "—" && !state.errorText.isEmpty ? state.errorText : "error detail was not provided"
            let blocked = phase == "BLOCKED" ? " (BLOCKED, fail-closed)" : ""
            return "Takeover \(id): FAILED — \(error). Task is \(phase)\(blocked); no new run was started and the workspace bundle relay did not complete."
        default:
            return "Takeover \(id): state \(state.stateLabel) — progress is not recognized; task is \(phase); no completion is assumed."
        }
    }

    public static func progressWarnings(for state: LatestTakeoverState, taskID: String) -> [String] {
        var warnings = state.warnings
        if state.taskID != "—", !state.taskID.isEmpty, !taskID.isEmpty, state.taskID != taskID {
            warnings.append("Takeover taskId \(state.taskID) differs from current task \(taskID); shown as advisory takeover progress only.")
        }
        return warnings
    }

    /// Whether `latestTakeover` represents an in-flight cross-node takeover
    /// (EXPORT_PENDING/READY, or CLAIMED before a new run exists).
    public static func progressIsInFlight(_ state: LatestTakeoverState, currentRunID: String?) -> Bool {
        let normalized = state.stateLabel.uppercased()
        if normalized == "EXPORT_PENDING" || normalized == "READY" { return true }
        if normalized == "CLAIMED" {
            return (currentRunID ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        }
        return false
    }
}

private func trimmed(_ value: String) -> String {
    MutationSupport.trimmed(value)
}

private extension String {
    var nilIfEmpty: String? {
        trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? nil : self
    }
}
