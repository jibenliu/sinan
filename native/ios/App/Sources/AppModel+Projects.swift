import Foundation
import NodeClientCore

@MainActor
extension AppModel {
    // MARK: - Accessible project registry

    func resetProjectsState() {
        projectsGeneration += 1
        projects = []
        projectsError = nil
        isLoadingProjects = false
        projectsUpdatedAt = nil
    }

    func resetNodesState() {
        nodesGeneration += 1
        nodes = []
        nodesError = nil
        isLoadingNodes = false
        nodesProjectID = nil
    }

    /// Load the accessible project registry (`GET /api/v1/projects`). The
    /// coordinator filters the list by the caller's identity/claims. A failed
    /// refresh keeps the last loaded list and exposes the error; the manual
    /// Project id field remains usable as a fallback either way.
    func loadProjects() async {
        guard let config = activeConfiguration, let identity = currentIdentity else {
            projects = []
            projectsUpdatedAt = nil
            if activeConfiguration == nil {
                projectsError = "Fix the configuration in Settings to load accessible projects."
            } else if activeConfiguration?.identityMode == .trusted, trustedSession == nil {
                projectsError = "Sign in through the web login to load accessible projects."
            } else {
                projectsError = "Sign in and apply a valid configuration to load accessible projects."
            }
            return
        }
        guard !isLoadingProjects else { return }
        projectsGeneration += 1
        let generation = projectsGeneration
        isLoadingProjects = true
        projectsError = nil
        defer {
            if generation == projectsGeneration {
                isLoadingProjects = false
            }
        }
        do {
            let api = NodeClientAPI(configuration: config, identity: identity)
            let fetched = try await api.fetchProjects()
            guard generation == projectsGeneration else { return }
            projects = fetched
            projectsError = nil
            projectsUpdatedAt = Date()
        } catch let error as ClientError {
            if handleUnauthenticatedIfNeeded(error) { return }
            guard generation == projectsGeneration else { return }
            projectsError = error.userFacingMessage + (error.recoverySuggestion.map { " — \($0)" } ?? "")
        } catch {
            guard generation == projectsGeneration else { return }
            projectsError = error.localizedDescription
        }
    }

    // MARK: - Project-scoped node directory

    /// Load the node directory for `projectID` (or the configured project when
    /// omitted). Task creation passes the draft project id so picking a project
    /// or manually editing the Project id fetches nodes for that exact project
    /// instead of always using the active configuration.
    func loadNodes(projectID: String? = nil) async {
        guard let config = activeConfiguration, let identity = currentIdentity else {
            nodes = []
            nodesProjectID = nil
            if activeConfiguration == nil {
                nodesError = "Fix the configuration in Settings to load project nodes."
            } else if activeConfiguration?.identityMode == .trusted, trustedSession == nil {
                nodesError = "Sign in through the web login to load project nodes."
            } else {
                nodesError = "Sign in and apply a valid configuration to load project nodes."
            }
            return
        }
        let requested = (projectID ?? config.projectID).trimmingCharacters(in: .whitespacesAndNewlines)
        guard !requested.isEmpty else {
            resetNodesState()
            nodesError = "Project id must not be empty."
            return
        }
        guard !requested.unicodeScalars.contains(where: { $0.value < 0x20 || $0.value == 0x7F }) else {
            resetNodesState()
            nodesError = "Project id must not contain control characters."
            return
        }
        nodesGeneration += 1
        let generation = nodesGeneration
        if nodesProjectID != requested {
            nodes = []
            nodesError = nil
            nodesProjectID = requested
        }
        isLoadingNodes = true
        nodesError = nil
        defer {
            if generation == nodesGeneration {
                isLoadingNodes = false
            }
        }
        do {
            let api = NodeClientAPI(configuration: config, identity: identity)
            let fetched = try await api.fetchNodes(projectID: requested)
            guard generation == nodesGeneration else { return }
            nodes = fetched
            nodesError = nil
            nodesProjectID = requested
        } catch let error as ClientError {
            if handleUnauthenticatedIfNeeded(error) { return }
            guard generation == nodesGeneration else { return }
            nodes = []
            nodesProjectID = requested
            nodesError = error.userFacingMessage + (error.recoverySuggestion.map { " — \($0)" } ?? "")
        } catch {
            guard generation == nodesGeneration else { return }
            nodes = []
            nodesProjectID = requested
            nodesError = error.localizedDescription
        }
    }

    func clearNodes() {
        nodesGeneration += 1
        nodes = []
        nodesError = nil
        isLoadingNodes = false
        nodesProjectID = nil
    }
}
