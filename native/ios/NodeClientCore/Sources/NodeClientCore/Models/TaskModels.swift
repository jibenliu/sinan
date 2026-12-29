import Foundation

public enum TaskPhase: String, CaseIterable, Sendable {
    case queued = "QUEUED"
    case preparing = "PREPARING"
    case running = "RUNNING"
    case holding = "HOLDING"
    case waitingDecision = "WAITING_DECISION"
    case correcting = "CORRECTING"
    case verifying = "VERIFYING"
    case awaitingAcceptance = "AWAITING_ACCEPTANCE"
    case done = "DONE"
    case blocked = "BLOCKED"
    case stopping = "STOPPING"
    case cancelled = "CANCELLED"
    case failed = "FAILED"

    public var displayName: String {
        switch self {
        case .queued: return "Queued"
        case .preparing: return "Preparing"
        case .running: return "Running"
        case .holding: return "Holding"
        case .waitingDecision: return "Waiting decision"
        case .correcting: return "Correcting"
        case .verifying: return "Verifying"
        case .awaitingAcceptance: return "Awaiting acceptance"
        case .done: return "Done"
        case .blocked: return "Blocked"
        case .stopping: return "Stopping"
        case .cancelled: return "Cancelled"
        case .failed: return "Failed"
        }
    }

    /// Phases where a CORRECTION or FINAL approval may be pending/actionable.
    public var requiresApproval: Bool {
        self == .waitingDecision || self == .awaitingAcceptance
    }
}

public enum ApprovalKind: String, Codable, Equatable, Sendable {
    case correction = "CORRECTION"
    case final = "FINAL"
}

public struct TaskSummary: Codable, Equatable, Sendable, Identifiable {
    public let taskId: String
    public let projectId: String
    public let creator: String
    public let clientTaskId: String
    public let goalVersion: String
    public let phase: String
    public let rev: String
    public let currentRunId: String?
    public let createdAt: String?
    public let updatedAt: String?

    public var id: String { taskId }
    public var phaseValue: TaskPhase? { TaskPhase(rawValue: phase) }

    public init(
        taskId: String,
        projectId: String,
        creator: String,
        clientTaskId: String,
        goalVersion: String,
        phase: String,
        rev: String,
        currentRunId: String? = nil,
        createdAt: String? = nil,
        updatedAt: String? = nil
    ) {
        self.taskId = taskId
        self.projectId = projectId
        self.creator = creator
        self.clientTaskId = clientTaskId
        self.goalVersion = goalVersion
        self.phase = phase
        self.rev = rev
        self.currentRunId = currentRunId
        self.createdAt = createdAt
        self.updatedAt = updatedAt
    }

    private enum CodingKeys: String, CodingKey {
        case taskId
        case projectId
        case creator
        case clientTaskId
        case goalVersion
        case phase
        case rev
        case currentRunId
        case createdAt
        case updatedAt
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.taskId = try container.decode(String.self, forKey: .taskId)
        self.projectId = try container.decode(String.self, forKey: .projectId)
        self.creator = (try? container.decodeIfPresent(String.self, forKey: .creator)) ?? ""
        self.clientTaskId = (try? container.decodeIfPresent(String.self, forKey: .clientTaskId)) ?? ""
        self.goalVersion = try FlexibleDecoding.requiredString(from: container, forKey: .goalVersion)
        self.phase = try container.decode(String.self, forKey: .phase)
        self.rev = try FlexibleDecoding.requiredString(from: container, forKey: .rev)
        self.currentRunId = (try? container.decodeIfPresent(String.self, forKey: .currentRunId)) ?? nil
        self.createdAt = (try? container.decodeIfPresent(String.self, forKey: .createdAt)) ?? nil
        self.updatedAt = (try? container.decodeIfPresent(String.self, forKey: .updatedAt)) ?? nil
    }
}

public struct TaskListPage: Codable, Equatable, Sendable {
    public let items: [TaskSummary]
    public let nextCursor: String
    public let hasMore: Bool

    public init(items: [TaskSummary], nextCursor: String = "", hasMore: Bool = false) {
        self.items = items
        self.nextCursor = nextCursor
        self.hasMore = hasMore
    }

    private enum CodingKeys: String, CodingKey {
        case items
        case nextCursor
        case hasMore
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.items = try container.decode([TaskSummary].self, forKey: .items)
        self.nextCursor = FlexibleDecoding.string(from: container, forKey: .nextCursor) ?? ""
        self.hasMore = (try? container.decodeIfPresent(Bool.self, forKey: .hasMore)) ?? false
    }
}

