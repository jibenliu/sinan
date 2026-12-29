import Foundation

/// Form state for creating a task (P2). Kept as plain values so validation and
/// request building are testable without SwiftUI.
public struct TaskCreateDraft: Equatable, Sendable {
    /// Legacy callers without a P1 directory can use only the built-ins.
    public static let harnessOptions = ["codex", "claude"]

    /// Optional execution intent values accepted by `POST /api/v1/tasks`.
    public static let deliveryTypeOptions = ["code", "analysis"]
    /// Optional workspace request values accepted by `POST /api/v1/tasks`.
    public static let workspaceModeOptions = ["auto", "isolated_copy", "git_worktree"]
    /// Positive-decision quorum range for maker-checker approval policies.
    public static let requiredApprovalsRange = 1...5

    /// Legacy/default execution intent: omitted on the wire so legacy 8-field
    /// requests keep their exact shape.
    public static let defaultDeliveryType = "code"
    /// Legacy/default workspace request: omitted on the wire.
    public static let defaultWorkspaceMode = "auto"
    public static let defaultRequiredApprovals = 1

    public var clientTaskId: String
    public var projectId: String
    public var nodeId: String
    /// The P1 selection is local context and never part of the POST body.
    public var executionTool: ProjectTool?
    private var pickedDirectoryNode = false
    /// Empty until the user explicitly selects an execution tool.
    public var harness: String
    public var mode: String
    public var capabilityRef: String
    public var sopRef: String
    public var goalText: String
    /// Execution intent: `code` (default/legacy) or `analysis`.
    public var deliveryType: String
    /// Workspace request: `auto` (default/legacy), `isolated_copy` or
    /// `git_worktree`.
    public var workspaceMode: String
    /// Optional development session id; empty/whitespace-only is omitted from
    /// the request.
    public var developmentSession: String
    /// Maker-checker policy toggle; off keeps the legacy policy and omits
    /// `approvalPolicy` from the request.
    public var makerChecker: Bool
    /// Positive-decision quorum (1..5); only meaningful when `makerChecker` is
    /// on.
    public var requiredApprovals: Int

    public init(
        clientTaskId: String = ClientTaskID.make(),
        projectId: String = ClientConfiguration.Defaults.projectID,
        nodeId: String = ClientConfiguration.Defaults.defaultNodeID,
        harness: String = "",
        mode: String = ClientConfiguration.Defaults.defaultMode,
        capabilityRef: String = ClientConfiguration.Defaults.defaultCapabilityRef,
        sopRef: String = ClientConfiguration.Defaults.defaultSOPRef,
        goalText: String = GoalText.prettyJSON(GoalText.sample()),
        deliveryType: String = "code",
        workspaceMode: String = "auto",
        developmentSession: String = "",
        makerChecker: Bool = false,
        requiredApprovals: Int = 1
    ) {
        self.clientTaskId = clientTaskId
        self.projectId = projectId
        self.nodeId = nodeId
        self.harness = harness
        self.mode = mode
        self.capabilityRef = capabilityRef
        self.sopRef = sopRef
        self.goalText = goalText
        self.deliveryType = deliveryType
        self.workspaceMode = workspaceMode
        self.developmentSession = developmentSession
        self.makerChecker = makerChecker
        self.requiredApprovals = requiredApprovals
    }

    public static func sample(
        projectID: String = ClientConfiguration.Defaults.projectID,
        nodeID: String = ClientConfiguration.Defaults.defaultNodeID,
        harness: String = "",
        capabilityRef: String = ClientConfiguration.Defaults.defaultCapabilityRef,
        deliveryType: String = "code",
        workspaceMode: String = "auto",
        developmentSession: String = "",
        makerChecker: Bool = false,
        requiredApprovals: Int = 1
    ) -> TaskCreateDraft {
        TaskCreateDraft(
            projectId: projectID,
            nodeId: nodeID,
            harness: harness,
            capabilityRef: capabilityRef,
            deliveryType: deliveryType,
            workspaceMode: workspaceMode,
            developmentSession: developmentSession,
            makerChecker: makerChecker,
            requiredApprovals: requiredApprovals
        )
    }

