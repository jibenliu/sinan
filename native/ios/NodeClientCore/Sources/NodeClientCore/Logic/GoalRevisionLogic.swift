import Foundation

/// Editable P3 form state. Prefills the current task revision, current goal
/// version and current goal; the user supplies a required reason.
public struct GoalRevisionDraft: Equatable, Sendable {
    public var taskID: String
    public var expectedTaskRev: String
    public var parentGoalVersion: String
    public var reason: String
    public var goalText: String

    public init(
        taskID: String,
        expectedTaskRev: String,
        parentGoalVersion: String,
        reason: String = "",
        goalText: String
    ) {
        self.taskID = taskID
        self.expectedTaskRev = expectedTaskRev
        self.parentGoalVersion = parentGoalVersion
        self.reason = reason
        self.goalText = goalText
    }

    /// Prefill from the loaded task snapshot. Uses the task's current goal
    /// (pretty-printed) or the sample goal when the detail did not include one.
    public init(task: TaskDetail) {
        self.taskID = task.taskId
        self.expectedTaskRev = task.rev
        self.parentGoalVersion = task.goalVersion
        self.reason = ""
        self.goalText = task.goal.map(GoalText.prettyJSON) ?? GoalText.prettyJSON(GoalText.sample())
    }
}

public struct GoalRevisionPreparation: Equatable, Sendable {
    public let taskID: String
    public let request: GoalRevisionRequest
    public let idempotencyKey: String
    public let goal: Goal

    public init(
        taskID: String,
        request: GoalRevisionRequest,
        idempotencyKey: String,
        goal: Goal
    ) {
        self.taskID = taskID
        self.request = request
        self.idempotencyKey = idempotencyKey
        self.goal = goal
    }
}

public struct GoalRevisionOutcome: Equatable, Sendable {
    public let tone: PresentationTone
    public let title: String
    public let message: String
    public let accepted: GoalRevisionAccepted
    public let previousGoalVersion: String?

    public init(
        tone: PresentationTone,
        title: String,
        message: String,
        accepted: GoalRevisionAccepted,
        previousGoalVersion: String?
    ) {
        self.tone = tone
        self.title = title
        self.message = message
        self.accepted = accepted
        self.previousGoalVersion = previousGoalVersion
    }
}

/// Pure planning, validation, idempotency and failure mapping for P3 goal
/// revision. Mirrors the web client's semantics:
/// - only `HOLDING` / `WAITING_DECISION` tasks are eligible;
/// - `expectedTaskRev` / `parentGoalVersion` are sent to the server, which
///   rejects stale snapshots with `REV_CONFLICT` / `GOAL_VERSION_CONFLICT`;
/// - a successful revision supersedes pending approvals, expires in-flight
///   commands, raises `goalVersion`, and queues `START_RUN` for the next run;
/// - nothing is marked revised locally until the server accepts and the task
///   is refreshed.
public enum GoalRevisionPlanner {
    public static let revisionPhases: Set<String> = ["HOLDING", "WAITING_DECISION"]

    public static func canRevise(task: TaskDetail) -> Bool {
        revisionPhases.contains(task.phase)
    }

    public static func draft(from task: TaskDetail) -> GoalRevisionDraft {
        GoalRevisionDraft(task: task)
    }

