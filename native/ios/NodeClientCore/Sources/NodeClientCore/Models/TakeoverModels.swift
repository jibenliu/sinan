import Foundation

/// P6 explicit run takeover request (`POST
/// /api/v1/tasks/{taskId}/takeover`).
///
/// `targetNodeId` is optional: absent/null or equal to the current run's node
/// is same-node takeover (node forks the workspace); a different online node in
/// the same project is cross-node takeover via the coordinator workspace-bundle
/// relay. The native client omits `targetNodeId` for same-node requests and
/// includes it only for cross-node selections.
public struct TakeoverRequest: Codable, Equatable, Sendable {
    public let expectedTaskRev: String
    public let runId: String
    public let epoch: String
    public let reason: String
    public let targetNodeId: String?

    public init(
        expectedTaskRev: String,
        runId: String,
        epoch: String,
        reason: String,
        targetNodeId: String? = nil
    ) {
        self.expectedTaskRev = expectedTaskRev
        self.runId = runId
        self.epoch = epoch
        self.reason = reason
        self.targetNodeId = targetNodeId
    }

    private enum CodingKeys: String, CodingKey {
        case expectedTaskRev, runId, epoch, reason, targetNodeId
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.expectedTaskRev = try FlexibleDecoding.requiredString(from: container, forKey: .expectedTaskRev)
        self.runId = try container.decode(String.self, forKey: .runId)
        self.epoch = try FlexibleDecoding.requiredString(from: container, forKey: .epoch)
        self.reason = try container.decode(String.self, forKey: .reason)
        self.targetNodeId = (try? container.decodeIfPresent(String.self, forKey: .targetNodeId)) ?? nil
    }

    public func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(expectedTaskRev, forKey: .expectedTaskRev)
        try container.encode(runId, forKey: .runId)
        try container.encode(epoch, forKey: .epoch)
        try container.encode(reason, forKey: .reason)
        // Same-node requests stay byte-compatible with the original 4-field
        // body; targetNodeId is present only for cross-node takeover.
        if let targetNodeId, !targetNodeId.isEmpty {
            try container.encode(targetNodeId, forKey: .targetNodeId)
        }
    }
}

/// `202` response from P6 takeover. HTTP 202 only means the takeover was
/// accepted and either a same-node `START_RUN` (same-node) or an
/// `EXPORT_WORKSPACE` command (cross-node) was queued; it is not completion.
///
/// Cross-node responses add `takeoverId` and `state: "EXPORT_PENDING"`; the
/// same-node response keeps `{taskId, fromRunId, targetNodeId, commandId,
/// phase, taskRev, goalVersion, reason}` with no `takeoverId`/`state`.
public struct TakeoverAccepted: Codable, Equatable, Sendable {
    public let taskId: String
    public let fromRunId: String
    public let targetNodeId: String
    public let commandId: String
    public let phase: String
    public let taskRev: String
    public let goalVersion: String
    public let reason: String
    public let takeoverID: String?
    public let state: String?

    public init(
        taskId: String,
        fromRunId: String,
        targetNodeId: String = "",
        commandId: String,
        phase: String,
        taskRev: String,
        goalVersion: String = "",
        reason: String = "",
        takeoverID: String? = nil,
        state: String? = nil
    ) {
        self.taskId = taskId
        self.fromRunId = fromRunId
        self.targetNodeId = targetNodeId
        self.commandId = commandId
        self.phase = phase
        self.taskRev = taskRev
        self.goalVersion = goalVersion
        self.reason = reason
        self.takeoverID = takeoverID
        self.state = state
    }

    private enum CodingKeys: String, CodingKey {
        case taskId, fromRunId, targetNodeId, commandId, phase, taskRev, goalVersion, reason
        case takeoverID = "takeoverId"
        case state
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.taskId = try container.decode(String.self, forKey: .taskId)
        self.fromRunId = try container.decode(String.self, forKey: .fromRunId)
        self.targetNodeId = (try? container.decodeIfPresent(String.self, forKey: .targetNodeId)) ?? ""
        self.commandId = try container.decode(String.self, forKey: .commandId)
        self.phase = try container.decode(String.self, forKey: .phase)
        self.taskRev = try FlexibleDecoding.requiredString(from: container, forKey: .taskRev)
        self.goalVersion = FlexibleDecoding.string(from: container, forKey: .goalVersion) ?? ""
        self.reason = (try? container.decodeIfPresent(String.self, forKey: .reason)) ?? ""
        self.takeoverID = (try? container.decodeIfPresent(String.self, forKey: .takeoverID)) ?? nil
        self.state = (try? container.decodeIfPresent(String.self, forKey: .state)) ?? nil
    }

