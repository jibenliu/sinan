package com.agentconsistency.nodeclient.core.state

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.logic.ContextAudit
import com.agentconsistency.nodeclient.core.logic.TaskQueryService
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update

/**
 * Task list/detail refresh and selection orchestration, plus Q6
 * context-manifest audit pagination for the selected task.
 *
 * Every read is server-authoritative. Detail and audit loads are guarded by
 * generation tokens so a stale response never overwrites a newer selection or
 * task switch; silent auto-refresh keeps already-loaded audit pages.
 */
internal class ClientTaskQueryCoordinator(
    private val context: ClientControllerContext,
) {
    private val _state: MutableStateFlow<ClientUiState> get() = context.state
    private var detailGeneration = 0
    private var contextGeneration = 0

    // MARK: - Task list / detail refresh

    suspend fun refreshAll(silent: Boolean = false) {
        val service = context.makeService() ?: return
        if (_state.value.isRefreshing) return
        _state.update { it.copy(isRefreshing = true) }
        try {
            val selected = _state.value.selectedTaskId
            loadTasks(using = service, showLoading = !silent && _state.value.tasks.isEmpty())
            if (selected != null && context.currentIdentity() != null) {
                loadDetail(using = service, taskID = selected, showLoading = false, refreshAudit = !silent)
            }
        } finally {
            _state.update { it.copy(isRefreshing = false) }
        }
    }

    suspend fun refreshTasks() {
        val service = context.makeService() ?: return
        if (_state.value.isRefreshing) return
        _state.update { it.copy(isRefreshing = true) }
        try {
            loadTasks(using = service, showLoading = _state.value.tasks.isEmpty())
        } finally {
            _state.update { it.copy(isRefreshing = false) }
        }
    }

    suspend fun refreshDetail(taskID: String) {
        val service = context.makeService() ?: return
        if (_state.value.selectedTaskId != taskID) {
            _state.update { detailSelectionState(it, taskID) }
        }
        loadDetail(using = service, taskID = taskID, showLoading = false, refreshAudit = true)
    }

    suspend fun selectTask(taskID: String) {
        val service = context.makeService() ?: return
        if (_state.value.selectedTaskId != taskID) {
            _state.update { selectedTaskState(it, taskID) }
        }
        loadDetail(using = service, taskID = taskID, showLoading = true, refreshAudit = true)
    }

    fun clearSelection() {
        detailGeneration += 1
        contextGeneration += 1
        _state.update { clearedSelectionState(it) }
    }

    fun listAppeared() {
        if (_state.value.selectedTaskId == null) {
            _state.update { listAppearedState(it) }
        }
    }

    internal suspend fun loadTasks(using: TaskQueryService, showLoading: Boolean) {
        if (showLoading) _state.update { it.copy(isLoadingTasks = true) }
        try {
            val loaded = using.loadTaskList()
            _state.update {
                it.copy(
                    tasks = loaded,
                    tasksError = null,
                    tasksUpdatedAt = context.clock(),
                    isLoadingTasks = false,
                )
            }
        } catch (error: CancellationException) {
            _state.update { it.copy(isLoadingTasks = false) }
            throw error
        } catch (error: ClientError) {
            _state.update { it.copy(isLoadingTasks = false) }
            if (context.handleUnauthenticatedIfNeeded(error)) return
            _state.update { it.copy(tasksError = error.detailedMessage) }
        } catch (error: Exception) {
            _state.update {
                it.copy(
                    isLoadingTasks = false,
                    tasksError = error.message ?: "Could not load tasks.",
                )
            }
        }
    }

    internal suspend fun loadDetail(
        using: TaskQueryService,
        taskID: String,
        showLoading: Boolean,
        refreshAudit: Boolean = false,
    ) {
        detailGeneration += 1
        val generation = detailGeneration
        if (showLoading || _state.value.taskDetail?.taskId != taskID) {
            _state.update { it.copy(isLoadingDetail = true) }
        }
        try {
            val detail = using.loadTaskDetail(taskID)
            if (generation != detailGeneration) return
            if (_state.value.selectedTaskId != taskID) return
            if (detail.taskId != taskID) {
                _state.update {
                    it.copy(isLoadingDetail = false, detailError = "The server returned a different task than requested.")
                }
                return
            }
            _state.update { current -> applyLoadedDetail(current, detail, context.clock) }
            // Q6 audit summaries follow the selected task. A task switch resets
            // and loads them; explicit/manual refreshes reload them; silent
            // auto-refresh keeps the loaded audit list (Refresh/Load more are
            // available in the UI).
            val auditTaskID = _state.value.contextManifestsTaskID
            if (auditTaskID != taskID) {
                _state.update { clearedContextAudit(it).copy(contextManifestsTaskID = taskID) }
                loadContextManifests(using = using, taskID = taskID, reset = true)
            } else if (refreshAudit) {
                loadContextManifests(using = using, taskID = taskID, reset = true)
            }
        } catch (error: CancellationException) {
            if (generation == detailGeneration) _state.update { it.copy(isLoadingDetail = false) }
            throw error
        } catch (error: ClientError) {
            if (generation != detailGeneration) return
            _state.update { it.copy(isLoadingDetail = false) }
            if (context.handleUnauthenticatedIfNeeded(error)) return
            _state.update {
                it.copy(
                    detailError = error.detailedMessage,
                    taskDetail = if (it.taskDetail?.taskId == taskID) it.taskDetail else null,
                )
            }
        } catch (error: Exception) {
            if (generation != detailGeneration) return
            _state.update {
                it.copy(
                    isLoadingDetail = false,
                    detailError = error.message ?: "Could not load task detail.",
                    taskDetail = if (it.taskDetail?.taskId == taskID) it.taskDetail else null,
                )
            }
        }
    }

    /** Re-fetch the authoritative task detail (when available) and task list after a write. */
    internal suspend fun refreshTaskAndList(service: TaskQueryService, taskID: String?) {
        if (taskID != null && context.currentIdentity() != null) {
            if (_state.value.selectedTaskId != taskID) {
                _state.update { it.copy(selectedTaskId = taskID) }
            }
            loadDetail(using = service, taskID = taskID, showLoading = false)
        }
        if (context.currentIdentity() != null) {
            loadTasks(using = service, showLoading = false)
        }
    }

    // MARK: - Q6 context-manifest audit summaries

    /** Implementation of [ClientController.refreshContextManifests]. */
    suspend fun refreshContextManifests() {
        val service = context.makeService() ?: return
        val taskID = _state.value.selectedTaskId ?: return
        loadContextManifests(using = service, taskID = taskID, reset = true)
    }

    /** Implementation of [ClientController.loadMoreContextManifests]. */
    suspend fun loadMoreContextManifests() {
        val service = context.makeService() ?: return
        val snapshot = _state.value
        val taskID = snapshot.selectedTaskId ?: return
        if (snapshot.isLoadingContextManifests) return
        if (snapshot.contextManifestsTaskID != taskID) return
        if (!snapshot.contextManifestsCanLoadMore) return
        if (snapshot.contextManifestsNextCursor.isBlank()) return
        loadContextManifests(using = service, taskID = taskID, reset = false)
    }

    private suspend fun loadContextManifests(
        using: TaskQueryService,
        taskID: String,
        reset: Boolean,
    ) {
        contextGeneration += 1
        val generation = contextGeneration
        val startCursor = if (reset) null else _state.value.contextManifestsNextCursor.takeIf { it.isNotBlank() }
        if (reset) {
            _state.update {
                clearedContextAudit(it).copy(
                    contextManifestsTaskID = taskID,
                    isLoadingContextManifests = true,
                )
            }
        } else {
            _state.update { it.copy(isLoadingContextManifests = true, contextManifestsError = null) }
        }
        try {
            val batch = using.loadContextManifests(taskID = taskID, afterCursor = startCursor)
            if (generation != contextGeneration) return
            _state.update { state ->
                if (state.selectedTaskId != taskID && state.taskDetail?.taskId != taskID) return@update state
                val merged = if (reset) {
                    ContextAudit.newestFirst(batch.items)
                } else {
                    ContextAudit.mergeNewestFirst(state.contextManifests, batch.items)
                }
                state.copy(
                    contextManifests = merged,
                    contextManifestsError = null,
                    isLoadingContextManifests = false,
                    contextManifestsUpdatedAt = context.clock(),
                    contextManifestsTaskID = taskID,
                    contextManifestsHasMore = batch.hasMore,
                    contextManifestsNextCursor = batch.nextCursor,
                    contextManifestsCanLoadMore = batch.canLoadMore,
                    contextManifestsPagesLoaded = (if (reset) 0 else state.contextManifestsPagesLoaded) + batch.pages,
                )
            }
        } catch (error: CancellationException) {
            if (generation == contextGeneration) _state.update { it.copy(isLoadingContextManifests = false) }
            throw error
        } catch (error: ClientError) {
            if (generation != contextGeneration) return
            _state.update { it.copy(isLoadingContextManifests = false) }
            if (context.handleUnauthenticatedIfNeeded(error)) return
            val failure = ContextAudit.failure(error)
            _state.update { state ->
                if (state.selectedTaskId != taskID && state.taskDetail?.taskId != taskID) return@update state
                state.copy(
                    contextManifestsTaskID = taskID,
                    contextManifestsError = failure.combinedText,
                    contextManifestsUpdatedAt = context.clock(),
                )
            }
        } catch (error: Exception) {
            if (generation != contextGeneration) return
            _state.update { state ->
                state.copy(
                    isLoadingContextManifests = false,
                    contextManifestsTaskID = taskID,
                    contextManifestsError = error.message ?: "Could not load context-manifest audit summaries.",
                )
            }
        }
    }
}
