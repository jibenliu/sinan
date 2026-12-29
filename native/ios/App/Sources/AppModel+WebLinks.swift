import Foundation
import NodeClientCore

@MainActor
extension AppModel {
    // MARK: - Misc

    func openWebClient() {
        guard let url = activeConfiguration?.baseURL.url ?? (try? BaseURL.parse(configuration.baseURL).url) else {
            notice = Notice(tone: .error, title: "Invalid web URL", message: "Fix the base URL in Settings first.")
            return
        }
        Platform.openURL(url)
    }

    /// Open the web console on the current task's Evidence & SOP tab
    /// (`?project=<projectId>&task=<taskId>&tab=evidence`). Full Q9/Q10/Q13
    /// evidence views, outputs/landing and the scenario-pack wizard remain
    /// web-only; this hands the current task identity to the console instead
    /// of re-implementing those views natively. The generic Open Web Client
    /// root link is kept unchanged.
    func openTaskWebClient(taskID: String, projectID: String? = nil, tab: TaskWebTab = .evidence) {
        guard let baseURL = activeConfiguration?.baseURL ?? (try? BaseURL.parse(configuration.baseURL)) else {
            notice = Notice(tone: .error, title: "Invalid web URL", message: "Fix the base URL in Settings first.")
            return
        }
        let explicitProject = projectID?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let detailProject = taskDetail?.taskId == taskID
            ? (taskDetail?.projectId ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            : ""
        let configuredProject = configuration.projectID.trimmingCharacters(in: .whitespacesAndNewlines)
        let project = [explicitProject, detailProject, configuredProject]
            .first { !$0.isEmpty } ?? ""
        guard let url = TaskWebLinkBuilder.taskURL(
            baseURL: baseURL,
            projectID: project,
            taskID: taskID,
            tab: tab
        ) else {
            notice = Notice(
                tone: .error,
                title: "Invalid web link",
                message: "The task or project id cannot be used in a web link."
            )
            return
        }
        Platform.openURL(url)
    }

    func dismissNotice() {
        notice = nil
    }

    func dismissActionError() {
        actionError = nil
    }

    func dismissDecisionBanner() {
        decisionBanner = nil
    }
}