    /// Picking a node never fills in a tool name.
    public var isHarnessSelected: Bool {
        let name = harness.trimmingCharacters(in: .whitespacesAndNewlines)
        if let executionTool { return executionTool.harness == name }
        return !pickedDirectoryNode && Self.harnessOptions.contains(name)
    }

    /// Trimmed development session id, or nil when the field is empty.
    public var trimmedDevelopmentSession: String? {
        let value = developmentSession.trimmingCharacters(in: .whitespacesAndNewlines)
        return value.isEmpty ? nil : value
    }

    /// Readable picker label for a delivery type value.
    public static func deliveryTypeLabel(_ value: String) -> String {
        switch value.trimmingCharacters(in: .whitespacesAndNewlines) {
        case "code": return "Code — edit the project workspace"
        case "analysis": return "Analysis — isolated analysis sandbox"
        default: return value
        }
    }

    /// Readable picker label for a workspace mode value.
    public static func workspaceModeLabel(_ value: String) -> String {
        switch value.trimmingCharacters(in: .whitespacesAndNewlines) {
        case "auto": return "Auto — node policy decides"
        case "isolated_copy": return "Isolated copy"
        case "git_worktree": return "Git worktree"
        default: return value
        }
    }

    /// Apply a directory selection without implicitly picking a harness.
    public mutating func selectNode(_ node: NodeInfo) {
        pickedDirectoryNode = true
        nodeId = node.nodeId
        executionTool = ProjectTool(projectID: projectId, node: node)
        capabilityRef = node.capabilityRef
    }
}

public struct TaskCreatePreparation: Equatable, Sendable {
    public let request: TaskCreateRequest
    public let idempotencyKey: String
    public let goal: Goal

    public init(request: TaskCreateRequest, idempotencyKey: String, goal: Goal) {
        self.request = request
        self.idempotencyKey = idempotencyKey
        self.goal = goal
    }
}

public enum TaskCreatePlanner {
    public static let missingHarnessMessage = "Select a harness explicitly for this node."
    public static let invalidHarnessMessage = "This harness is unavailable on the selected node."
    public static let targetChanged = "The project, node or tool changed. Reload project nodes and select the tool again."
    public static let readOnlyMessage = "Read-only tasks require READ_ONLY mode and an empty goal.allow list."

    static func toolIssues(
        _ tool: ProjectTool?, project: String, node: String, capability: String,
        harness: String, mode: String, goal: Goal
    ) -> [String] {
        if mode == "READ_ONLY" && !goal.allow.isEmpty { return [readOnlyMessage] }
        guard let tool else { return [] }
        guard tool.projectID == project, tool.nodeID == node,
              tool.capabilityRef == capability, tool.harness == harness
        else { return [targetChanged] }
        guard tool.supports(mode) else {
            return [tool.canWrite ? "This node does not support the selected mode." : readOnlyMessage]
        }
        return []
    }
    public static let invalidDeliveryTypeMessage = "deliveryType must be 'code' or 'analysis'."
    public static let invalidWorkspaceModeMessage = "workspaceMode must be 'auto', 'isolated_copy' or 'git_worktree'."
    public static let invalidDevelopmentSessionMessage = "developmentSession must be 1-64 characters of letters, digits, '.', '_' or '-', starting with a letter or digit."
    public static let developmentSessionAnalysisMessage = "developmentSession cannot be used for analysis delivery."
    public static let developmentSessionIsolatedCopyMessage = "developmentSession cannot be combined with isolated_copy."
    public static let invalidRequiredApprovalsMessage = "approvalPolicy.requiredApprovals must be between 1 and 5."
    public static let requiredApprovalsMakerCheckerMessage = "approvalPolicy.requiredApprovals > 1 requires makerChecker=true."

