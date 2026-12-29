import Foundation
import NodeClientCore

@MainActor
extension AppModel {
    // MARK: - Task list / detail refresh

    func refreshAll(silent: Bool = false) async {
        guard let service = makeService(), !isRefreshing else { return }
        isRefreshing = true
        defer { isRefreshing = false }
        await loadTasks(using: service, showLoading: !silent && tasks.isEmpty)
        if let taskID = navigationPath.last {
            await loadDetail(using: service, taskID: taskID, showLoading: false)
        }
    }

    func refreshTasks() async {
        guard let service = makeService(), !isRefreshing else { return }
        isRefreshing = true
        defer { isRefreshing = false }
        await loadTasks(using: service, showLoading: tasks.isEmpty)
    }

    func refreshDetail(taskID: String) async {
        guard let service = makeService() else { return }
        await loadDetail(using: service, taskID: taskID, showLoading: false)
    }

    /// Called when the list view appears again (user navigated back). Clears
    /// detail-scoped banners and reloads the detail if still selected.
    func listAppeared() {
        if navigationPath.isEmpty {
            taskDetail = nil
            detailError = nil
            decisionBanner = nil
            actionError = nil
            controlBanner = nil
            goalBanner = nil
            steerBanner = nil
            steerError = nil
            contextManifests = []
            contextManifestsError = nil
            contextManifestsTaskID = nil
            contextManifestsHasMore = false
        }
    }

    func loadTasks(using service: TaskQueryService, showLoading: Bool) async {
        if showLoading { isLoadingTasks = true }
        defer { isLoadingTasks = false }
        do {
            let loaded = try await service.loadTaskList()
            tasks = loaded
            tasksError = nil
            tasksUpdatedAt = Date()
        } catch let error as ClientError {
            if handleUnauthenticatedIfNeeded(error) { return }
            tasksError = error.userFacingMessage + (error.recoverySuggestion.map { " — \($0)" } ?? "")
        } catch {
            tasksError = error.localizedDescription
        }
    }

    func loadTaskDetail(taskID: String) async {
        guard let service = makeService() else { return }
        if taskDetail?.taskId != taskID {
            taskDetail = nil
            detailError = nil
            decisionBanner = nil
            actionError = nil
            controlBanner = nil
            goalBanner = nil
            steerBanner = nil
            steerError = nil
            if trackedTakeover?.taskID != taskID {
                trackedTakeover = nil
            }
            if takeoverErrorTaskID != taskID {
                takeoverError = nil
                takeoverErrorTaskID = nil
            }
            contextManifests = []
            contextManifestsError = nil
            contextManifestsTaskID = nil
            contextManifestsHasMore = false
        }
        await loadDetail(using: service, taskID: taskID, showLoading: true)
    }

    func loadDetail(using service: TaskQueryService, taskID: String, showLoading: Bool) async {
        detailGeneration += 1
        let generation = detailGeneration
        if showLoading || taskDetail?.taskId != taskID {
            isLoadingDetail = true
        }
        defer {
            if generation == detailGeneration {
                isLoadingDetail = false
            }
        }
        do {
            let detail = try await service.loadTaskDetail(taskID: taskID)
            guard generation == detailGeneration else { return }
            if detail.taskId != taskID {
                detailError = "The server returned a different task than requested."
                return
            }
            if taskDetail?.taskId != taskID {
                decisionBanner = nil
                actionError = nil
                controlBanner = nil
                goalBanner = nil
                steerBanner = nil
                steerError = nil
                if trackedTakeover?.taskID != taskID {
                    trackedTakeover = nil
                }
                if takeoverErrorTaskID != taskID {
                    takeoverError = nil
                    takeoverErrorTaskID = nil
                }
                contextManifests = []
                contextManifestsError = nil
                contextManifestsTaskID = taskID
            }
            taskDetail = detail
            detailError = nil
            detailUpdatedAt = Date()
            // A newer control command supersedes a pending steer banner; once
            // Q1 reflects the steer command (or a hard control), the status
            // card is authoritative.
            if let banner = steerBanner,
               let latest = detail.latestControlCommand,
               latest.commandId != banner.accepted.commandId {
                steerBanner = nil
            }
            // Takeover tracking: clear once Q1 shows the new run/handoff, a
            // FAILED+BLOCKED terminal phase, or the matching cross-node
            // latestTakeover row (authoritative progress takes over).
            if let tracker = trackedTakeover, tracker.taskID == detail.taskId {
                if tracker.isSatisfied(by: detail) {
                    trackedTakeover = nil
                }
            }
            // Fetch the project node directory when takeover is available or Q1
            // carries cross-node progress; no-op once loaded for this project.
            let takeoverAvailability = TakeoverPlanner.availability(for: detail)
            if takeoverAvailability.safePhase || takeoverAvailability.hasLatestTakeover {
                let project = detail.projectId.isEmpty ? (activeConfiguration?.projectID ?? "") : detail.projectId
                if !project.isEmpty,
                   takeoverNodesProjectID != project
                    || (takeoverNodesUpdatedAt == nil && takeoverNodesError == nil) {
                    Task { [weak self] in
                        await self?.ensureTakeoverNodes(projectID: project)
                    }
                }
            }
            await loadContextManifests(using: service, taskID: taskID, showLoading: contextManifests.isEmpty)
        } catch let error as ClientError {
            guard generation == detailGeneration else { return }
            if handleUnauthenticatedIfNeeded(error) { return }
            detailError = error.userFacingMessage + (error.recoverySuggestion.map { " — \($0)" } ?? "")
            if taskDetail?.taskId != taskID {
                taskDetail = nil
            }
        } catch {
            guard generation == detailGeneration else { return }
            detailError = error.localizedDescription
        }
    }

