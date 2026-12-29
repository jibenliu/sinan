import Foundation

public struct OutputApplyGuidance: Equatable, Sendable {
    public let tone: PresentationTone
    public let title: String
    public let message: String
    public let retryAvailable: Bool

    public init(tone: PresentationTone, title: String, message: String, retryAvailable: Bool) {
        self.tone = tone
        self.title = title
        self.message = message
        self.retryAvailable = retryAvailable
    }
}

public struct OutputApplyRetryPlan: Equatable, Sendable {
    public let request: TaskControlRequest
    public let idempotencyKey: String
}

private struct ParsedOutputApply {
    let taskID: String
    let projectID: String
    let runID: String
    let nodeID: String
    let attempt: Int
    let status: String
    let reasonCode: String
    let conflictCount: Int
    let conflictPaths: [String]
}

private struct ParsedOutputApplyRetry {
    let commandID: String
    let status: String
    let runID: String
}

/// Presentation, validation and retry planning for Q1's separate project-apply
/// projection. The immutable mirror receipt remains independent.
public enum OutputApplyPresentation {
    private static let inFlightStatuses: Set<String> = ["PENDING", "DELIVERED", "ACCEPTED"]
    private static let retryStatuses = inFlightStatuses.union(["APPLIED", "REJECTED", "UNKNOWN", "UNSUPPORTED", "EXPIRED"])

    private static func text(_ object: [String: JSONValue], _ key: String) -> String? {
        object[key]?.stringValue
    }

    private static func integer(_ object: [String: JSONValue], _ key: String) -> Int? {
        guard case .number(let value)? = object[key], value.rounded() == value,
              let integer = Int(exactly: value) else { return nil }
        return integer
    }

    private static func safeRelativePath(_ value: String) -> Bool {
        guard !value.isEmpty, value.count <= 200, value == value.trimmingCharacters(in: .whitespacesAndNewlines),
              !value.hasPrefix("/"), !value.contains("\\"),
              !value.unicodeScalars.contains(where: { $0.value < 0x20 || $0.value == 0x7F }) else { return false }
        return value.split(separator: "/", omittingEmptySubsequences: false)
            .allSatisfy { !$0.isEmpty && $0 != "." && $0 != ".." }
    }

    private static func parse(_ task: TaskDetail) -> ParsedOutputApply? {
        guard let object = task.outputApply?.objectValue,
              let taskID = text(object, "taskId"), let projectID = text(object, "projectId"),
              let runID = text(object, "runId"), let nodeID = text(object, "nodeId"),
              let recordedAt = text(object, "recordedAt"),
              taskID == task.taskId, projectID == task.projectId,
              runID == task.currentRunId, nodeID == task.currentRunNodeId,
              !task.taskId.isEmpty, !task.projectId.isEmpty,
              !(task.currentRunId ?? "").isEmpty, !(task.currentRunNodeId ?? "").isEmpty,
              TimestampParser.parse(recordedAt) != nil,
              let attempt = integer(object, "attempt"), (0...10_000).contains(attempt),
              let count = integer(object, "conflictCount"), (0...1_000_000).contains(count),
              let rawPaths = object["conflictPaths"]?.arrayValue, rawPaths.count <= 20 else { return nil }
        var paths: [String] = []
        for raw in rawPaths {
            guard let path = raw.stringValue, safeRelativePath(path), !paths.contains(path) else { return nil }
            paths.append(path)
        }
        guard let status = text(object, "status"), let reason = text(object, "reasonCode") else { return nil }
        let applied = (status == "APPLIED" && reason == "APPLIED") ||
            (status == "SKIPPED" && reason == "NO_CHANGES")
        let conflict = status == "FAILED" && reason == "APPLY_CONFLICT"
        let failed = status == "FAILED" && reason == "APPLY_FAILED"
        guard applied || conflict || failed else { return nil }
        if conflict {
            guard count >= 1, !paths.isEmpty, paths.count <= count else { return nil }
        } else if count != 0 || !paths.isEmpty {
            return nil
        }
        return ParsedOutputApply(
            taskID: taskID, projectID: projectID, runID: runID, nodeID: nodeID,
            attempt: attempt, status: status, reasonCode: reason,
            conflictCount: count, conflictPaths: paths
        )
    }

    private static func parseRetry(_ task: TaskDetail) -> ParsedOutputApplyRetry? {
        guard let object = task.latestOutputApplyRetry?.objectValue,
              let commandID = text(object, "commandId"), !commandID.isEmpty,
              let status = text(object, "status"), retryStatuses.contains(status),
              let kind = text(object, "kind"), kind == "RETRY_OUTPUT_APPLY",
              let runID = text(object, "runId"), runID == task.currentRunId,
              let target = text(object, "targetNodeId"), target == task.currentRunNodeId,
              let phase = text(object, "expectedPhase"), phase == "DONE" else { return nil }
        return ParsedOutputApplyRetry(commandID: commandID, status: status, runID: runID)
    }