    /// Deterministic idempotency key for P2: retrying the same clientTaskId with
    /// the same payload replays the original response; using the same id with
    /// a different payload returns `KEY_REUSED` (rotate the id after success).
    public static func idempotencyKey(clientTaskId: String) -> String {
        "nodeclient-task:\(clientTaskId.trimmingCharacters(in: .whitespacesAndNewlines))"
    }

    /// ASCII-only mirror of the coordinator/OpenAPI pattern
    /// `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` (1..64 code points).
    public static func isValidDevelopmentSession(_ value: String) -> Bool {
        let scalars = Array(value.unicodeScalars)
        guard (1...64).contains(scalars.count) else { return false }
        func isASCIIAlphanumeric(_ scalar: Unicode.Scalar) -> Bool {
            (scalar.value >= 48 && scalar.value <= 57)
                || (scalar.value >= 65 && scalar.value <= 90)
                || (scalar.value >= 97 && scalar.value <= 122)
        }
        guard let first = scalars.first, isASCIIAlphanumeric(first) else { return false }
        return scalars.dropFirst().allSatisfy { scalar in
            isASCIIAlphanumeric(scalar) || scalar == "." || scalar == "_" || scalar == "-"
        }
    }

    /// Mirrors `approvalPolicy` rules: `requiredApprovals` is 1..5 and values
    /// greater than 1 require `makerChecker == true`.
    public static func approvalPolicyIssues(makerChecker: Bool, requiredApprovals: Int) -> [String] {
        if !TaskCreateDraft.requiredApprovalsRange.contains(requiredApprovals) {
            return [invalidRequiredApprovalsMessage]
        }
        if requiredApprovals > 1 && !makerChecker {
            return [requiredApprovalsMakerCheckerMessage]
        }
        return []
    }