    /// All form-level issues. Phase is checked against the loaded task; stale
    /// revision/goal-version values are *not* rejected locally so the server
    /// returns explicit `REV_CONFLICT` / `GOAL_VERSION_CONFLICT` conflicts that
    /// the UI can surface as conflict notices before refreshing.
    public static func validate(task: TaskDetail, draft: GoalRevisionDraft) -> [String] {
        var issues: [String] = []

        if !canRevise(task: task) {
            issues.append("Goal revision requires HOLDING or WAITING_DECISION (current phase \(task.phase)). Refresh the task.")
        }
        let draftTaskID = MutationSupport.trimmed(draft.taskID)
        if !draftTaskID.isEmpty && draftTaskID != task.taskId {
            issues.append("Draft task id does not match the loaded task.")
        }
        if MutationSupport.trimmed(draft.expectedTaskRev).isEmpty {
            issues.append("Expected task rev must be a non-negative integer.")
        } else if !MutationSupport.isNonNegativeInteger(draft.expectedTaskRev) {
            issues.append("Expected task rev must be a non-negative integer.")
        }
        if MutationSupport.trimmed(draft.parentGoalVersion).isEmpty {
            issues.append("Parent goal version is required.")
        } else if MutationSupport.containsControlCharacters(draft.parentGoalVersion) {
            issues.append("Parent goal version must not contain control characters.")
        }
        if MutationSupport.trimmed(draft.reason).isEmpty {
            issues.append("A reason is required to revise the goal.")
        } else if MutationSupport.containsControlCharacters(draft.reason, allowNewlines: true) {
            issues.append("Reason must not contain control characters.")
        }

        if MutationSupport.trimmed(draft.goalText).isEmpty {
            issues.append("Goal JSON must not be empty.")
        } else {
            do {
                _ = try GoalText.parse(draft.goalText)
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

    /// Build the validated P3 request and deterministic idempotency key.
    public static func prepare(task: TaskDetail, draft: GoalRevisionDraft) throws -> GoalRevisionPreparation {
        let issues = validate(task: task, draft: draft)
        guard issues.isEmpty else {
            throw ClientError(kind: .invalidRequest, message: issues.joined(separator: " "))
        }
        let goal = try GoalText.parse(draft.goalText)
        let expectedTaskRev = MutationSupport.trimmed(draft.expectedTaskRev)
        let parentGoalVersion = MutationSupport.trimmed(draft.parentGoalVersion)
        let reason = MutationSupport.trimmed(draft.reason)
        let request = GoalRevisionRequest(
            expectedTaskRev: expectedTaskRev,
            parentGoalVersion: parentGoalVersion,
            goal: goal,
            reason: reason
        )
        return GoalRevisionPreparation(
            taskID: task.taskId,
            request: request,
            idempotencyKey: idempotencyKey(taskID: task.taskId, request: request),
            goal: goal
        )
    }

    /// Deterministic key for an identical P3 payload: retrying the same
    /// snapshot/goal/reason replays safely; any payload change produces a new
    /// key, and reusing a key with a changed payload yields `KEY_REUSED`.
    public static func idempotencyKey(taskID: String, request: GoalRevisionRequest) -> String {
        struct Payload: Encodable {
            let expectedTaskRev: String
            let parentGoalVersion: String
            let reason: String
            let goal: Goal
        }
        let payload = Payload(
            expectedTaskRev: request.expectedTaskRev,
            parentGoalVersion: request.parentGoalVersion,
            reason: request.reason,
            goal: request.goal
        )
        let digest = MutationSupport.fnv1a64Hex(MutationSupport.canonicalJSON(payload))
        return "nodeclient-goal:\(taskID):\(request.expectedTaskRev):\(request.parentGoalVersion):\(digest)"
    }

    /// Server-confirmed outcome. The new goal version is accepted and a
    /// `START_RUN` command is queued; the task is QUEUED until the node claims
    /// it (which creates the new run/epoch). The caller must refresh detail
    /// and list afterwards.
    public static func outcome(for accepted: GoalRevisionAccepted, taskID: String) -> GoalRevisionOutcome {
        let previous = accepted.previousGoalVersion ?? "?"
        let message: String
        if accepted.phase == "QUEUED" {
            message = "Task rev \(accepted.taskRev), phase QUEUED: START_RUN command \(accepted.commandId) queued. Previous goal v\(previous); pending approvals were superseded and in-flight commands expired. The node will start a new run at goal v\(accepted.goalVersion)."
        } else {
            message = "Task rev \(accepted.taskRev), phase \(accepted.phase): START_RUN command \(accepted.commandId) queued for goal v\(accepted.goalVersion) (previous v\(previous)). Refresh to follow the new run."
        }
        return GoalRevisionOutcome(
            tone: .success,
            title: "Goal revised to v\(accepted.goalVersion)",
            message: message,
            accepted: accepted,
            previousGoalVersion: accepted.previousGoalVersion
        )
    }

    /// Map P3/server errors to explicit conflict notices. `REV_CONFLICT`,
    /// `GOAL_VERSION_CONFLICT`, `INVALID_TASK_STATE` and `KEY_REUSED` request a
    /// refresh; `FORBIDDEN` does not.
    public static func failure(for error: ClientError) -> MutationFailure {
        let code = error.code ?? ""
        let title = "Goal not revised"
        switch code {
        case "REV_CONFLICT":
            return MutationFailure(
                title: title,
                message: "Conflict (REV_CONFLICT): the task revision changed. The task has been refreshed; review the current revision and submit again.",
                hint: nil,
                code: code,
                shouldRefresh: true
            )
        case "GOAL_VERSION_CONFLICT":
            return MutationFailure(
                title: title,
                message: "Conflict (GOAL_VERSION_CONFLICT): the parent goal version is not the current version. The task has been refreshed; review the current goal and submit again.",
                hint: nil,
                code: code,
                shouldRefresh: true
            )
        case "INVALID_TASK_STATE":
            return MutationFailure(
                title: title,
                message: "Goal revision is not allowed in the current task state (INVALID_TASK_STATE). The task has been refreshed; revision requires HOLDING or WAITING_DECISION.",
                hint: nil,
                code: code,
                shouldRefresh: true
            )
        case "KEY_REUSED":
            return MutationFailure(
                title: title,
                message: "Conflict (KEY_REUSED): the idempotency key was reused with a different payload. The task has been refreshed; review and submit again.",
                hint: nil,
                code: code,
                shouldRefresh: true
            )
        case "FORBIDDEN":
            return MutationFailure(
                title: title,
                message: "Not authorized to revise this task's goal (FORBIDDEN): \(error.message)",
                hint: error.recoverySuggestion,
                code: code,
                shouldRefresh: false
            )
        case "RUN_NOT_FOUND", "NO_NODE_TARGET":
            return MutationFailure(
                title: title,
                message: error.userFacingMessage,
                hint: "The task has been refreshed; check the current phase and execution node.",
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
}
