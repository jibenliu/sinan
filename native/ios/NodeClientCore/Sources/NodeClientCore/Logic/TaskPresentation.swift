import Foundation

public enum PresentationTone: String, Equatable, Sendable {
    case neutral
    case info
    case pending
    case success
    case warning
    case error
}

public struct TaskGuidance: Equatable, Sendable {
    public let tone: PresentationTone
    public let title: String
    public let message: String

    public init(tone: PresentationTone, title: String, message: String) {
        self.tone = tone
        self.title = title
        self.message = message
    }
}

public struct ControlSummary: Equatable, Sendable {
    public let tone: PresentationTone
    public let headline: String
    public let detail: String?
    public let command: ControlCommand

    public init(tone: PresentationTone, headline: String, detail: String?, command: ControlCommand) {
        self.tone = tone
        self.headline = headline
        self.detail = detail
        self.command = command
    }
}

public struct BoundFactItem: Equatable, Sendable, Identifiable {
    public let key: String
    public let label: String
    public let value: String

    public var id: String { key }

    public init(key: String, label: String, value: String) {
        self.key = key
        self.label = label
        self.value = value
    }
}

/// Pure, testable presentation logic for task phase, approvals, latest control
/// and phase-aware guidance. It mirrors the web client's semantics:
/// - `STOPPING` is never presented as cancelled until the node confirms;
/// - pending approvals only allow decisions when the server marks them
///   executable;
/// - after REPLAN / REQUEST_REVISION the user is directed to P3 goal revision,
///   which this client supports for HOLDING / WAITING_DECISION tasks;
/// - STOPPING retry / degraded wording matches P4 retry semantics;
/// - destructive choices warn about their effect before submitting.
public enum TaskPresentation {
    public static let pendingStatuses: Set<String> = ["PENDING", "DELIVERED", "ACCEPTED"]
    public static let degradedStatuses: Set<String> = ["UNSUPPORTED", "REJECTED", "UNKNOWN", "EXPIRED"]

    // MARK: - Approvals

    public static func approvalKindPriority(_ kind: String) -> Int {
        switch kind {
        case "CORRECTION": return 0
        case "FINAL": return 1
        default: return 2
        }
    }

    /// Pending approvals, executable first, then CORRECTION before FINAL, then
    /// soonest expiry. Deterministic.
    public static func pendingApprovals(in approvals: [Approval]) -> [Approval] {
        approvals.filter(\.isPending).sorted { lhs, rhs in
            if lhs.isExecutable != rhs.isExecutable {
                return lhs.isExecutable
            }
            let leftPriority = approvalKindPriority(lhs.kind)
            let rightPriority = approvalKindPriority(rhs.kind)
            if leftPriority != rightPriority {
                return leftPriority < rightPriority
            }
            let leftRemaining = lhs.remainingSeconds ?? Int.max
            let rightRemaining = rhs.remainingSeconds ?? Int.max
            if leftRemaining != rightRemaining {
                return leftRemaining < rightRemaining
            }
            return lhs.approvalId < rhs.approvalId
        }
    }

    public static func actionableApproval(in task: TaskDetail) -> Approval? {
        pendingApprovals(in: task.approvals).first
    }

    public static func approvalStateTone(_ state: String) -> PresentationTone {
        switch state {
        case "PENDING": return .pending
        case "DECIDED": return .success
        case "EXPIRED": return .warning
        case "SUPERSEDED", "REVOKED": return .neutral
        default: return .neutral
        }
    }

    public static func approvalStateLabel(_ state: String) -> String {
        switch state {
        case "PENDING": return "Pending"
        case "DECIDED": return "Decided"
        case "EXPIRED": return "Expired"
        case "SUPERSEDED": return "Superseded"
        case "REVOKED": return "Revoked"
        default: return state
        }
    }

    public static func kindLabel(_ kind: String) -> String {
        switch kind {
        case "CORRECTION": return "Correction"
        case "FINAL": return "Final"
        default: return kind
        }
    }