    public static func guidance(for task: TaskDetail) -> OutputApplyGuidance? {
        guard task.phase == "DONE", let apply = parse(task) else { return nil }
        let retry = parseRetry(task)
        let busy = retry.map { inFlightStatuses.contains($0.status) } ?? false
        if apply.status == "APPLIED" {
            return OutputApplyGuidance(
                tone: .success, title: "Accepted files applied",
                message: "The worker applied the accepted result to the project directory.",
                retryAvailable: false
            )
        }
        if apply.status == "SKIPPED" {
            return OutputApplyGuidance(
                tone: .info, title: "No project changes to apply",
                message: "The accepted files already match the project baseline.",
                retryAvailable: false
            )
        }
        let title = apply.reasonCode == "APPLY_CONFLICT" ? "Project apply conflict" : "Project apply failed"
        var detail: String
        if apply.reasonCode == "APPLY_CONFLICT" {
            detail = "Conflicting project paths: \(apply.conflictPaths.joined(separator: ", "))."
            if apply.conflictCount > apply.conflictPaths.count {
                detail += " ... and \(apply.conflictCount - apply.conflictPaths.count) more conflict(s) not listed."
            }
        } else {
            detail = "Could not apply the accepted files to the project. Check project permissions, links and the worker log."
        }
        var retryNote = ""
        if busy, let retry {
            retryNote = " Retry command \(retry.commandID) is \(retry.status); wait for the worker."
        } else if retry?.status == "REJECTED" {
            retryNote = " The last retry was rejected. Resolve the conflict and retry again."
        } else if retry?.status == "APPLIED" {
            retryNote = " The worker reports the retry applied; refresh to confirm the project state."
        }
        return OutputApplyGuidance(
            tone: .error, title: title,
            message: "\(detail) The accepted output mirror is preserved.\(retryNote)",
            retryAvailable: !busy
        )
    }

    public static func isFailed(_ task: TaskDetail) -> Bool {
        parse(task)?.status == "FAILED"
    }

    static func retryContext(_ task: TaskDetail) -> (runID: String, previousCommandID: String)? {
        guard let apply = parse(task) else { return nil }
        return (apply.runID, parseRetry(task)?.commandID ?? "initial")
    }

    static func retryInFlight(_ task: TaskDetail) -> Bool {
        guard let retry = parseRetry(task) else { return false }
        return inFlightStatuses.contains(retry.status)
    }
}

public enum OutputApplyRetryPlanner {
    public static func prepare(task: TaskDetail) throws -> OutputApplyRetryPlan {
        guard OutputApplyPresentation.guidance(for: task) != nil else {
            throw ClientError(kind: .invalidRequest, message: "No validated project-apply state is available. Refresh the task and retry.")
        }
        guard OutputApplyPresentation.isFailed(task) else {
            throw ClientError(kind: .invalidRequest, message: "The current accepted run has no failed project apply to retry.")
        }
        guard task.phase == "DONE" else {
            throw ClientError(kind: .invalidRequest, message: "Project apply retry requires the task to be DONE.")
        }
        guard let runID = task.currentRunId?.trimmingCharacters(in: .whitespacesAndNewlines), !runID.isEmpty,
              let epoch = task.currentRunEpoch?.trimmingCharacters(in: .whitespacesAndNewlines), !epoch.isEmpty,
              let nodeID = task.currentRunNodeId?.trimmingCharacters(in: .whitespacesAndNewlines), !nodeID.isEmpty else {
            throw ClientError(kind: .invalidRequest, message: "The accepted run, epoch or node is not known yet. Refresh the task and retry.")
        }
        guard let context = OutputApplyPresentation.retryContext(task) else {
            throw ClientError(kind: .invalidRequest, message: "No validated project-apply state is available. Refresh the task and retry.")
        }
        guard !OutputApplyPresentation.retryInFlight(task) else {
            throw ClientError(kind: .invalidRequest, message: "A project apply retry is already in flight. Wait for the worker and refresh the task.")
        }
        let request = TaskControlRequest(
            expectedTaskRev: task.rev,
            runId: runID,
            epoch: epoch,
            kind: "RETRY_OUTPUT_APPLY",
            reason: "native client: retry project apply"
        )
        return OutputApplyRetryPlan(
            request: request,
            idempotencyKey: "nodeclient-output-apply-retry:\(task.taskId):\(runID):\(context.previousCommandID)"
        )
    }
}
