import Foundation

/// A worker's export report is independent of approval and repository merge state.
public struct TaskOutputReceipt: Codable, Equatable, Sendable {
    let taskId: String
    let projectId: String
    let runId: String
    let nodeId: String
    let recordedAt: String
    let status: String
    let reasonCode: String
    let directoryName: String?
    let manifestDigest: String?
    let baselineDigest: String?
    let markerDigest: String?
    let fileCount: Int?
    let deletedCount: Int?
    let appliedToSource: Bool?
}

extension TaskPresentation {
    public static func outputGuidance(for task: TaskDetail) -> TaskGuidance? {
        guard task.phaseValue == .done else { return nil }
        let unknown = TaskGuidance(
            tone: .info, title: "Export unconfirmed",
            message: "No matching worker receipt yet. Refresh or check the task in Web."
        )
        guard let r = task.outputReceipt, !r.taskId.isEmpty, !r.projectId.isEmpty,
              !r.runId.isEmpty, !r.nodeId.isEmpty,
              r.taskId == task.taskId, r.projectId == task.projectId,
              r.runId == task.currentRunId, r.nodeId == task.currentRunNodeId,
              TimestampParser.parse(r.recordedAt) != nil else { return unknown }
        func digest(_ s: String?) -> Bool {
            s?.wholeMatch(of: /sha256:[a-f0-9]{64}/) != nil
        }
        let snapshot = digest(r.manifestDigest) && digest(r.baselineDigest)
        switch (r.status, r.reasonCode) {
        case ("EXPORTED", "EXPORTED"):
            guard r.appliedToSource != false else { return unknown }
            guard r.directoryName == task.taskId,
                  task.taskId.wholeMatch(of: /[A-Za-z0-9][A-Za-z0-9._-]{0,127}/) != nil,
                  snapshot, digest(r.markerDigest), r.manifestDigest != r.baselineDigest,
                  let files = r.fileCount, (0...2048).contains(files),
                  let deleted = r.deletedCount, (0...1_000_000).contains(deleted),
                  files + deleted > 0 else { return unknown }
            return TaskGuidance(
                tone: .success, title: "Worker exported changes",
                message: "\(files) files exported, \(deleted) deletions recorded." +
                    (r.appliedToSource == true ? " Accepted files were also applied to the project directory." : "") +
                    " Verify the output in Web. Merge status is separate."
            )
        case ("SKIPPED", "NO_CHANGES"):
            guard snapshot, r.manifestDigest == r.baselineDigest,
                  r.fileCount == 0, r.deletedCount == 0 else { return unknown }
            return TaskGuidance(tone: .info, title: "No changes to export", message: "The workspace matched its baseline.")
        case ("SKIPPED", _):
            let reasons = [
                "NOT_CONFIGURED": "The worker has no output directory configured.",
                "WORKSPACE_MISSING": "The workspace was unavailable.",
                "QUARANTINED": "The workspace is quarantined."
            ]
            guard let reason = reasons[r.reasonCode] else { return unknown }
            return TaskGuidance(tone: .warning, title: "Export skipped", message: reason)
        case ("FAILED", _):
            let reasons = [
                "PERMISSION_DENIED": "The worker lacked permission to write the output.",
                "SNAPSHOT_MISMATCH": "The workspace no longer matched the accepted snapshot.",
                "OUTPUT_INVALID": "The worker could not validate the output.",
                "EXPORT_FAILED": "Check the worker log for details.",
                "APPLY_CONFLICT": "The project changed after the task started, so the accepted files were not applied.",
                "APPLY_FAILED": "The worker could not apply the accepted files to the project."
            ]
            guard let reason = reasons[r.reasonCode] else { return unknown }
            return TaskGuidance(tone: .error, title: "Export failed", message: reason)
        default: return unknown
        }
    }
}