    public static func controlKindLabel(_ kind: String) -> String {
        switch kind {
        case "REQUEST_STOP": return "Request stop"
        case "CANCEL_RUN": return "Cancel run"
        case "REQUEST_REPLAN": return "Replan"
        case "STEER_RUN": return "Steer active turn"
        case "CORRECT": return "Correct"
        case "RETURN_FOR_REVISION": return "Return for revision"
        default: return kind
        }
    }

    public static func remainingSecondsText(_ seconds: Int?) -> String? {
        guard let seconds else { return nil }
        if seconds <= 0 {
            return "expired"
        }
        if seconds < 60 {
            return "\(seconds)s remaining"
        }
        if seconds < 3600 {
            return "\(seconds / 60)m \(seconds % 60)s remaining"
        }
        return "\(seconds / 3600)h \((seconds % 3600) / 60)m remaining"
    }

    /// Key facts bound to an approval, in a stable display order. Unknown
    /// extra keys are appended sorted so future coordinator facts remain
    /// visible.
    public static func boundFacts(for approval: Approval) -> [BoundFactItem] {
        guard let facts = approval.boundFacts else { return [] }
        let orderedKeys: [(String, String)] = [
            ("taskId", "Task"),
            ("runId", "Run"),
            ("nodeId", "Node"),
            ("epoch", "Epoch"),
            ("goalVersion", "Goal version"),
            ("planRef", "Plan"),
            ("workspaceRev", "Workspace rev"),
            ("capabilityRef", "Capability"),
            ("decisionRef", "Decision"),
            ("artifactRef", "Artifact"),
            ("bundleId", "Bundle"),
            ("verifierVersion", "Verifier"),
            ("originalActionDigest", "Original action"),
            ("replacementPlanDigest", "Replacement plan"),
            ("allowedChoiceSet", "Allowed choices"),
        ]
        var items: [BoundFactItem] = []
        // `preview` is rendered by ApprovalPreviewParser (bounded summary/files/
        // diff) and must never be dumped raw into the generic bound-facts list.
        var handled = Set<String>(["expiresAt", "preview"])
        for (key, label) in orderedKeys {
            handled.insert(key)
            guard let value = facts[key] else { continue }
            items.append(BoundFactItem(key: key, label: label, value: displayFact(value)))
        }
        for key in facts.keys.sorted() where !handled.contains(key) {
            if let value = facts[key] {
                items.append(BoundFactItem(key: key, label: key, value: displayFact(value)))
            }
        }
        return items
    }

    private static func displayFact(_ value: JSONValue) -> String {
        if let array = value.arrayValue, array.allSatisfy({ $0.stringValue != nil }) {
            return array.compactMap(\.stringValue).joined(separator: ", ")
        }
        return value.displayText
    }

    // MARK: - Task phases

    public static func phaseTone(_ phase: String) -> PresentationTone {
        switch phase {
        case "QUEUED", "PREPARING", "RUNNING", "HOLDING", "CORRECTING", "VERIFYING", "AWAITING_ACCEPTANCE":
            return .info
        case "WAITING_DECISION", "STOPPING":
            return .pending
        case "DONE":
            return .success
        case "CANCELLED":
            return .neutral
        case "BLOCKED", "FAILED":
            return .error
        default:
            return .neutral
        }
    }

    // MARK: - Guidance

