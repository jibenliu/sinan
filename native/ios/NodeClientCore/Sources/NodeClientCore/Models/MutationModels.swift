import Foundation

// MARK: - P4 task control kinds

/// User-scoped task controls exposed by P4 (`POST /v1/tasks/{taskId}/commands`).
/// Approval-bound `CANCEL_RUN` / `REQUEST_REPLAN` commands and node commands
/// (`CORRECT`, `RETURN_FOR_REVISION`, ...) also appear in
/// `TaskDetail.latestControlCommand`, so raw strings remain accepted on read.
public enum TaskControlKind: String, CaseIterable, Equatable, Sendable {
    case requestStop = "REQUEST_STOP"
    case cancelRun = "CANCEL_RUN"
    case requestReplan = "REQUEST_REPLAN"
    case steerRun = "STEER_RUN"

    public var label: String {
        switch self {
        case .requestStop: return "Request stop"
        case .cancelRun: return "Cancel run"
        case .requestReplan: return "Replan"
        case .steerRun: return "Steer active turn"
        }
    }

    public var isStopOrCancel: Bool {
        self == .requestStop || self == .cancelRun
    }

    /// Hard controls follow the STOPPING/WAITING_DECISION confirmation path;
    /// STEER_RUN is soft active-turn guidance and never changes phase/rev.
    public var isHardControl: Bool {
        self != .steerRun
    }

    public static let hardKinds: Set<TaskControlKind> = [.requestStop, .cancelRun, .requestReplan]

    public var defaultReason: String {
        switch self {
        case .requestStop: return "native client: request stop"
        case .cancelRun: return "native client: cancel run"
        case .requestReplan: return "native client: replan"
        case .steerRun: return "native client: steer active turn"
        }
    }
}

// MARK: - P4 task control request/response

/// `POST /api/v1/tasks/{taskId}/commands` body. Revisions and epochs are sent
/// as strings, matching the web client; the coordinator parses them as ints.
public struct TaskControlRequest: Codable, Equatable, Sendable {
    public let expectedTaskRev: String
    public let runId: String
    public let epoch: String
    public let kind: String
    public let reason: String
    /// Trimmed steer text for `STEER_RUN` only; omitted for hard controls.
    public let instruction: String?

    public init(
        expectedTaskRev: String,
        runId: String,
        epoch: String,
        kind: String,
        reason: String,
        instruction: String? = nil
    ) {
        self.expectedTaskRev = expectedTaskRev
        self.runId = runId
        self.epoch = epoch
        self.kind = kind
        self.reason = reason
        self.instruction = instruction
    }

    private enum CodingKeys: String, CodingKey {
        case expectedTaskRev, runId, epoch, kind, reason, instruction
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.expectedTaskRev = try FlexibleDecoding.requiredString(from: container, forKey: .expectedTaskRev)
        self.runId = try container.decode(String.self, forKey: .runId)
        self.epoch = try FlexibleDecoding.requiredString(from: container, forKey: .epoch)
        self.kind = try container.decode(String.self, forKey: .kind)
        self.reason = try container.decode(String.self, forKey: .reason)
        self.instruction = FlexibleDecoding.string(from: container, forKey: .instruction)
    }

    public func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(expectedTaskRev, forKey: .expectedTaskRev)
        try container.encode(runId, forKey: .runId)
        try container.encode(epoch, forKey: .epoch)
        try container.encode(kind, forKey: .kind)
        try container.encode(reason, forKey: .reason)
        // Hard controls must not send a non-empty instruction; omit it when
        // nil so the wire shape stays byte-compatible with existing callers.
        try container.encodeIfPresent(instruction, forKey: .instruction)
    }
}

/// `202` response from P4. HTTP 202 only means the control command was queued;
/// it never means the task is cancelled.
public struct TaskCommandAccepted: Codable, Equatable, Sendable {
    public let taskId: String
    public let commandId: String
    public let kind: String
    public let status: String
    public let phase: String
    public let taskRev: String
    public let commandUrl: String?

    public init(
        taskId: String,
        commandId: String,
        kind: String,
        status: String,
        phase: String,
        taskRev: String,
        commandUrl: String? = nil
    ) {
        self.taskId = taskId
        self.commandId = commandId
        self.kind = kind
        self.status = status
        self.phase = phase
        self.taskRev = taskRev
        self.commandUrl = commandUrl
    }

