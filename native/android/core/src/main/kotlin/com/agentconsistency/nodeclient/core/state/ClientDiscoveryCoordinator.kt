package com.agentconsistency.nodeclient.core.state

import com.agentconsistency.nodeclient.core.api.ClientError
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update

/**
 * Project discovery orchestration: P1 project nodes and the PR1 project
 * registry (`GET /api/v1/projects`).
 *
 * Both loads are explicit, non-blocking discovery calls with generation guards
 * so a newer load (or a session/config invalidation) supersedes an in-flight
 * one and stale results are discarded.
 */
internal class ClientDiscoveryCoordinator(
    private val context: ClientControllerContext,
) {
    private val _state: MutableStateFlow<ClientUiState> get() = context.state
    private var nodesGeneration = 0

    /** Implementation of [ClientController.loadNodes]. */
    suspend fun loadNodes(projectID: String? = null) {
        val config = _state.value.activeConfiguration ?: return
        val identity = context.currentIdentity() ?: return
        val project = projectID?.trim()?.takeIf { it.isNotEmpty() } ?: config.projectId
        nodesGeneration += 1
        val generation = nodesGeneration
        val switching = _state.value.nodesProjectId != project
        _state.update {
            it.copy(
                isLoadingNodes = true,
                nodesProjectId = project,
                nodesError = null,
                nodes = if (switching) emptyList() else it.nodes,
            )
        }
        try {
            val api = context.makeApi(config, identity)
            val nodes = api.fetchNodes(project)
            if (generation != nodesGeneration) return
            _state.update {
                it.copy(
                    nodes = nodes,
                    isLoadingNodes = false,
                    nodesProjectId = project,
                    nodesError = null,
                    nodesUpdatedAt = context.clock(),
                )
            }
        } catch (error: CancellationException) {
            if (generation == nodesGeneration) _state.update { it.copy(isLoadingNodes = false) }
            throw error
        } catch (error: ClientError) {
            if (generation != nodesGeneration) return
            _state.update { it.copy(isLoadingNodes = false, nodesProjectId = project) }
            if (context.handleUnauthenticatedIfNeeded(error)) return
            _state.update {
                it.copy(
                    nodes = emptyList(),
                    nodesError = error.detailedMessage,
                    nodesUpdatedAt = context.clock(),
                )
            }
        } catch (error: Exception) {
            if (generation != nodesGeneration) return
            _state.update {
                it.copy(
                    isLoadingNodes = false,
                    nodes = emptyList(),
                    nodesProjectId = project,
                    nodesError = error.message ?: "Could not load nodes.",
                    nodesUpdatedAt = context.clock(),
                )
            }
        }
    }

    fun clearNodes() {
        nodesGeneration += 1
        _state.update {
            it.copy(
                nodes = emptyList(),
                nodesError = null,
                isLoadingNodes = false,
                nodesProjectId = null,
                nodesUpdatedAt = null,
            )
        }
    }

    // MARK: - Project registry (PR1)

    /** Implementation of [ClientController.loadProjects]. */
    suspend fun loadProjects() {
        val config = _state.value.activeConfiguration ?: return
        val identity = context.currentIdentity() ?: return
        if (_state.value.isLoadingProjects) return
        val generation = context.nextProjectsGeneration()
        _state.update { it.copy(isLoadingProjects = true, projectsError = null) }
        try {
            val projects = context.makeApi(config, identity).fetchProjects()
            if (generation != context.projectsGeneration) return
            _state.update {
                it.copy(
                    projects = projects.filter { project -> project.projectId.isNotBlank() },
                    projectsError = null,
                    isLoadingProjects = false,
                    projectsUpdatedAt = context.clock(),
                )
            }
        } catch (error: CancellationException) {
            if (generation == context.projectsGeneration) _state.update { it.copy(isLoadingProjects = false) }
            throw error
        } catch (error: ClientError) {
            if (generation != context.projectsGeneration) return
            _state.update { it.copy(isLoadingProjects = false) }
            if (context.handleUnauthenticatedIfNeeded(error)) return
            _state.update { it.copy(projectsError = error.detailedMessage) }
        } catch (error: Exception) {
            if (generation != context.projectsGeneration) return
            _state.update {
                it.copy(
                    isLoadingProjects = false,
                    projectsError = error.message ?: "Could not load accessible projects.",
                )
            }
        }
    }
}