    public static func guidance(for task: TaskDetail) -> TaskGuidance {
        let pending = pendingApprovals(in: task.approvals)
        if !pending.isEmpty {
            let actionable = pending.filter(\.isExecutable)
            let kinds = uniqueKinds(pending)
            if !actionable.isEmpty {
                return TaskGuidance(
                    tone: .pending,
                    title: "Action needed",
                    message: "Pending \(kinds) approval awaiting your decision."
                )
            }
            return TaskGuidance(
                tone: .warning,
                title: "Pending approval not executable",
                message: "A pending \(kinds) approval cannot be decided right now (task phase, revision or expiry changed). Refresh or wait for the task to reach the required phase."
            )
        }

        switch task.phaseValue {
        case .waitingDecision:
            if let latest = latestDecidedCorrection(in: task.approvals), let choice = latest.choice {
                switch choice {
                case "REPLAN":
                    return TaskGuidance(
                        tone: .info,
                        title: "Replan recorded",
                        message: "The task remains WAITING_DECISION. Revise the goal (P3) to queue a new run."
                    )
                case "REQUEST_REVISION":
                    return TaskGuidance(
                        tone: .info,
                        title: "Revision requested",
                        message: "No command was queued. Revise the goal (P3) to queue a new run."
                    )
                default:
                    break
                }
            }
            if let control = task.latestControlCommand, control.kind == "REQUEST_REPLAN",
               let summary = controlSummary(for: task) {
                return TaskGuidance(
                    tone: summary.tone,
                    title: summary.headline,
                    message: summary.detail ?? "The task remains WAITING_DECISION; revise the goal (P3) to queue a new run."
                )
            }
            return TaskGuidance(
                tone: .info,
                title: "Waiting for decision",
                message: "No pending approval is available. Revise the goal (P3) to queue a new run, or request a replan control."
            )
        case .awaitingAcceptance:
            return TaskGuidance(
                tone: .info,
                title: "Awaiting final acceptance",
                message: "The run is awaiting acceptance. A FINAL approval appears here when a verified bundle is ready."
            )
        case .stopping:
            if let summary = controlSummary(for: task) {
                return TaskGuidance(
                    tone: summary.tone,
                    title: summary.headline,
                    message: summary.detail ?? "The task remains STOPPING until a node APPLIED control receipt confirms cancellation. Retry stop/cancel is available when the latest control is absent or degraded."
                )
            }
            return TaskGuidance(
                tone: .pending,
                title: "Stopping",
                message: "Stop/cancel was requested. The task is NOT cancelled until the node returns an APPLIED control receipt. Retry stop/cancel is available if the latest control is absent or degraded."
            )
        case .cancelled:
            return TaskGuidance(
                tone: .success,
                title: "Cancelled",
                message: "The node confirmed cancellation with an APPLIED control receipt. No further approval actions are available."
            )
        case .done:
            return TaskGuidance(
                tone: .success,
                title: "Done",
                message: "Final acceptance was recorded. No further approval actions are available."
            )
        case .holding:
            return TaskGuidance(
                tone: .info,
                title: "Holding",
                message: "The run is paused for inspection. Revise the goal (P3), request a replan, or wait for a CORRECTION approval."
            )
        case .correcting:
            return TaskGuidance(
                tone: .info,
                title: "Correcting",
                message: "The correction was approved; the node is applying it within the allowed scope."
            )
        case .verifying:
            return TaskGuidance(
                tone: .info,
                title: "Verifying",
                message: "The node submitted evidence; verification is in progress."
            )
        case .running:
            return TaskGuidance(
                tone: .info,
                title: "Running",
                message: "The node is working on the current run. Approvals appear here when action is needed."
            )
        case .preparing:
            return TaskGuidance(
                tone: .info,
                title: "Preparing",
                message: "The node is preparing the run."
            )
        case .queued:
            return TaskGuidance(
                tone: .info,
                title: "Queued",
                message: "A START_RUN command is queued for the node."
            )
        case .blocked:
            return TaskGuidance(
                tone: .error,
                title: "Blocked",
                message: "The task is blocked; no approval actions are available."
            )
        case .failed:
            return TaskGuidance(
                tone: .error,
                title: "Failed",
                message: "The task failed; no approval actions are available."
            )
        case .none:
            return TaskGuidance(
                tone: .neutral,
                title: "Phase \(task.phase)",
                message: "No approval actions are available for this phase."
            )
        }
    }

    private static func latestDecidedCorrection(in approvals: [Approval]) -> Approval? {
        approvals.first { $0.kind == "CORRECTION" && $0.state == "DECIDED" }
    }

    private static func uniqueKinds(_ approvals: [Approval]) -> String {
        var seen = Set<String>()
        var kinds: [String] = []
        for approval in approvals where seen.insert(approval.kind).inserted {
            kinds.append(approval.kind)
        }
        return kinds.joined(separator: "/")
    }

    // MARK: - Latest control