    private enum CodingKeys: String, CodingKey {
        case taskId, commandId, kind, status, phase, taskRev, commandUrl
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.taskId = try container.decode(String.self, forKey: .taskId)
        self.commandId = try container.decode(String.self, forKey: .commandId)
        self.kind = try container.decode(String.self, forKey: .kind)
        self.status = (try? container.decodeIfPresent(String.self, forKey: .status)) ?? "PENDING"
        self.phase = try container.decode(String.self, forKey: .phase)
        self.taskRev = try FlexibleDecoding.requiredString(from: container, forKey: .taskRev)
        self.commandUrl = (try? container.decodeIfPresent(String.self, forKey: .commandUrl)) ?? nil
    }
}

// MARK: - P3 goal revision request/response

/// `POST /api/v1/tasks/{taskId}/goals` body. `expectedTaskRev` and
/// `parentGoalVersion` guard against revising a stale task snapshot.
public struct GoalRevisionRequest: Codable, Equatable, Sendable {
    public let expectedTaskRev: String
    public let parentGoalVersion: String
    public let goal: Goal
    public let reason: String

    public init(
        expectedTaskRev: String,
        parentGoalVersion: String,
        goal: Goal,
        reason: String
    ) {
        self.expectedTaskRev = expectedTaskRev
        self.parentGoalVersion = parentGoalVersion
        self.goal = goal
        self.reason = reason
    }
}

/// `202` response from P3: a new goal version and a queued `START_RUN` command.
/// The task moves to `QUEUED`; the new run/epoch only exist after the node
/// claims the command.
public struct GoalRevisionAccepted: Codable, Equatable, Sendable {
    public let taskId: String
    public let goalVersion: String
    public let previousGoalVersion: String?
    public let phase: String
    public let taskRev: String
    public let commandId: String

    public init(
        taskId: String,
        goalVersion: String,
        previousGoalVersion: String? = nil,
        phase: String,
        taskRev: String,
        commandId: String
    ) {
        self.taskId = taskId
        self.goalVersion = goalVersion
        self.previousGoalVersion = previousGoalVersion
        self.phase = phase
        self.taskRev = taskRev
        self.commandId = commandId
    }

    private enum CodingKeys: String, CodingKey {
        case taskId, goalVersion, previousGoalVersion, phase, taskRev, commandId
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.taskId = try container.decode(String.self, forKey: .taskId)
        self.goalVersion = try FlexibleDecoding.requiredString(from: container, forKey: .goalVersion)
        self.previousGoalVersion = FlexibleDecoding.string(from: container, forKey: .previousGoalVersion)
        self.phase = try container.decode(String.self, forKey: .phase)
        self.taskRev = try FlexibleDecoding.requiredString(from: container, forKey: .taskRev)
        self.commandId = try container.decode(String.self, forKey: .commandId)
    }
}

// MARK: - Q6 context-manifest audit records

public struct ContextManifestRenderer: Codable, Equatable, Sendable {
    public let name: String
    public let version: String

    public init(name: String, version: String) {
        self.name = name
        self.version = version
    }

    private enum CodingKeys: String, CodingKey {
        case name, version
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.name = (try? container.decodeIfPresent(String.self, forKey: .name)) ?? ""
        self.version = (try? container.decodeIfPresent(String.self, forKey: .version)) ?? ""
    }
}

public struct ContextManifestTokenEstimate: Codable, Equatable, Sendable {
    public let method: String
    public let value: Int

    public init(method: String, value: Int) {
        self.method = method
        self.value = value
    }

    private enum CodingKeys: String, CodingKey {
        case method, value
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.method = (try? container.decodeIfPresent(String.self, forKey: .method)) ?? ""
        if let intValue = try? container.decodeIfPresent(Int.self, forKey: .value) {
            self.value = intValue
        } else {
            self.value = Int(FlexibleDecoding.string(from: container, forKey: .value) ?? "") ?? 0
        }
    }
}

/// Stored ContextManifest v1 (see `contracts/context/v1/manifest.schema.json`).
/// The client exposes only summary metadata (goal version, digests, token
/// estimate, renderer, counts) and never dumps raw evidence text; decoding is
/// tolerant so an unexpected audit row cannot break the task detail screen.
public struct ContextManifest: Codable, Equatable, Sendable {
    public let goalVersion: String
    public let planRef: String
    public let p0Digest: String
    public let includedEvidence: [JSONValue]
    public let omittedEntries: [JSONValue]
    public let summarySources: [JSONValue]
    public let renderer: ContextManifestRenderer?
    public let tokenEstimate: ContextManifestTokenEstimate?
    public let createdAt: String?

    public init(
        goalVersion: String,
        planRef: String,
        p0Digest: String,
        includedEvidence: [JSONValue] = [],
        omittedEntries: [JSONValue] = [],
        summarySources: [JSONValue] = [],
        renderer: ContextManifestRenderer? = nil,
        tokenEstimate: ContextManifestTokenEstimate? = nil,
        createdAt: String? = nil
    ) {
        self.goalVersion = goalVersion
        self.planRef = planRef
        self.p0Digest = p0Digest
        self.includedEvidence = includedEvidence
        self.omittedEntries = omittedEntries
        self.summarySources = summarySources
        self.renderer = renderer
        self.tokenEstimate = tokenEstimate
        self.createdAt = createdAt
    }

