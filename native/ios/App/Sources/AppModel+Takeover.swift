import Foundation
import NodeClientCore

@MainActor
extension AppModel {
    // MARK: - P6 run takeover (same-node fork / cross-node bundle relay)

    /// Submit an explicit takeover for the loaded task. Requires an explicit
    /// confirmation flag and reason; `targetNodeID` selects cross-node takeover
    /// (the body includes `targetNodeId` and the idempotency key includes the
    /// target) while nil keeps the same-node fork path. HTTP 202 only queues a
    /// START_RUN (same-node) or EXPORT_WORKSPACE (cross-node); nothing is marked
    /// complete locally. Detail/list are refreshed and the project node
    /// directory is refreshed on TARGET_NODE_UNAVAILABLE.
    func submitTakeover(
        taskID: String,
        reason: String,
        confirmed: Bool,
        targetNodeID: String? = nil,
        targetNode: TakeoverTargetNode? = nil
    ) async -> TakeoverResult {
        guard let service = makeService() else {
            let failure = MutationFailure(title: "Takeover not queued", message: "Sign in and apply a valid configuration first.")
            takeoverError = failure
            takeoverErrorTaskID = taskID
            return .failure(failure)
        }
        guard !takeoverInFlight, controlInFlight == nil, !steerInFlight, !goalRevisionInFlight, decisionInFlight == nil, !isCreating else {
            let failure = MutationFailure(
                title: "Takeover not queued",
                message: "Another task action is already in progress. Wait for it to finish, then try again."
            )
            takeoverError = failure
            takeoverErrorTaskID = taskID
            return .failure(failure)
        }
        guard let task = taskDetail, task.taskId == taskID else {
            let failure = MutationFailure(title: "Takeover not queued", message: "Load the task before starting a takeover.")
            takeoverError = failure
            takeoverErrorTaskID = taskID
            return .failure(failure)
        }
        let taskProjectID = task.projectId.isEmpty ? (activeConfiguration?.projectID ?? "") : task.projectId
        let epoch = TaskControlPlanner.runEpoch(for: task) ?? ""
        takeoverInFlight = true
        takeoverError = nil
        takeoverErrorTaskID = nil
        actionError = nil
        defer { takeoverInFlight = false }

        do {
            let outcome = try await service.sendTakeover(
                task: task,
                reason: reason,
                confirmed: confirmed,
                targetNodeID: targetNodeID,
                targetNode: targetNode
            )
            await loadDetail(using: service, taskID: taskID, showLoading: false)
            await loadTasks(using: service, showLoading: false)
            let tracker = TakeoverTracker(outcome: outcome, fromEpoch: epoch)
            if let refreshed = taskDetail, refreshed.taskId == taskID, tracker.isSatisfied(by: refreshed) {
                trackedTakeover = nil
            } else {
                trackedTakeover = tracker
            }
            // Ensure the node directory is loaded/refreshable for a new safe
            // phase after a cross-node takeover completes.
            if outcome.isCrossNode || targetNodeID != nil {
                await loadTakeoverNodes(projectID: taskProjectID, force: false)
            }
            return .success(outcome)
        } catch let error as ClientError {
            if handleUnauthenticatedIfNeeded(error) {
                let failure = MutationFailure(
                    title: "Takeover not queued",
                    message: error.userFacingMessage,
                    hint: error.recoverySuggestion,
                    code: error.code,
                    shouldRefresh: false
                )
                return .failure(failure)
            }
            let failure = TakeoverPlanner.failure(for: error)
            if failure.shouldRefresh || error.kind == .invalidRequest {
                await loadDetail(using: service, taskID: taskID, showLoading: false)
                await loadTasks(using: service, showLoading: false)
            }
            if error.code == "TARGET_NODE_UNAVAILABLE" {
                await loadTakeoverNodes(projectID: taskProjectID, force: true)
            }
            takeoverError = failure
            takeoverErrorTaskID = taskID
            return .failure(failure)
        } catch {
            let failure = MutationFailure(title: "Takeover not queued", message: error.localizedDescription, shouldRefresh: false)
            takeoverError = failure
            takeoverErrorTaskID = taskID
            return .failure(failure)
        }
    }