    public static func controlSummary(for task: TaskDetail) -> ControlSummary? {
        guard let control = task.latestControlCommand else { return nil }
        if control.kind == SteerPlanner.kind {
            let info = SteerPlanner.status(for: control)
            return ControlSummary(
                tone: info.tone,
                headline: info.title,
                detail: info.message,
                command: control
            )
        }
        let phase = task.phase
        let kindLabel = controlKindLabel(control.kind)
        let receipt = controlReceiptText(control.nativeReceipt)
        let suffix = receipt.isEmpty ? "" : " (\(receipt))"

        if phase == "STOPPING" {
            if pendingStatuses.contains(control.status) {
                return ControlSummary(
                    tone: .pending,
                    headline: "Stop/cancel pending node confirmation",
                    detail: "Command \(control.commandId) (\(kindLabel)): \(control.status). Task is STOPPING; cancellation is not confirmed yet.",
                    command: control
                )
            }
            if control.status == "APPLIED" {
                return ControlSummary(
                    tone: .pending,
                    headline: "Stop confirmed by node; awaiting task refresh",
                    detail: "Command \(control.commandId) (\(kindLabel)): APPLIED\(suffix). The task is still STOPPING in this snapshot; refresh to confirm CANCELLED.",
                    command: control
                )
            }
            switch control.status {
            case "UNSUPPORTED":
                return ControlSummary(
                    tone: .warning,
                    headline: "Stop unconfirmed (UNSUPPORTED)",
                    detail: "Command \(control.commandId) (\(kindLabel)): UNSUPPORTED\(suffix). Task remains STOPPING; cancellation is not confirmed. Retry stop/cancel is available.",
                    command: control
                )
            case "REJECTED":
                return ControlSummary(
                    tone: .error,
                    headline: "Stop rejected by node",
                    detail: "Command \(control.commandId) (\(kindLabel)): REJECTED\(suffix). Task remains STOPPING; cancellation is not confirmed. Retry stop/cancel is available.",
                    command: control
                )
            case "UNKNOWN":
                return ControlSummary(
                    tone: .warning,
                    headline: "Stop outcome unconfirmed (UNKNOWN)",
                    detail: "Command \(control.commandId) (\(kindLabel)): UNKNOWN\(suffix). Task remains STOPPING; cancellation is not confirmed. Retry stop/cancel is available.",
                    command: control
                )
            case "EXPIRED":
                return ControlSummary(
                    tone: .warning,
                    headline: "Stop command expired",
                    detail: "Command \(control.commandId) (\(kindLabel)): EXPIRED\(suffix). The command expired before node confirmation; the task remains STOPPING and cancellation is not confirmed. Retry stop/cancel is available.",
                    command: control
                )
            default:
                return ControlSummary(
                    tone: .warning,
                    headline: "Stop unconfirmed",
                    detail: "Command \(control.commandId) (\(kindLabel)): \(control.status)\(suffix). Task remains STOPPING; cancellation is not confirmed. Retry stop/cancel is available when the latest control is degraded.",
                    command: control
                )
            }
        }

        if phase == "CANCELLED" {
            if (control.kind == "REQUEST_STOP" || control.kind == "CANCEL_RUN"), control.status == "APPLIED" {
                return ControlSummary(
                    tone: .success,
                    headline: "Cancelled — node confirmed with APPLIED receipt",
                    detail: "Command \(control.commandId) (\(kindLabel)): APPLIED\(suffix). The node confirmed cancellation.",
                    command: control
                )
            }
            return ControlSummary(
                tone: .info,
                headline: "Task is CANCELLED",
                detail: "Latest control command \(control.commandId) (\(kindLabel)): \(control.status)\(suffix).",
                command: control
            )
        }

        if phase == "WAITING_DECISION", control.kind == "REQUEST_REPLAN" {
            if pendingStatuses.contains(control.status) {
                return ControlSummary(
                    tone: .pending,
                    headline: "Replan queued — waiting for node confirmation",
                    detail: "Command \(control.commandId) (Replan): \(control.status). Pending approvals were superseded; the task remains WAITING_DECISION.",
                    command: control
                )
            }
            if control.status == "APPLIED" {
                return ControlSummary(
                    tone: .success,
                    headline: "Replan acknowledged",
                    detail: "Command \(control.commandId) (Replan): APPLIED\(suffix). The task remains WAITING_DECISION; revise the goal (P3) to queue a new run.",
                    command: control
                )
            }
            if degradedStatuses.contains(control.status) {
                return ControlSummary(
                    tone: control.status == "REJECTED" ? .error : .warning,
                    headline: "Replan not confirmed (\(control.status))",
                    detail: "Command \(control.commandId) (Replan): \(control.status)\(suffix). Task remains WAITING_DECISION; revise the goal (P3) or retry Replan.",
                    command: control
                )
            }
            return ControlSummary(
                tone: .info,
                headline: "Replan status \(control.status)",
                detail: "Command \(control.commandId) (Replan): \(control.status)\(suffix). Task remains WAITING_DECISION.",
                command: control
            )
        }

        if pendingStatuses.contains(control.status) {
            return ControlSummary(
                tone: .pending,
                headline: "\(kindLabel) queued",
                detail: "Command \(control.commandId) (\(kindLabel)): \(control.status) — awaiting node confirmation (task phase \(phase)).",
                command: control
            )
        }
        if degradedStatuses.contains(control.status) {
            return ControlSummary(
                tone: control.status == "REJECTED" ? .error : .warning,
                headline: "\(kindLabel): \(control.status)",
                detail: "Command \(control.commandId) (\(kindLabel)): \(control.status)\(suffix) (task phase \(phase)).",
                command: control
            )
        }
        return ControlSummary(
            tone: control.status == "APPLIED" ? .success : .info,
            headline: "\(kindLabel): \(control.status)",
            detail: "Command \(control.commandId) (\(kindLabel)): \(control.status)\(suffix) (task phase \(phase)).",
            command: control
        )
    }

