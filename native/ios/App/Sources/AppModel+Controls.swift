import Foundation
import NodeClientCore

@MainActor
extension AppModel {
    // MARK: - P4 task controls / P3 goal revision

    /// Submit a P4 task control (normal or STOPPING retry) for the loaded task.
    /// Nothing is changed locally until the server accepts; task detail and
    /// list are then re-fetched so `STOPPING` vs `CANCELLED` and retry
    /// availability come from the authoritative projection.
    func sendControl(taskID: String, kind: String, retry: Bool, reason: String? = nil) async {
        guard let service = makeService() else {
            actionError = ActionError(title: "Sign in required", message: "No active session is available.", hint: "Sign in and refresh the task.")
            return
        }
        guard controlInFlight == nil, !goalRevisionInFlight, !takeoverInFlight else { return }
        guard let task = taskDetail, task.taskId == taskID else {
            actionError = ActionError(title: "Task not loaded", message: "Refresh the task before sending a control command.", hint: nil)
            return
        }
        controlInFlight = retry ? "retry:\(kind)" : kind
        controlBanner = nil
        actionError = nil
        decisionBanner = nil
        goalBanner = nil
        steerBanner = nil
        defer { controlInFlight = nil }

        do {
            let outcome = try await service.sendControl(task: task, kind: kind, retry: retry, reason: reason)
            await loadDetail(using: service, taskID: taskID, showLoading: false)
            await loadTasks(using: service, showLoading: false)
            controlBanner = outcome
        } catch let error as ClientError {
            if handleUnauthenticatedIfNeeded(error) { return }
            let failure = TaskControlPlanner.failure(for: error, retry: retry)
            actionError = ActionError(title: failure.title, message: failure.message, hint: failure.hint)
            if failure.shouldRefresh || error.kind == .invalidRequest {
                await loadDetail(using: service, taskID: taskID, showLoading: false)
                await loadTasks(using: service, showLoading: false)
            }
        } catch {
            actionError = ActionError(title: retry ? "Retry not queued" : "Control not queued", message: error.localizedDescription, hint: nil)
        }
    }

    /// Queue one explicit project-apply retry. The command is record-only;
    /// the refreshed Q1 outputApply/latestOutputApplyRetry projections remain
    /// authoritative.
    func retryOutputApply(taskID: String) async {
        guard let service = makeService() else {
            actionError = ActionError(
                title: "Sign in required",
                message: "No active session is available.",
                hint: "Sign in and refresh the task."
            )
            return
        }
        guard !outputApplyRetryInFlight, controlInFlight == nil, !goalRevisionInFlight,
              !takeoverInFlight, !steerInFlight else { return }
        guard let task = taskDetail, task.taskId == taskID else {
            actionError = ActionError(
                title: "Task not loaded",
                message: "Refresh the task before retrying the project apply.",
                hint: nil
            )
            return
        }
        outputApplyRetryInFlight = true
        actionError = nil
        defer { outputApplyRetryInFlight = false }
        do {
            _ = try await service.retryOutputApply(task: task)
            await loadDetail(using: service, taskID: taskID, showLoading: false)
            await loadTasks(using: service, showLoading: false)
        } catch let error as ClientError {
            if handleUnauthenticatedIfNeeded(error) { return }
            actionError = ActionError(
                title: "Apply retry not queued",
                message: error.userFacingMessage,
                hint: error.recoverySuggestion
            )
            let refreshCodes = ["OUTPUT_APPLY_NOT_RETRYABLE", "OUTPUT_APPLY_IN_PROGRESS"]
            if error.kind == .conflict || error.kind == .preconditionFailed || error.kind == .gone ||
                refreshCodes.contains(error.code ?? "") {
                await loadDetail(using: service, taskID: taskID, showLoading: false)
                await loadTasks(using: service, showLoading: false)
            }
        } catch {
            actionError = ActionError(
                title: "Apply retry not queued",
                message: error.localizedDescription,
                hint: nil
            )
        }
    }