    func dismissTakeoverError() {
        takeoverError = nil
        takeoverErrorTaskID = nil
    }

    // MARK: - Takeover target node directory

    /// Node directory for the takeover target picker, scoped to the task's
    /// project and excluding the current run node. While the project directory
    /// is being fetched it reports `loading`; a failed fetch keeps same-node
    /// takeover usable and carries the error text for the retry notice.
    func takeoverDirectory(for task: TaskDetail) -> TakeoverNodeDirectory {
        let project = task.projectId.isEmpty ? (activeConfiguration?.projectID ?? "") : task.projectId
        let matches = takeoverNodesProjectID == project
        return TakeoverNodeDirectory(
            projectID: project,
            sourceNodeID: TakeoverPlanner.sourceNodeID(for: task),
            nodes: matches ? takeoverNodes : [],
            loading: matches ? isLoadingTakeoverNodes : (takeoverNodesError == nil),
            error: matches ? takeoverNodesError : nil,
            updatedAt: matches ? takeoverNodesUpdatedAt : nil
        )
    }

    func ensureTakeoverNodes(projectID: String) async {
        let project = projectID.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !project.isEmpty else { return }
        if takeoverNodesProjectID == project {
            if takeoverNodesUpdatedAt != nil || takeoverNodesError != nil || isLoadingTakeoverNodes { return }
        }
        await loadTakeoverNodes(projectID: project, force: takeoverNodesProjectID == project)
    }

    func refreshTakeoverNodes(for task: TaskDetail) async {
        let project = task.projectId.isEmpty ? (activeConfiguration?.projectID ?? "") : task.projectId
        await loadTakeoverNodes(projectID: project, force: true)
    }

    func loadTakeoverNodes(projectID: String, force: Bool = false) async {
        guard let config = activeConfiguration, let identity = currentIdentity else { return }
        let project = projectID.trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedProject = project.isEmpty ? config.projectID : project
        guard !isLoadingTakeoverNodes else { return }
        if !force,
           takeoverNodesProjectID == resolvedProject,
           takeoverNodesUpdatedAt != nil,
           takeoverNodesError == nil {
            return
        }
        takeoverNodesGeneration += 1
        let generation = takeoverNodesGeneration
        isLoadingTakeoverNodes = true
        if takeoverNodesProjectID != resolvedProject {
            takeoverNodes = []
            takeoverNodesError = nil
            takeoverNodesProjectID = resolvedProject
            takeoverNodesUpdatedAt = nil
        }
        takeoverNodesError = nil
        defer {
            if generation == takeoverNodesGeneration {
                isLoadingTakeoverNodes = false
            }
        }
        do {
            let api = NodeClientAPI(configuration: config, identity: identity)
            let fetched = try await api.fetchNodes(projectID: resolvedProject)
            guard generation == takeoverNodesGeneration else { return }
            takeoverNodes = fetched
            takeoverNodesProjectID = resolvedProject
            takeoverNodesUpdatedAt = Date()
            takeoverNodesError = nil
        } catch let error as ClientError {
            if handleUnauthenticatedIfNeeded(error) { return }
            guard generation == takeoverNodesGeneration else { return }
            takeoverNodes = []
            takeoverNodesProjectID = resolvedProject
            takeoverNodesUpdatedAt = Date()
            takeoverNodesError = error.userFacingMessage + (error.recoverySuggestion.map { " — \($0)" } ?? "")
        } catch {
            guard generation == takeoverNodesGeneration else { return }
            takeoverNodes = []
            takeoverNodesProjectID = resolvedProject
            takeoverNodesUpdatedAt = Date()
            takeoverNodesError = error.localizedDescription
        }
    }

    func resetTakeoverNodeState() {
        takeoverNodesGeneration += 1
        takeoverNodes = []
        takeoverNodesError = nil
        isLoadingTakeoverNodes = false
        takeoverNodesProjectID = nil
        takeoverNodesUpdatedAt = nil
    }
}