    /// All form-level issues, including goal JSON parse/validation messages.
    public static func validate(_ draft: TaskCreateDraft) -> [String] {
        var issues: [String] = []
        func check(_ value: String, _ label: String) {
            let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed.isEmpty {
                issues.append("\(label) must not be empty.")
            } else if trimmed.unicodeScalars.contains(where: { $0.value < 0x20 || $0.value == 0x7F }) {
                issues.append("\(label) must not contain control characters.")
            }
        }
        check(draft.clientTaskId, "clientTaskId")
        check(draft.projectId, "projectId")
        check(draft.nodeId, "nodeId")
        let harness = draft.harness.trimmingCharacters(in: .whitespacesAndNewlines)
        if harness.isEmpty {
            issues.append(missingHarnessMessage)
        } else if harness.unicodeScalars.contains(where: { $0.value < 0x20 || $0.value == 0x7F }) {
            issues.append("harness must not contain control characters.")
        } else if !draft.isHarnessSelected {
            issues.append(invalidHarnessMessage)
        }
        check(draft.mode, "mode")
        check(draft.capabilityRef, "capabilityRef")
        check(draft.sopRef, "sopRef")
        issues.append(contentsOf: normalizeExecution(draft).issues)

        if draft.goalText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            issues.append("Goal JSON must not be empty.")
        } else {
            do {
                let goal = try GoalText.parse(draft.goalText)
                issues += toolIssues(
                    draft.executionTool, project: draft.projectId.trimmingCharacters(in: .whitespacesAndNewlines),
                    node: draft.nodeId.trimmingCharacters(in: .whitespacesAndNewlines),
                    capability: draft.capabilityRef.trimmingCharacters(in: .whitespacesAndNewlines),
                    harness: harness, mode: draft.mode.trimmingCharacters(in: .whitespacesAndNewlines), goal: goal
                )
            } catch let error as GoalParseError {
                switch error {
                case .validation(let goalIssues):
                    issues.append(contentsOf: goalIssues)
                case .empty:
                    issues.append("Goal JSON must not be empty.")
                case .invalidJSON(let message):
                    issues.append("Goal JSON is invalid: \(message)")
                }
            } catch {
                issues.append("Goal JSON is invalid: \(error.localizedDescription)")
            }
        }
        return issues
    }

    /// Build the validated P2 request + idempotency key. Throws `GoalParseError`
    /// when the goal JSON is malformed so the form can highlight the goal field,
    /// and `ClientError` for other invalid fields.
    ///
    /// Default execution values (`code`/`auto`, empty session, maker-checker
    /// off) are omitted from the request so legacy 8-field bodies stay byte
    /// compatible; non-default values are always included explicitly.
    public static func prepare(_ draft: TaskCreateDraft) throws -> TaskCreatePreparation {
        let goal = try GoalText.parse(draft.goalText)

        var issues: [String] = []
        func trimmed(_ value: String, _ label: String) -> String? {
            let value = value.trimmingCharacters(in: .whitespacesAndNewlines)
            if value.isEmpty {
                issues.append("\(label) must not be empty.")
                return nil
            }
            if value.unicodeScalars.contains(where: { $0.value < 0x20 || $0.value == 0x7F }) {
                issues.append("\(label) must not contain control characters.")
                return nil
            }
            return value
        }
        let clientTaskId = trimmed(draft.clientTaskId, "clientTaskId")
        let projectId = trimmed(draft.projectId, "projectId")
        let nodeId = trimmed(draft.nodeId, "nodeId")
        let harness: String?
        let rawHarness = draft.harness.trimmingCharacters(in: .whitespacesAndNewlines)
        if rawHarness.isEmpty {
            issues.append(Self.missingHarnessMessage)
            harness = nil
        } else if rawHarness.unicodeScalars.contains(where: { $0.value < 0x20 || $0.value == 0x7F }) {
            issues.append("harness must not contain control characters.")
            harness = nil
        } else if !draft.isHarnessSelected {
            issues.append(Self.invalidHarnessMessage)
            harness = nil
        } else {
            harness = rawHarness
        }
        let mode = trimmed(draft.mode, "mode")
        let capabilityRef = trimmed(draft.capabilityRef, "capabilityRef")
        let sopRef = trimmed(draft.sopRef, "sopRef")
        let executionResult = normalizeExecution(draft)
        issues.append(contentsOf: executionResult.issues)
        guard issues.isEmpty,
              let clientTaskId, let projectId, let nodeId, let harness,
              let mode, let capabilityRef, let sopRef,
              let execution = executionResult.execution
        else {
            throw ClientError(kind: .invalidRequest, message: issues.joined(separator: " "))
        }

        let targetIssues = toolIssues(
            draft.executionTool, project: projectId, node: nodeId, capability: capabilityRef,
            harness: harness, mode: mode, goal: goal
        )
        guard targetIssues.isEmpty else {
            throw ClientError(kind: .invalidRequest, message: targetIssues.joined(separator: " "))
        }
        let request = TaskCreateRequest(
            clientTaskId: clientTaskId,
            projectId: projectId,
            nodeId: nodeId,
            harness: harness,
            mode: mode,
            capabilityRef: capabilityRef,
            sopRef: sopRef,
            goal: goal,
            deliveryType: execution.deliveryType == TaskCreateDraft.defaultDeliveryType ? nil : execution.deliveryType,
            workspaceMode: execution.workspaceMode == TaskCreateDraft.defaultWorkspaceMode ? nil : execution.workspaceMode,
            developmentSession: execution.developmentSession,
            approvalPolicy: execution.makerChecker
                ? TaskApprovalPolicyRequest(makerChecker: true, requiredApprovals: execution.requiredApprovals)
                : nil
        )
        return TaskCreatePreparation(
            request: request,
            idempotencyKey: idempotencyKey(clientTaskId: clientTaskId),
            goal: goal
        )
    }

    /// Validate the optional execution/approval-policy fields on a ready-to-send
    /// request. Mirrors coordinator semantics: absent or empty-string optional
    /// fields are treated as omitted (the session regex is checked verbatim,
    /// without trimming); enum, session, combination and quorum rules match the
    /// server and are rejected before any network call.
    public static func executionRequestIssues(_ request: TaskCreateRequest) -> [String] {
        var issues: [String] = []
        let rawDelivery = request.deliveryType.flatMap { $0.isEmpty ? nil : $0 }
        let rawWorkspace = request.workspaceMode.flatMap { $0.isEmpty ? nil : $0 }
        let rawSession = request.developmentSession.flatMap { $0.isEmpty ? nil : $0 }
        let effectiveDelivery = rawDelivery ?? TaskCreateDraft.defaultDeliveryType
        let effectiveWorkspace = rawWorkspace ?? TaskCreateDraft.defaultWorkspaceMode

        if let rawDelivery, !TaskCreateDraft.deliveryTypeOptions.contains(rawDelivery) {
            issues.append(invalidDeliveryTypeMessage)
        }
        if let rawWorkspace, !TaskCreateDraft.workspaceModeOptions.contains(rawWorkspace) {
            issues.append(invalidWorkspaceModeMessage)
        }
        var sessionValid = true
        if let rawSession, !isValidDevelopmentSession(rawSession) {
            sessionValid = false
            issues.append(invalidDevelopmentSessionMessage)
        }
        if rawSession != nil, sessionValid,
           TaskCreateDraft.deliveryTypeOptions.contains(effectiveDelivery),
           TaskCreateDraft.workspaceModeOptions.contains(effectiveWorkspace) {
            issues.append(contentsOf: executionCombinationIssues(
                deliveryType: effectiveDelivery,
                workspaceMode: effectiveWorkspace,
                hasSession: true
            ))
        }
        if let policy = request.approvalPolicy {
            issues.append(contentsOf: approvalPolicyIssues(
                makerChecker: policy.makerChecker,
                requiredApprovals: policy.requiredApprovals
            ))
        }
        return issues
    }

    // MARK: - Execution normalization

    private struct NormalizedExecution {
        let deliveryType: String
        let workspaceMode: String
        let developmentSession: String?
        let makerChecker: Bool
        let requiredApprovals: Int
    }

    private static func executionCombinationIssues(
        deliveryType: String,
        workspaceMode: String,
        hasSession: Bool
    ) -> [String] {
        guard hasSession else { return [] }
        var issues: [String] = []
        if deliveryType == "analysis" {
            issues.append(developmentSessionAnalysisMessage)
        }
        if workspaceMode == "isolated_copy" {
            issues.append(developmentSessionIsolatedCopyMessage)
        }
        return issues
    }

    private static func normalizeExecution(
        _ draft: TaskCreateDraft
    ) -> (execution: NormalizedExecution?, issues: [String]) {
        var issues: [String] = []
        let delivery = draft.deliveryType.trimmingCharacters(in: .whitespacesAndNewlines)
        let deliveryValid = TaskCreateDraft.deliveryTypeOptions.contains(delivery)
        if !deliveryValid {
            issues.append(invalidDeliveryTypeMessage)
        }
        let workspace = draft.workspaceMode.trimmingCharacters(in: .whitespacesAndNewlines)
        let workspaceValid = TaskCreateDraft.workspaceModeOptions.contains(workspace)
        if !workspaceValid {
            issues.append(invalidWorkspaceModeMessage)
        }
        let rawSession = draft.developmentSession.trimmingCharacters(in: .whitespacesAndNewlines)
        let session: String?
        if rawSession.isEmpty {
            session = nil
        } else if isValidDevelopmentSession(rawSession) {
            session = rawSession
        } else {
            session = nil
            issues.append(invalidDevelopmentSessionMessage)
        }
        if deliveryValid, workspaceValid, session != nil {
            issues.append(contentsOf: executionCombinationIssues(
                deliveryType: delivery,
                workspaceMode: workspace,
                hasSession: true
            ))
        }
        issues.append(contentsOf: approvalPolicyIssues(
            makerChecker: draft.makerChecker,
            requiredApprovals: draft.requiredApprovals
        ))
        guard issues.isEmpty else { return (nil, issues) }
        return (
            NormalizedExecution(
                deliveryType: delivery,
                workspaceMode: workspace,
                developmentSession: session,
                makerChecker: draft.makerChecker,
                requiredApprovals: draft.requiredApprovals
            ),
            []
        )
    }
}
