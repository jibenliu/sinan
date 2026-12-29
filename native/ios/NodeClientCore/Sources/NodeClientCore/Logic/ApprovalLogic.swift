import Foundation

public struct ApprovalChoiceOption: Equatable, Sendable, Identifiable {
    public let choice: String
    public let label: String
    public let detail: String
    public let isDestructive: Bool
    public let isSupported: Bool
    public let confirmationTitle: String?
    public let confirmationMessage: String?

    public var id: String { choice }

    public init(
        choice: String,
        label: String,
        detail: String,
        isDestructive: Bool,
        isSupported: Bool,
        confirmationTitle: String? = nil,
        confirmationMessage: String? = nil
    ) {
        self.choice = choice
        self.label = label
        self.detail = detail
        self.isDestructive = isDestructive
        self.isSupported = isSupported
        self.confirmationTitle = confirmationTitle
        self.confirmationMessage = confirmationMessage
    }
}

/// Server-confirmed decision outcome. Derived only from the A3 response; the
/// UI then reloads the task and never flips an approval/phase optimistically.
public struct DecisionOutcome: Equatable, Sendable {
    public let approvalID: String
    public let choice: String
    public let decisionID: String
    public let taskRev: String
    public let taskPhase: String?
    public let commandID: String?
    public let tone: PresentationTone
    public let title: String
    public let message: String

    public init(
        approvalID: String,
        choice: String,
        decisionID: String,
        taskRev: String,
        taskPhase: String?,
        commandID: String?,
        tone: PresentationTone,
        title: String,
        message: String
    ) {
        self.approvalID = approvalID
        self.choice = choice
        self.decisionID = decisionID
        self.taskRev = taskRev
        self.taskPhase = taskPhase
        self.commandID = commandID
        self.tone = tone
        self.title = title
        self.message = message
    }
}

public enum ApprovalPlanner {
    public static let correctionChoices = ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"]
    public static let finalChoices = ["ACCEPT", "RETURN"]

    /// Choices the client knows how to present with rich semantics for a kind.
    public static func expectedChoices(forKind kind: String) -> [String]? {
        switch kind {
        case "CORRECTION": return correctionChoices
        case "FINAL": return finalChoices
        default: return nil
        }
    }

    /// Build the choice list for the approval's `kind` + server `choices`, in
    /// server order. Unknown or kind-mismatched choices are shown disabled with
    /// an explanation instead of silently disappearing.
    public static func options(for approval: Approval) -> [ApprovalChoiceOption] {
        guard let kind = approval.kindValue else {
            return approval.choices.map { choice in
                ApprovalChoiceOption(
                    choice: choice,
                    label: choice,
                    detail: "Unsupported approval kind '\(approval.kind)'; use the web client.",
                    isDestructive: false,
                    isSupported: false
                )
            }
        }
        let expected = Set(expectedChoices(forKind: kind.rawValue) ?? [])
        return approval.choices.map { choice in
            let supported = expected.contains(choice)
            guard supported, let descriptor = descriptor(kind: kind, choice: choice) else {
                return ApprovalChoiceOption(
                    choice: choice,
                    label: choice,
                    detail: "This choice is not supported by the native client; use the web client.",
                    isDestructive: false,
                    isSupported: false
                )
            }
            return ApprovalChoiceOption(
                choice: choice,
                label: descriptor.label,
                detail: descriptor.detail,
                isDestructive: descriptor.isDestructive,
                isSupported: true,
                confirmationTitle: descriptor.confirmationTitle,
                confirmationMessage: descriptor.confirmationMessage
            )
        }
    }