public struct Approval: Codable, Equatable, Sendable, Identifiable {
    public let approvalId: String
    public let taskId: String?
    public let runId: String?
    public let kind: String
    public let state: String
    public let approvalRev: String
    public let taskRev: String
    public let boundDigest: String
    public let expiresAt: String
    public let choices: [String]
    public let remainingSeconds: Int?
    public let executable: Bool?
    public let boundFacts: [String: JSONValue]?
    public let evidence: JSONValue?
    public let decisionRef: String?
    public let actor: String?
    public let choice: String?

    public var id: String { approvalId }
    public var kindValue: ApprovalKind? { ApprovalKind(rawValue: kind) }
    public var isPending: Bool { state == "PENDING" }
    public var isExecutable: Bool { isPending && (executable ?? false) }
    public var expiresAtDate: Date? { TimestampParser.parse(expiresAt) }

    public init(
        approvalId: String,
        taskId: String? = nil,
        runId: String? = nil,
        kind: String,
        state: String,
        approvalRev: String,
        taskRev: String,
        boundDigest: String,
        expiresAt: String,
        choices: [String],
        remainingSeconds: Int? = nil,
        executable: Bool? = nil,
        boundFacts: [String: JSONValue]? = nil,
        evidence: JSONValue? = nil,
        decisionRef: String? = nil,
        actor: String? = nil,
        choice: String? = nil
    ) {
        self.approvalId = approvalId
        self.taskId = taskId
        self.runId = runId
        self.kind = kind
        self.state = state
        self.approvalRev = approvalRev
        self.taskRev = taskRev
        self.boundDigest = boundDigest
        self.expiresAt = expiresAt
        self.choices = choices
        self.remainingSeconds = remainingSeconds
        self.executable = executable
        self.boundFacts = boundFacts
        self.evidence = evidence
        self.decisionRef = decisionRef
        self.actor = actor
        self.choice = choice
    }

    private enum CodingKeys: String, CodingKey {
        case approvalId
        case taskId
        case runId
        case kind
        case state
        case approvalRev
        case taskRev
        case boundDigest
        case expiresAt
        case choices
        case remainingSeconds
        case executable
        case boundFacts
        case evidence
        case decisionRef
        case actor
        case choice
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.approvalId = try container.decode(String.self, forKey: .approvalId)
        self.taskId = (try? container.decodeIfPresent(String.self, forKey: .taskId)) ?? nil
        self.runId = (try? container.decodeIfPresent(String.self, forKey: .runId)) ?? nil
        self.kind = try container.decode(String.self, forKey: .kind)
        self.state = try container.decode(String.self, forKey: .state)
        self.approvalRev = try FlexibleDecoding.requiredString(from: container, forKey: .approvalRev)
        self.taskRev = try FlexibleDecoding.requiredString(from: container, forKey: .taskRev)
        self.boundDigest = try container.decode(String.self, forKey: .boundDigest)
        self.expiresAt = try container.decode(String.self, forKey: .expiresAt)
        self.choices = (try? container.decodeIfPresent([String].self, forKey: .choices)) ?? []
        self.remainingSeconds = (try? container.decodeIfPresent(Int.self, forKey: .remainingSeconds)) ?? nil
        self.executable = (try? container.decodeIfPresent(Bool.self, forKey: .executable)) ?? nil
        self.boundFacts = (try? container.decodeIfPresent([String: JSONValue].self, forKey: .boundFacts)) ?? nil
        self.evidence = (try? container.decodeIfPresent(JSONValue.self, forKey: .evidence)) ?? nil
        self.decisionRef = (try? container.decodeIfPresent(String.self, forKey: .decisionRef)) ?? nil
        self.actor = (try? container.decodeIfPresent(String.self, forKey: .actor)) ?? nil
        self.choice = (try? container.decodeIfPresent(String.self, forKey: .choice)) ?? nil
    }
}

public struct ControlReceipt: Codable, Equatable, Sendable {
    public let receiptSeq: String?
    public let status: String?
    public let nativeRef: String?
    public let observedAt: String?
    public let reason: String?