    public var trimmedTakeoverID: String? {
        guard let takeoverID else { return nil }
        let trimmed = takeoverID.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }

    public var trimmedState: String? {
        guard let state else { return nil }
        let trimmed = state.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }
}

/// Normalized UI outcome for an accepted takeover (`202`). `isComplete` is
/// always false: completion is only shown via refreshed task state/handoff.
public struct TakeoverOutcome: Equatable, Sendable {
    public let tone: PresentationTone
    public let title: String
    public let message: String
    public let accepted: TakeoverAccepted
    public let reason: String
    public let isComplete: Bool
    public let isCrossNode: Bool
    public let sourceNodeID: String
    public let takeoverID: String?
    public let state: String?

    public init(
        tone: PresentationTone,
        title: String,
        message: String,
        accepted: TakeoverAccepted,
        reason: String,
        isComplete: Bool = false,
        isCrossNode: Bool = false,
        sourceNodeID: String = "",
        takeoverID: String? = nil,
        state: String? = nil
    ) {
        self.tone = tone
        self.title = title
        self.message = message
        self.accepted = accepted
        self.reason = reason
        self.isComplete = isComplete
        self.isCrossNode = isCrossNode
        self.sourceNodeID = sourceNodeID
        self.takeoverID = takeoverID
        self.state = state
    }

    public var targetNodeID: String { accepted.targetNodeId }

    /// Same-node: the queued START_RUN command. Cross-node: the queued
    /// EXPORT_WORKSPACE command (the target START_RUN is created after upload).
    public var commandID: String { accepted.commandId }

    public var exportCommandID: String? { isCrossNode ? accepted.commandId : nil }

    public var startCommandID: String? { isCrossNode ? nil : accepted.commandId }
}

/// UI-local tracker for a takeover accepted by the server (202) but not yet
/// reflected as authoritative progress/new-run state in Q1. For cross-node
/// takeovers Q1 `latestTakeover` takes over once it reports the same
/// `takeoverId`; for same-node takeovers the tracker is cleared by a new run,
/// handoff or non-QUEUED phase without a run.
public struct TakeoverTracker: Equatable, Sendable {
    public let taskID: String
    public let fromRunID: String
    public let fromEpoch: String
    public let sourceNodeID: String
    public let targetNodeID: String
    public let commandID: String
    public let takeoverID: String?
    public let state: String?
    public let isCrossNode: Bool
    public let phase: String
    public let taskRev: String
    public let goalVersion: String
    public let reason: String
    public let queuedAt: Date

    public init(outcome: TakeoverOutcome, fromEpoch: String = "", queuedAt: Date = Date()) {
        self.taskID = outcome.accepted.taskId
        self.fromRunID = outcome.accepted.fromRunId
        self.fromEpoch = fromEpoch
        self.sourceNodeID = outcome.sourceNodeID
        self.targetNodeID = outcome.accepted.targetNodeId
        self.commandID = outcome.accepted.commandId
        self.takeoverID = outcome.takeoverID
        self.state = outcome.state
        self.isCrossNode = outcome.isCrossNode
        self.phase = outcome.accepted.phase
        self.taskRev = outcome.accepted.taskRev
        self.goalVersion = outcome.accepted.goalVersion
        self.reason = outcome.reason
        self.queuedAt = queuedAt
    }