    /// Submit a P3 goal revision for the loaded task. On conflict the task and
    /// list are refreshed and the sheet receives the conflict notice; a
    /// successful revision is only shown after the server accepts and the task
    /// detail/list are re-fetched.
    func reviseGoal(
        taskID: String,
        expectedTaskRev: String,
        parentGoalVersion: String,
        goalText: String,
        reason: String
    ) async -> GoalRevisionResult {
        guard let service = makeService() else {
            return .failure(MutationFailure(title: "Goal not revised", message: "Sign in and apply a valid configuration first.", shouldRefresh: false))
        }
        guard !goalRevisionInFlight, controlInFlight == nil, !takeoverInFlight else {
            return .failure(MutationFailure(title: "Goal not revised", message: "Another task action is already in progress. Wait for it to finish, then submit again.", shouldRefresh: false))
        }
        guard let task = taskDetail, task.taskId == taskID else {
            return .failure(MutationFailure(title: "Goal not revised", message: "Load the task before revising its goal.", shouldRefresh: false))
        }
        goalRevisionInFlight = true
        goalBanner = nil
        actionError = nil
        decisionBanner = nil
        controlBanner = nil
        defer { goalRevisionInFlight = false }

        let draft = GoalRevisionDraft(
            taskID: taskID,
            expectedTaskRev: expectedTaskRev,
            parentGoalVersion: parentGoalVersion,
            reason: reason,
            goalText: goalText
        )
        do {
            let outcome = try await service.reviseGoal(task: task, draft: draft)
            await loadDetail(using: service, taskID: taskID, showLoading: false)
            await loadTasks(using: service, showLoading: false)
            goalBanner = outcome
            return .success(outcome)
        } catch let error as ClientError {
            if handleUnauthenticatedIfNeeded(error) {
                return .failure(MutationFailure(title: "Goal not revised", message: error.userFacingMessage, hint: error.recoverySuggestion, code: error.code, shouldRefresh: false))
            }
            let failure = GoalRevisionPlanner.failure(for: error)
            if failure.shouldRefresh || error.kind == .invalidRequest {
                await loadDetail(using: service, taskID: taskID, showLoading: false)
                await loadTasks(using: service, showLoading: false)
            }
            return .failure(failure)
        } catch {
            return .failure(MutationFailure(title: "Goal not revised", message: error.localizedDescription, shouldRefresh: false))
        }
    }

    // MARK: - Soft active-turn steer (P4 STEER_RUN)

    /// Submit a soft active-turn steer for the loaded task. HTTP 202 only
    /// queues the instruction: nothing is marked delivered locally; task
    /// detail/list are re-fetched so the UI shows the node receipt status
    /// (PENDING/DELIVERED/ACCEPTED/APPLIED/REJECTED/UNSUPPORTED/UNKNOWN).
    func sendSteer(taskID: String, instruction: String, reason: String? = nil) async -> SteerResult {
        guard let service = makeService() else {
            let failure = MutationFailure(title: "Steer not sent", message: "Sign in and apply a valid configuration first.")
            steerError = failure
            return .failure(failure)
        }
        guard !steerInFlight, controlInFlight == nil, !goalRevisionInFlight, !takeoverInFlight else {
            let failure = MutationFailure(
                title: "Steer not sent",
                message: "Another task action is already in progress. Wait for it to finish, then try again."
            )
            steerError = failure
            return .failure(failure)
        }
        guard let task = taskDetail, task.taskId == taskID else {
            let failure = MutationFailure(title: "Steer not sent", message: "Load the task before sending a steer instruction.")
            steerError = failure
            return .failure(failure)
        }
        steerInFlight = true
        steerBanner = nil
        steerError = nil
        actionError = nil
        defer { steerInFlight = false }

        do {
            let outcome = try await service.sendSteer(task: task, instruction: instruction, reason: reason)
            await loadDetail(using: service, taskID: taskID, showLoading: false)
            await loadTasks(using: service, showLoading: false)
            steerBanner = outcome
            return .success(outcome)
        } catch let error as ClientError {
            if handleUnauthenticatedIfNeeded(error) {
                let failure = MutationFailure(
                    title: "Steer not sent",
                    message: error.userFacingMessage,
                    hint: error.recoverySuggestion,
                    code: error.code,
                    shouldRefresh: false
                )
                return .failure(failure)
            }
            let failure = SteerPlanner.failure(for: error)
            if failure.shouldRefresh || error.kind == .invalidRequest {
                await loadDetail(using: service, taskID: taskID, showLoading: false)
                await loadTasks(using: service, showLoading: false)
            }
            steerError = failure
            return .failure(failure)
        } catch {
            let failure = MutationFailure(title: "Steer not sent", message: error.localizedDescription, shouldRefresh: false)
            steerError = failure
            return .failure(failure)
        }
    }

    func dismissSteerBanner() {
        steerBanner = nil
    }

    func dismissSteerError() {
        steerError = nil
    }

    // MARK: - Control / goal banner dismissal

    func dismissControlBanner() {
        controlBanner = nil
    }

    func dismissGoalBanner() {
        goalBanner = nil
    }
}