    /// Validate local preconditions before submitting a decision. Returns
    /// actionable `ClientError`s for stale/not-executable/unknown choices.
    public static func validate(approval: Approval, choice: String) throws {
        guard approval.isPending else {
            throw ClientError(
                kind: .conflict,
                code: "APPROVAL_FINAL",
                message: "Approval \(approval.approvalId) is no longer pending (state: \(approval.state)). Refresh before deciding."
            )
        }
        guard approval.isExecutable else {
            throw ClientError(
                kind: .conflict,
                code: "APPROVAL_NOT_EXECUTABLE",
                message: "Approval \(approval.approvalId) is not executable right now (task phase, revision or expiry changed). Refresh the task."
            )
        }
        guard approval.choices.contains(choice) else {
            throw ClientError(
                kind: .invalidRequest,
                message: "Choice '\(choice)' is not offered for approval \(approval.approvalId)."
            )
        }
        guard let kind = approval.kindValue, expectedChoices(forKind: kind.rawValue)?.contains(choice) == true else {
            throw ClientError(
                kind: .invalidRequest,
                message: "Choice '\(choice)' is not supported for \(approval.kind) approvals by this client."
            )
        }
        guard !approval.boundDigest.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              !approval.taskRev.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              !approval.approvalRev.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        else {
            throw ClientError(
                kind: .invalidRequest,
                message: "Approval \(approval.approvalId) is missing its revision or bound digest; refresh before deciding."
            )
        }
    }

    /// Build the A3 request using the loaded approval snapshot. On stale state
    /// the server rejects with 409/410/412; the UI then refreshes.
    public static func buildRequest(approval: Approval, choice: String, reason: String? = nil) throws -> ApprovalDecisionRequest {
        try validate(approval: approval, choice: choice)
        let trimmedReason = reason?.trimmingCharacters(in: .whitespacesAndNewlines)
        return ApprovalDecisionRequest(
            choice: choice,
            expectedTaskRev: approval.taskRev,
            expectedApprovalRev: approval.approvalRev,
            boundDigest: approval.boundDigest,
            reason: (trimmedReason?.isEmpty ?? true) ? nil : trimmedReason
        )
    }

    public static func idempotencyKey(approval: Approval, choice: String) -> String {
        "nodeclient-decision:\(approval.approvalId):\(choice):\(approval.approvalRev):\(approval.taskRev)"
    }

    /// Map the server's A3 response to a user-facing summary. Never claims an
    /// outcome the server did not return (`CANCELLED` requires a later APPLIED
    /// control receipt; REPLAN/REQUEST_REVISION stay WAITING_DECISION and need
    /// a P3 goal revision).
    public static func outcome(for response: ApprovalDecisionResponse, approval: Approval) -> DecisionOutcome {
        let choice = response.choice ?? approval.choice ?? ""
        let phase = response.taskPhase
        let commandSuffix: String = {
            guard let commandId = response.commandId, !commandId.isEmpty else { return "" }
            return " Command \(commandId) queued."
        }()
        let phaseSuffix: String = {
            guard let phase else { return "" }
            return " Server reports task phase \(phase) at rev \(response.taskRev)."
        }()

        let tone: PresentationTone
        let title: String
        let message: String
        switch choice {
        case "CORRECT":
            tone = .success
            title = "Correction approved"
            message = "The server recorded CORRECT.\(phaseSuffix)\(commandSuffix) The node applies the correction within the allowed scope."
        case "REPLAN":
            tone = .info
            title = "Replan recorded"
            message = "The task remains WAITING_DECISION.\(commandSuffix) Revise the goal (P3) in the web client to queue a new run."
        case "REQUEST_REVISION":
            tone = .info
            title = "Revision requested"
            message = "No command was queued.\(phaseSuffix) Revise the goal (P3) in the web client to queue a new run."
        case "CANCEL":
            if phase == "CANCELLED" {
                tone = .success
                title = "Task cancelled (server-confirmed)"
                message = "The server reports the task is CANCELLED.\(commandSuffix)"
            } else {
                tone = .warning
                title = "Cancel requested"
                message = "The task is not cancelled yet.\(phaseSuffix)\(commandSuffix) CANCELLED appears only after the node returns an APPLIED control receipt."
            }
        case "ACCEPT":
            if phase == "DONE" {
                tone = .success
                title = "Accepted — task DONE"
                message = "Final acceptance was recorded.\(phaseSuffix) The task is done."
            } else {
                tone = .success
                title = "Acceptance recorded"
                message = "The server accepted the decision.\(phaseSuffix)"
            }
        case "RETURN":
            tone = .warning
            title = "Returned for revision"
            message = "The task was returned for modification.\(phaseSuffix)\(commandSuffix)"
        default:
            tone = .info
            title = "Decision recorded"
            message = "The server recorded \(choice).\(phaseSuffix)\(commandSuffix)"
        }

        return DecisionOutcome(
            approvalID: response.approvalId ?? approval.approvalId,
            choice: choice,
            decisionID: response.decisionId,
            taskRev: response.taskRev,
            taskPhase: phase,
            commandID: response.commandId,
            tone: tone,
            title: title,
            message: message
        )
    }