    public init(
        receiptSeq: String? = nil,
        status: String? = nil,
        nativeRef: String? = nil,
        observedAt: String? = nil,
        reason: String? = nil
    ) {
        self.receiptSeq = receiptSeq
        self.status = status
        self.nativeRef = nativeRef
        self.observedAt = observedAt
        self.reason = reason
    }

    private enum CodingKeys: String, CodingKey {
        case receiptSeq
        case status
        case nativeRef
        case observedAt
        case reason
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.receiptSeq = FlexibleDecoding.string(from: container, forKey: .receiptSeq)
        self.status = (try? container.decodeIfPresent(String.self, forKey: .status)) ?? nil
        self.nativeRef = (try? container.decodeIfPresent(String.self, forKey: .nativeRef)) ?? nil
        self.observedAt = (try? container.decodeIfPresent(String.self, forKey: .observedAt)) ?? nil
        self.reason = (try? container.decodeIfPresent(String.self, forKey: .reason)) ?? nil
    }
}

/// Latest control command projection on a task (P4 REQUEST_STOP / CANCEL_RUN /
/// REQUEST_REPLAN or approval-bound A3 CANCEL_RUN / REQUEST_REPLAN).
public struct ControlCommand: Codable, Equatable, Sendable {
    public let commandId: String
    public let kind: String
    public let status: String
    public let runId: String?
    public let epoch: String?
    public let expectedPhase: String?
    /// Trimmed `STEER_RUN` instruction; `nil` for stop/cancel/replan commands.
    public let instruction: String?
    public let targetNodeId: String?
    public let claimedBy: String?
    public let nativeReceipt: ControlReceipt?
    public let createdAt: String?
    public let updatedAt: String?

    public init(
        commandId: String,
        kind: String,
        status: String,
        runId: String? = nil,
        epoch: String? = nil,
        expectedPhase: String? = nil,
        instruction: String? = nil,
        targetNodeId: String? = nil,
        claimedBy: String? = nil,
        nativeReceipt: ControlReceipt? = nil,
        createdAt: String? = nil,
        updatedAt: String? = nil
    ) {
        self.commandId = commandId
        self.kind = kind
        self.status = status
        self.runId = runId
        self.epoch = epoch
        self.expectedPhase = expectedPhase
        self.instruction = instruction
        self.targetNodeId = targetNodeId
        self.claimedBy = claimedBy
        self.nativeReceipt = nativeReceipt
        self.createdAt = createdAt
        self.updatedAt = updatedAt
    }

    private enum CodingKeys: String, CodingKey {
        case commandId
        case kind
        case status
        case runId
        case epoch
        case expectedPhase
        case instruction
        case targetNodeId
        case claimedBy
        case nativeReceipt
        case createdAt
        case updatedAt
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.commandId = try container.decode(String.self, forKey: .commandId)
        self.kind = try container.decode(String.self, forKey: .kind)
        self.status = try container.decode(String.self, forKey: .status)
        self.runId = (try? container.decodeIfPresent(String.self, forKey: .runId)) ?? nil
        self.epoch = FlexibleDecoding.string(from: container, forKey: .epoch)
        self.expectedPhase = (try? container.decodeIfPresent(String.self, forKey: .expectedPhase)) ?? nil
        self.instruction = FlexibleDecoding.string(from: container, forKey: .instruction)
        self.targetNodeId = (try? container.decodeIfPresent(String.self, forKey: .targetNodeId)) ?? nil
        self.claimedBy = (try? container.decodeIfPresent(String.self, forKey: .claimedBy)) ?? nil
        self.nativeReceipt = (try? container.decodeIfPresent(ControlReceipt.self, forKey: .nativeReceipt)) ?? nil
        self.createdAt = (try? container.decodeIfPresent(String.self, forKey: .createdAt)) ?? nil
        self.updatedAt = (try? container.decodeIfPresent(String.self, forKey: .updatedAt)) ?? nil
    }
}