    // MARK: - Create / decide / nodes

    func createTask(_ draft: TaskCreateDraft) async -> CreateResult {
        guard let service = makeService() else {
            return .failure(message: "Sign in and apply a valid configuration before creating a task.", goalIssues: [], code: nil)
        }
        guard !isCreating else {
            return .failure(message: "A task creation is already in progress.", goalIssues: [], code: nil)
        }
        isCreating = true
        defer { isCreating = false }
        do {
            let created = try await service.createTask(draft)
            let sessionText = created.accepted.developmentSession.map { ", session \($0)" } ?? ""
            notice = Notice(
                tone: .success,
                title: "Task created",
                message: "Created \(created.accepted.taskId) (command \(created.accepted.commandId), phase \(created.accepted.phase)\(sessionText))."
            )
            navigationPath = [created.accepted.taskId]
            await refreshAll(silent: false)
            return .success(created)
        } catch let error as GoalParseError {
            let issues: [String]
            if case .validation(let list) = error {
                issues = list
            } else {
                issues = [error.localizedDescription]
            }
            return .failure(message: error.localizedDescription, goalIssues: issues, code: nil)
        } catch let error as ClientError {
            if handleUnauthenticatedIfNeeded(error) {
                return .failure(message: error.userFacingMessage, goalIssues: [], code: error.code)
            }
            let hint = error.recoverySuggestion.map { " \($0)" } ?? ""
            return .failure(message: error.userFacingMessage + hint, goalIssues: [], code: error.code)
        } catch {
            return .failure(message: error.localizedDescription, goalIssues: [], code: nil)
        }
    }

    /// Submit an A3 decision for the loaded approval snapshot. Disables other
    /// decisions during the request, shows only server-confirmed outcomes and
    /// refreshes the authoritative task/list afterwards.
    func decide(approval: Approval, choice: String, reason: String?) async {
        guard let service = makeService() else {
            actionError = ActionError(title: "Sign in required", message: "No active session is available.", hint: "Sign in and refresh the task.")
            return
        }
        guard decisionInFlight == nil else { return }
        guard !takeoverInFlight else {
            actionError = ActionError(title: "Decision not submitted", message: "A takeover request is in progress. Wait for it to finish, then decide again.", hint: nil)
            return
        }
        decisionInFlight = "\(approval.approvalId):\(choice)"
        decisionBanner = nil
        actionError = nil
        controlBanner = nil
        goalBanner = nil
        defer { decisionInFlight = nil }

        do {
            let outcome = try await service.decide(approval: approval, choice: choice, reason: reason)
            if let taskID = approval.taskId ?? navigationPath.last {
                await loadDetail(using: service, taskID: taskID, showLoading: false)
            }
            await loadTasks(using: service, showLoading: false)
            decisionBanner = outcome
        } catch let error as ClientError {
            if handleUnauthenticatedIfNeeded(error) { return }
            actionError = ActionError(
                title: "Decision not recorded",
                message: error.userFacingMessage,
                hint: error.recoverySuggestion
            )
            if error.isStaleConflict, let taskID = approval.taskId ?? navigationPath.last {
                await loadDetail(using: service, taskID: taskID, showLoading: false)
                await loadTasks(using: service, showLoading: false)
            }
        } catch {
            actionError = ActionError(title: "Decision not recorded", message: error.localizedDescription, hint: nil)
        }
    }
}