    private enum CodingKeys: String, CodingKey {
        case goalVersion, planRef, p0Digest, includedEvidence, omittedEntries
        case summarySources, renderer, tokenEstimate, createdAt
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.goalVersion = FlexibleDecoding.string(from: container, forKey: .goalVersion) ?? ""
        self.planRef = FlexibleDecoding.string(from: container, forKey: .planRef) ?? ""
        self.p0Digest = FlexibleDecoding.string(from: container, forKey: .p0Digest) ?? ""
        self.includedEvidence = (try? container.decodeIfPresent([JSONValue].self, forKey: .includedEvidence)) ?? []
        self.omittedEntries = (try? container.decodeIfPresent([JSONValue].self, forKey: .omittedEntries)) ?? []
        self.summarySources = (try? container.decodeIfPresent([JSONValue].self, forKey: .summarySources)) ?? []
        self.renderer = (try? container.decodeIfPresent(ContextManifestRenderer.self, forKey: .renderer)) ?? nil
        self.tokenEstimate = (try? container.decodeIfPresent(ContextManifestTokenEstimate.self, forKey: .tokenEstimate)) ?? nil
        self.createdAt = FlexibleDecoding.string(from: container, forKey: .createdAt)
    }
}

/// A Q6 audit row: coordinator metadata plus the stored manifest.
public struct ContextManifestRecord: Codable, Equatable, Sendable, Identifiable {
    public let manifestId: String
    public let taskId: String
    public let runId: String
    public let commandId: String?
    public let goalVersion: String
    public let p0Digest: String
    public let manifestDigest: String
    public let createdAt: String
    public let manifest: ContextManifest

    public var id: String { manifestId }

    public init(
        manifestId: String,
        taskId: String,
        runId: String,
        commandId: String? = nil,
        goalVersion: String,
        p0Digest: String,
        manifestDigest: String,
        createdAt: String,
        manifest: ContextManifest
    ) {
        self.manifestId = manifestId
        self.taskId = taskId
        self.runId = runId
        self.commandId = commandId
        self.goalVersion = goalVersion
        self.p0Digest = p0Digest
        self.manifestDigest = manifestDigest
        self.createdAt = createdAt
        self.manifest = manifest
    }

    private enum CodingKeys: String, CodingKey {
        case manifestId, taskId, runId, commandId, goalVersion, p0Digest
        case manifestDigest, createdAt, manifest
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.manifestId = try container.decode(String.self, forKey: .manifestId)
        self.taskId = (try? container.decodeIfPresent(String.self, forKey: .taskId)) ?? ""
        self.runId = (try? container.decodeIfPresent(String.self, forKey: .runId)) ?? ""
        self.commandId = FlexibleDecoding.string(from: container, forKey: .commandId)
        let declaredGoal = FlexibleDecoding.string(from: container, forKey: .goalVersion) ?? ""
        let declaredP0 = FlexibleDecoding.string(from: container, forKey: .p0Digest) ?? ""
        self.manifestDigest = FlexibleDecoding.string(from: container, forKey: .manifestDigest) ?? ""
        self.createdAt = FlexibleDecoding.string(from: container, forKey: .createdAt) ?? ""
        let manifest = (try? container.decodeIfPresent(ContextManifest.self, forKey: .manifest)) ?? ContextManifest(goalVersion: declaredGoal, planRef: "", p0Digest: declaredP0)
        self.manifest = manifest
        self.goalVersion = declaredGoal.isEmpty ? manifest.goalVersion : declaredGoal
        self.p0Digest = declaredP0.isEmpty ? manifest.p0Digest : declaredP0
    }
}

public struct ContextManifestPage: Codable, Equatable, Sendable {
    public let items: [ContextManifestRecord]
    public let nextCursor: String
    public let hasMore: Bool

    public init(items: [ContextManifestRecord], nextCursor: String = "", hasMore: Bool = false) {
        self.items = items
        self.nextCursor = nextCursor
        self.hasMore = hasMore
    }

    private enum CodingKeys: String, CodingKey {
        case items, nextCursor, hasMore
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.items = (try? container.decodeIfPresent([ContextManifestRecord].self, forKey: .items)) ?? []
        self.nextCursor = FlexibleDecoding.string(from: container, forKey: .nextCursor) ?? ""
        self.hasMore = (try? container.decodeIfPresent(Bool.self, forKey: .hasMore)) ?? false
    }
}