public struct TaskDetail: Codable, Equatable, Sendable, Identifiable {
    public let taskId: String
    public let projectId: String
    public let creator: String
    public let clientTaskId: String
    public let goalVersion: String
    public let phase: String
    public let rev: String
    public let currentRunId: String?
    public let currentRunEpoch: String?
    /// Q1 `currentRunNodeId` (present since the cross-node takeover contract);
    /// nil on older/peer builds.
    public let currentRunNodeId: String?
    public let outputReceipt: TaskOutputReceipt?
    /// Raw Q1 project-apply projection; parsed defensively for presentation/retry.
    public let outputApply: JSONValue?
    /// Newest RETRY_OUTPUT_APPLY command projection.
    public let latestOutputApplyRetry: JSONValue?
    /// Optional execution intent recorded at creation (`code` or `analysis`);
    /// absent/null for legacy tasks and older coordinator payloads.
    public let deliveryType: String?
    /// Optional workspace request recorded at creation (`auto`,
    /// `isolated_copy` or `git_worktree`); absent/null for legacy tasks.
    public let workspaceMode: String?
    /// Development session id (explicit or coordinator-assigned `sess-*`);
    /// absent/null for tasks without a session and for legacy rows.
    public let developmentSession: String?
    public let latestControlCommand: ControlCommand?
    /// Raw Q1 `latestHandoff` (bounded run handoff summary for the current
    /// run). Kept as `JSONValue` so the parser can report missing vs malformed
    /// separately; normalized by `RunHandoffParser`.
    public let latestHandoff: JSONValue?
    /// Raw Q1 `latestTakeover` when the coordinator exposes it.
    /// Absent in same-node-only builds. Normalized
    /// best-effort by `TakeoverPlanner.latestState(for:)`.
    public let latestTakeover: JSONValue?
    public let goal: Goal?
    public let approvals: [Approval]

    public var id: String { taskId }
    public var phaseValue: TaskPhase? { TaskPhase(rawValue: phase) }

    public init(
        taskId: String,
        projectId: String,
        creator: String = "",
        clientTaskId: String = "",
        goalVersion: String,
        phase: String,
        rev: String,
        currentRunId: String? = nil,
        currentRunEpoch: String? = nil,
        currentRunNodeId: String? = nil,
        outputReceipt: TaskOutputReceipt? = nil,
        outputApply: JSONValue? = nil,
        latestOutputApplyRetry: JSONValue? = nil,
        deliveryType: String? = nil,
        workspaceMode: String? = nil,
        developmentSession: String? = nil,
        latestControlCommand: ControlCommand? = nil,
        latestHandoff: JSONValue? = nil,
        latestTakeover: JSONValue? = nil,
        goal: Goal? = nil,
        approvals: [Approval] = []
    ) {
        self.taskId = taskId
        self.projectId = projectId
        self.creator = creator
        self.clientTaskId = clientTaskId
        self.goalVersion = goalVersion
        self.phase = phase
        self.rev = rev
        self.currentRunId = currentRunId
        self.currentRunEpoch = currentRunEpoch
        self.currentRunNodeId = currentRunNodeId
        self.outputReceipt = outputReceipt
        self.outputApply = outputApply
        self.latestOutputApplyRetry = latestOutputApplyRetry
        self.deliveryType = deliveryType
        self.workspaceMode = workspaceMode
        self.developmentSession = developmentSession
        self.latestControlCommand = latestControlCommand
        self.latestHandoff = latestHandoff
        self.latestTakeover = latestTakeover
        self.goal = goal
        self.approvals = approvals
    }

    private enum CodingKeys: String, CodingKey {
        case taskId
        case projectId
        case creator
        case clientTaskId
        case goalVersion
        case phase
        case rev
        case currentRunId
        case currentRunEpoch
        case currentRunNodeId
        case outputReceipt
        case outputApply
        case latestOutputApplyRetry
        case deliveryType
        case workspaceMode
        case developmentSession
        case latestControlCommand
        case latestHandoff
        case latestTakeover
        case goal
        case approvals
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.taskId = try container.decode(String.self, forKey: .taskId)
        self.projectId = try container.decode(String.self, forKey: .projectId)
        self.creator = (try? container.decodeIfPresent(String.self, forKey: .creator)) ?? ""
        self.clientTaskId = (try? container.decodeIfPresent(String.self, forKey: .clientTaskId)) ?? ""
        self.goalVersion = try FlexibleDecoding.requiredString(from: container, forKey: .goalVersion)
        self.phase = try container.decode(String.self, forKey: .phase)
        self.rev = try FlexibleDecoding.requiredString(from: container, forKey: .rev)
        self.currentRunId = (try? container.decodeIfPresent(String.self, forKey: .currentRunId)) ?? nil
        self.currentRunEpoch = FlexibleDecoding.string(from: container, forKey: .currentRunEpoch)
        self.currentRunNodeId = FlexibleDecoding.string(from: container, forKey: .currentRunNodeId)
        self.outputReceipt = try? container.decodeIfPresent(TaskOutputReceipt.self, forKey: .outputReceipt)
        self.outputApply = (try? container.decodeIfPresent(JSONValue.self, forKey: .outputApply)) ?? nil
        self.latestOutputApplyRetry = (try? container.decodeIfPresent(JSONValue.self, forKey: .latestOutputApplyRetry)) ?? nil
        self.deliveryType = FlexibleDecoding.string(from: container, forKey: .deliveryType)
        self.workspaceMode = FlexibleDecoding.string(from: container, forKey: .workspaceMode)
        self.developmentSession = FlexibleDecoding.string(from: container, forKey: .developmentSession)
        self.latestControlCommand = (try? container.decodeIfPresent(ControlCommand.self, forKey: .latestControlCommand)) ?? nil
        self.latestHandoff = (try? container.decodeIfPresent(JSONValue.self, forKey: .latestHandoff)) ?? nil
        self.latestTakeover = (try? container.decodeIfPresent(JSONValue.self, forKey: .latestTakeover)) ?? nil
        self.goal = (try? container.decodeIfPresent(Goal.self, forKey: .goal)) ?? nil
        self.approvals = (try? container.decodeIfPresent([Approval].self, forKey: .approvals)) ?? []
    }
}