    public static func controlReceiptText(_ receipt: ControlReceipt?) -> String {
        guard let receipt else { return "" }
        var parts: [String] = []
        if let status = receipt.status?.trimmingCharacters(in: .whitespacesAndNewlines), !status.isEmpty {
            parts.append("receipt \(status)")
        }
        if let reason = receipt.reason?.trimmingCharacters(in: .whitespacesAndNewlines), !reason.isEmpty {
            parts.append("reason: \(reason)")
        }
        if let nativeRef = receipt.nativeRef?.trimmingCharacters(in: .whitespacesAndNewlines), !nativeRef.isEmpty {
            parts.append("nativeRef: \(nativeRef)")
        }
        return parts.joined(separator: "; ")
    }

    // MARK: - Task list row text

    public static func taskListPendingText(for item: TaskListItem) -> String {
        guard let pending = item.pendingApprovals else {
            return "Approvals unavailable"
        }
        if pending.isEmpty {
            return "No pending approvals"
        }
        let kinds = uniqueKinds(pending)
        let base: String
        if pending.count == 1 {
            base = "1 pending \(kinds)"
        } else {
            base = "\(pending.count) pending approvals (\(kinds))"
        }
        return item.hasActionableApproval ? "Action needed: \(base)" : base
    }

    // MARK: - Task execution metadata (Q1 additive fields)

    /// Delivery type row text: explicit `code`/`analysis`, or the legacy
    /// default (`code`) when the field is absent/null on older rows.
    public static func deliveryText(_ raw: String?) -> String {
        trimmedOptional(raw) ?? "code (legacy default)"
    }

    /// Workspace mode row text: explicit `auto`/`isolated_copy`/`git_worktree`,
    /// or the legacy default (`auto`) when absent/null.
    public static func workspaceText(_ raw: String?) -> String {
        trimmedOptional(raw) ?? "auto (legacy default)"
    }

    /// Development session row text, or `—` when the task has no session.
    public static func sessionText(_ raw: String?) -> String {
        trimmedOptional(raw) ?? "—"
    }

    private static func trimmedOptional(_ raw: String?) -> String? {
        guard let raw else { return nil }
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }
}
