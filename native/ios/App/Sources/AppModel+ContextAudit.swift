import Foundation
import NodeClientCore

@MainActor
extension AppModel {
    // MARK: - Q6 context manifest audit

    func refreshContextManifests(taskID: String) async {
        guard let service = makeService(), navigationPath.last == taskID || taskDetail?.taskId == taskID else { return }
        await loadContextManifests(using: service, taskID: taskID, showLoading: true)
    }

    func loadContextManifests(using service: TaskQueryService, taskID: String, showLoading: Bool) async {
        contextGeneration += 1
        let generation = contextGeneration
        if showLoading {
            isLoadingContextManifests = true
        }
        defer {
            if generation == contextGeneration {
                isLoadingContextManifests = false
            }
        }
        do {
            let page = try await service.loadContextManifests(taskID: taskID)
            guard generation == contextGeneration else { return }
            if taskDetail?.taskId != taskID, navigationPath.last != taskID { return }
            contextManifestsTaskID = taskID
            contextManifests = ContextAudit.summaries(for: page)
            contextManifestsHasMore = page.hasMore
            contextManifestsError = nil
            contextManifestsUpdatedAt = Date()
        } catch let error as ClientError {
            guard generation == contextGeneration else { return }
            if handleUnauthenticatedIfNeeded(error) { return }
            let failure = ContextAudit.failure(for: error)
            contextManifestsTaskID = taskID
            contextManifestsError = failure.combinedText
            if taskDetail?.taskId != taskID {
                contextManifests = []
                contextManifestsHasMore = false
            }
        } catch {
            guard generation == contextGeneration else { return }
            contextManifestsTaskID = taskID
            contextManifestsError = error.localizedDescription
        }
    }
}