/// Task list row enriched with pending approvals from task detail.
///
/// `pendingApprovals == nil` means the detail lookup failed (mirrors the web
/// client's "approvals unavailable" state); `[]` means the phase cannot have
/// pending approvals or the detail reported none.
public struct TaskListItem: Equatable, Sendable, Identifiable {
    public let summary: TaskSummary
    public let phase: String
    public let rev: String
    public let pendingApprovals: [Approval]?
    public let approvalsUnavailableReason: String?

    public var id: String { summary.taskId }
    public var taskId: String { summary.taskId }

    public var pendingApprovalCount: Int? {
        pendingApprovals?.count
    }

    public var pendingApprovalKinds: [String] {
        guard let pendingApprovals else { return [] }
        var seen = Set<String>()
        var kinds: [String] = []
        for approval in pendingApprovals where seen.insert(approval.kind).inserted {
            kinds.append(approval.kind)
        }
        return kinds
    }

    public var hasActionableApproval: Bool {
        pendingApprovals?.contains(where: \.isExecutable) ?? false
    }

    public init(
        summary: TaskSummary,
        phase: String? = nil,
        rev: String? = nil,
        pendingApprovals: [Approval]?,
        approvalsUnavailableReason: String? = nil
    ) {
        self.summary = summary
        self.phase = phase ?? summary.phase
        self.rev = rev ?? summary.rev
        self.pendingApprovals = pendingApprovals
        self.approvalsUnavailableReason = approvalsUnavailableReason
    }
}

/// Optional P2 approval-policy request object:
/// `{"makerChecker": bool, "requiredApprovals": 1..5}` (default 1).
/// `requiredApprovals > 1` requires `makerChecker == true`. The fixed
/// correction/final metadata is server-owned and never sent by the client.
public struct TaskApprovalPolicyRequest: Codable, Equatable, Sendable {
    public let makerChecker: Bool
    public let requiredApprovals: Int

    public init(makerChecker: Bool, requiredApprovals: Int = 1) {
        self.makerChecker = makerChecker
        self.requiredApprovals = requiredApprovals
    }
}

/// P2 create-task body. The original eight fields are always present; the
/// optional execution/approval-policy fields are additive and omitted on the
/// wire when nil, so legacy requests keep the exact historical shape.
public struct TaskCreateRequest: Codable, Equatable, Sendable {
    public let clientTaskId: String
    public let projectId: String
    public let nodeId: String
    public let harness: String
    public let mode: String
    public let capabilityRef: String
    public let sopRef: String
    public let goal: Goal
    public let deliveryType: String?
    public let workspaceMode: String?
    public let developmentSession: String?
    public let approvalPolicy: TaskApprovalPolicyRequest?