    private struct Descriptor {
        let label: String
        let detail: String
        let isDestructive: Bool
        let confirmationTitle: String?
        let confirmationMessage: String?
    }

    private static func descriptor(kind: ApprovalKind, choice: String) -> Descriptor? {
        switch (kind, choice) {
        case (.correction, "CORRECT"):
            return Descriptor(
                label: "Approve correction",
                detail: "Task moves to CORRECTING and the node applies the correction within the allowed scope.",
                isDestructive: false,
                confirmationTitle: "Approve CORRECT?",
                confirmationMessage: "The task moves to CORRECTING and the node will apply the correction within the allowed scope."
            )
        case (.correction, "REPLAN"):
            return Descriptor(
                label: "Replan",
                detail: "Task stays WAITING_DECISION; pending approvals are superseded and a replan command is queued. Revise the goal (P3) afterwards.",
                isDestructive: false,
                confirmationTitle: "Submit REPLAN?",
                confirmationMessage: "The task stays in WAITING_DECISION, pending approvals are superseded and the node is asked to process a replan command. Revise the goal (P3) afterwards to queue a new run."
            )
        case (.correction, "REQUEST_REVISION"):
            return Descriptor(
                label: "Request revision",
                detail: "No command is queued. The task stays WAITING_DECISION until a goal revision (P3) is submitted in the web client.",
                isDestructive: false,
                confirmationTitle: "Request REQUEST_REVISION?",
                confirmationMessage: "The decision is recorded without a queued command. The task stays in WAITING_DECISION; submit a goal revision (P3) in the web client to queue a new run."
            )
        case (.correction, "CANCEL"):
            return Descriptor(
                label: "Cancel",
                detail: "Task moves to STOPPING. CANCELLED appears only after the node returns an APPLIED control receipt.",
                isDestructive: true,
                confirmationTitle: "Submit CANCEL?",
                confirmationMessage: "The task moves to STOPPING. It is NOT cancelled immediately: CANCELLED appears only after the node confirms with an APPLIED control receipt. If native cancellation is unavailable the node reports UNSUPPORTED and the task remains STOPPING."
            )
        case (.final, "ACCEPT"):
            return Descriptor(
                label: "Accept",
                detail: "Task moves to DONE and the current run closes.",
                isDestructive: false,
                confirmationTitle: "Accept final result?",
                confirmationMessage: "Final acceptance moves the task to DONE and closes the current run. This is a human acceptance decision; it cannot be undone from the app."
            )
        case (.final, "RETURN"):
            return Descriptor(
                label: "Return for revision",
                detail: "Task moves to RUNNING and a RETURN_FOR_REVISION command is queued.",
                isDestructive: true,
                confirmationTitle: "Return for revision?",
                confirmationMessage: "The task moves back to RUNNING and a RETURN_FOR_REVISION command is queued for the node. Describe the required changes in the reason if helpful."
            )
        default:
            return nil
        }
    }
}