    /// True once Q1 shows a different current run, a handoff for the new run,
    /// a non-QUEUED phase with no current run (e.g. FAILED+BLOCKED), or — for
    /// cross-node takeovers — the authoritative `latestTakeover` row with the
    /// same `takeoverId`.
    public func isSatisfied(by task: TaskDetail) -> Bool {
        if task.taskId != taskID { return true }
        if task.latestHandoff != nil { return true }
        if let runId = task.currentRunId?.trimmingCharacters(in: .whitespacesAndNewlines),
           !runId.isEmpty,
           runId != fromRunID {
            return true
        }
        if isCrossNode,
           let takeoverID,
           let raw = task.latestTakeover?.objectValue,
           raw["takeoverId"]?.stringValue == takeoverID {
            return true
        }
        let currentRun = (task.currentRunId ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if task.phase != "QUEUED", currentRun.isEmpty {
            return true
        }
        return false
    }

    public var targetNodeDisplay: String {
        targetNodeID.isEmpty ? "the current node" : targetNodeID
    }

    public var sourceNodeDisplay: String {
        sourceNodeID.isEmpty ? "unknown" : sourceNodeID
    }

    public var stateLabel: String {
        if let state, !state.isEmpty { return state }
        return isCrossNode ? "EXPORT_PENDING" : "QUEUED"
    }

    public var stateText: String {
        if isCrossNode {
            return "Takeover queued — cross-node \(stateLabel) from source node \(sourceNodeDisplay) to target node \(targetNodeDisplay). This is not complete yet; progress updates as Q1 latestTakeover reports EXPORT_PENDING → READY → CLAIMED, and the run handoff card appears after the target node claims the new run."
        }
        return "Takeover queued — awaiting new START_RUN on \(targetNodeDisplay). This is not complete yet; the run handoff card appears after the node claims it."
    }

    public var queuedMessage: String {
        if isCrossNode {
            let takeover = takeoverID ?? "pending"
            return "Takeover queued: task \(phase.isEmpty ? "QUEUED" : phase) rev \(taskRev); cross-node \(stateLabel) from node \(sourceNodeDisplay) to target node \(targetNodeDisplay) (takeover \(takeover), export command \(commandID)). Not complete yet; awaiting workspace export/relay and target node claim."
        }
        return "Takeover queued — task is \(phase.isEmpty ? "QUEUED" : phase) at rev \(taskRev); goal v\(goalVersion.isEmpty ? "?" : goalVersion) unchanged. Awaiting new START_RUN on \(targetNodeDisplay) (new run/thread from \(fromRunID); command \(commandID)). This is not complete; the run handoff card appears after the node claims the new run."
    }

    public var reasonDisplay: String {
        let sanitized = SafeDisplayText.sanitize(reason, maxCharacters: TakeoverPlanner.maxReasonChars, allowNewlines: false, appendEllipsis: true)
        return sanitized.text
    }
}

// MARK: - Q1 latestTakeover progress (cross-node)

/// Normalized, bounded view of Q1 `latestTakeover` (a cross-node
/// `takeover_requests` row projected by the coordinator). Only metadata is
/// rendered — takeoverId/state/run+epoch+goal/node refs/command ids/bundle
/// digest+size/error/reason/timestamps. Archive bytes, bundle content, raw
/// manifests and workspace contents are never present in the summary and are
/// never rendered even if supplied.
public struct LatestTakeoverState: Equatable, Sendable {
    public static let knownStates: Set<String> = ["EXPORT_PENDING", "READY", "CLAIMED", "FAILED"]

    public let takeoverID: String
    public let taskID: String
    public let state: String
    public let stateKnown: Bool
    public let fromRunID: String
    public let fromEpoch: String
    public let fromGoalVersion: String
    public let sourceNodeID: String
    public let targetNodeID: String
    public let exportCommandID: String
    public let startCommandID: String
    public let toRunID: String
    public let bundleDigest: String
    public let bundleSizeBytes: Int?
    public let bundleSizeText: String
    public let errorText: String
    public let reason: String
    public let createdAt: String
    public let updatedAt: String
    public let warnings: [String]
    public let tone: PresentationTone
    public let title: String

    public var stateLabel: String {
        state.isEmpty ? "UNKNOWN" : state
    }

    /// Display string for bundle size; kept as `bundleSize` for CLI/UI
    /// compatibility.
    public var bundleSize: String { bundleSizeText }

    public init(
        takeoverID: String,
        taskID: String,
        state: String,
        stateKnown: Bool,
        fromRunID: String,
        fromEpoch: String,
        fromGoalVersion: String,
        sourceNodeID: String,
        targetNodeID: String,
        exportCommandID: String,
        startCommandID: String,
        toRunID: String,
        bundleDigest: String,
        bundleSizeBytes: Int?,
        bundleSizeText: String,
        errorText: String,
        reason: String,
        createdAt: String,
        updatedAt: String,
        warnings: [String],
        tone: PresentationTone,
        title: String
    ) {
        self.takeoverID = takeoverID
        self.taskID = taskID
        self.state = state
        self.stateKnown = stateKnown
        self.fromRunID = fromRunID
        self.fromEpoch = fromEpoch
        self.fromGoalVersion = fromGoalVersion
        self.sourceNodeID = sourceNodeID
        self.targetNodeID = targetNodeID
        self.exportCommandID = exportCommandID
        self.startCommandID = startCommandID
        self.toRunID = toRunID
        self.bundleDigest = bundleDigest
        self.bundleSizeBytes = bundleSizeBytes
        self.bundleSizeText = bundleSizeText
        self.errorText = errorText
        self.reason = reason
        self.createdAt = createdAt
        self.updatedAt = updatedAt
        self.warnings = warnings
        self.tone = tone
        self.title = title
    }
}

public enum LatestTakeoverStateResult: Equatable, Sendable {
    case missing
    case malformed(reason: String)
    case available(LatestTakeoverState)

    public var isAvailable: Bool {
        if case .available = self { return true }
        return false
    }

    public var state: LatestTakeoverState? {
        if case .available(let state) = self { return state }
        return nil
    }

    public var rawPresent: Bool {
        if case .missing = self { return false }
        return true
    }
}