    public init(
        clientTaskId: String,
        projectId: String,
        nodeId: String,
        harness: String,
        mode: String,
        capabilityRef: String,
        sopRef: String,
        goal: Goal,
        deliveryType: String? = nil,
        workspaceMode: String? = nil,
        developmentSession: String? = nil,
        approvalPolicy: TaskApprovalPolicyRequest? = nil
    ) {
        self.clientTaskId = clientTaskId
        self.projectId = projectId
        self.nodeId = nodeId
        self.harness = harness
        self.mode = mode
        self.capabilityRef = capabilityRef
        self.sopRef = sopRef
        self.goal = goal
        self.deliveryType = deliveryType
        self.workspaceMode = workspaceMode
        self.developmentSession = developmentSession
        self.approvalPolicy = approvalPolicy
    }
}

public struct TaskAccepted: Codable, Equatable, Sendable {
    public let taskId: String
    public let goalVersion: String
    public let taskRev: String
    public let phase: String
    public let commandId: String
    /// Explicit or coordinator-assigned development session; present only when
    /// the task carries a session (legacy responses omit it).
    public let developmentSession: String?

    public init(
        taskId: String,
        goalVersion: String,
        taskRev: String,
        phase: String,
        commandId: String,
        developmentSession: String? = nil
    ) {
        self.taskId = taskId
        self.goalVersion = goalVersion
        self.taskRev = taskRev
        self.phase = phase
        self.commandId = commandId
        self.developmentSession = developmentSession
    }

    private enum CodingKeys: String, CodingKey {
        case taskId
        case goalVersion
        case taskRev
        case phase
        case commandId
        case developmentSession
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.taskId = try container.decode(String.self, forKey: .taskId)
        self.goalVersion = try FlexibleDecoding.requiredString(from: container, forKey: .goalVersion)
        self.taskRev = try FlexibleDecoding.requiredString(from: container, forKey: .taskRev)
        self.phase = try container.decode(String.self, forKey: .phase)
        self.commandId = try container.decode(String.self, forKey: .commandId)
        self.developmentSession = FlexibleDecoding.string(from: container, forKey: .developmentSession)
    }
}

public struct ApprovalDecisionRequest: Codable, Equatable, Sendable {
    public let choice: String
    public let expectedTaskRev: String
    public let expectedApprovalRev: String
    public let boundDigest: String
    public let reason: String?

    public init(
        choice: String,
        expectedTaskRev: String,
        expectedApprovalRev: String,
        boundDigest: String,
        reason: String? = nil
    ) {
        self.choice = choice
        self.expectedTaskRev = expectedTaskRev
        self.expectedApprovalRev = expectedApprovalRev
        self.boundDigest = boundDigest
        self.reason = reason
    }
}

public struct ApprovalDecisionResponse: Codable, Equatable, Sendable {
    public let decisionId: String
    public let taskRev: String
    public let taskPhase: String?
    public let approvalId: String?
    public let approvalRev: String?
    public let approvalState: String?
    public let choice: String?
    public let commandId: String?
    public let taskId: String?

    public init(
        decisionId: String,
        taskRev: String,
        taskPhase: String? = nil,
        approvalId: String? = nil,
        approvalRev: String? = nil,
        approvalState: String? = nil,
        choice: String? = nil,
        commandId: String? = nil,
        taskId: String? = nil
    ) {
        self.decisionId = decisionId
        self.taskRev = taskRev
        self.taskPhase = taskPhase
        self.approvalId = approvalId
        self.approvalRev = approvalRev
        self.approvalState = approvalState
        self.choice = choice
        self.commandId = commandId
        self.taskId = taskId
    }

    private enum CodingKeys: String, CodingKey {
        case decisionId
        case taskRev
        case taskPhase
        case approvalId
        case approvalRev
        case approvalState
        case choice
        case commandId
        case taskId
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.decisionId = try container.decode(String.self, forKey: .decisionId)
        self.taskRev = try FlexibleDecoding.requiredString(from: container, forKey: .taskRev)
        self.taskPhase = (try? container.decodeIfPresent(String.self, forKey: .taskPhase)) ?? nil
        self.approvalId = (try? container.decodeIfPresent(String.self, forKey: .approvalId)) ?? nil
        self.approvalRev = FlexibleDecoding.string(from: container, forKey: .approvalRev)
        self.approvalState = (try? container.decodeIfPresent(String.self, forKey: .approvalState)) ?? nil
        self.choice = (try? container.decodeIfPresent(String.self, forKey: .choice)) ?? nil
        self.commandId = (try? container.decodeIfPresent(String.self, forKey: .commandId)) ?? nil
        self.taskId = (try? container.decodeIfPresent(String.self, forKey: .taskId)) ?? nil
    }
}
