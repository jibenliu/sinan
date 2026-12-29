package com.agentconsistency.nodeclient.android

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.agentconsistency.nodeclient.android.platform.SharedPreferencesClientSettingsStore
import com.agentconsistency.nodeclient.core.config.ClientConfiguration
import com.agentconsistency.nodeclient.core.config.ClientConfigurationIssue
import com.agentconsistency.nodeclient.core.logic.ControlKind
import com.agentconsistency.nodeclient.core.logic.CreateResult
import com.agentconsistency.nodeclient.core.logic.GoalRevisionDraft
import com.agentconsistency.nodeclient.core.logic.GoalRevisionResult
import com.agentconsistency.nodeclient.core.logic.SteerResult
import com.agentconsistency.nodeclient.core.logic.TaskCreateDraft
import com.agentconsistency.nodeclient.core.models.TakeoverResult
import com.agentconsistency.nodeclient.core.models.Approval
import com.agentconsistency.nodeclient.core.models.TaskDetail
import com.agentconsistency.nodeclient.core.state.ClientController
import com.agentconsistency.nodeclient.core.state.ClientUiState
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/**
 * Thin Android/Compose view model over the JVM-testable [ClientController].
 *
 * It owns only Android lifecycle concerns: the auto-refresh loop, foreground
 * gating and launching suspend controller calls on `viewModelScope`. All
 * identity/API/model/approval/control logic lives in `:core`.
 */
class AppViewModel(application: Application) : AndroidViewModel(application) {
    private val controller = ClientController(
        settingsStore = SharedPreferencesClientSettingsStore(application),
    )

    val state: StateFlow<ClientUiState> = controller.state

    private var started = false
    private var foreground = true
    private var refreshJob: Job? = null

    /** Called once from the root screen. */
    fun start() {
        if (started) return
        started = true
        viewModelScope.launch { controller.start() }
        startAutoRefreshLoop()
    }

    fun setForeground(value: Boolean) {
        foreground = value
        if (value && started) {
            val snapshot = controller.state.value
            if (snapshot.canUseApi && snapshot.tasks.isEmpty() && snapshot.tasksError == null && !snapshot.isRefreshing) {
                viewModelScope.launch { controller.refreshAll(silent = false) }
            }
        }
    }

    private fun startAutoRefreshLoop() {
        if (refreshJob != null) return
        refreshJob = viewModelScope.launch {
            while (isActive) {
                val intervalSeconds = controller.state.value.activeConfiguration?.refreshSeconds ?: 0
                delay(if (intervalSeconds > 0) intervalSeconds * 1000L else 1000L)
                if (intervalSeconds > 0 && foreground) {
                    controller.autoRefreshTick()
                }
            }
        }
    }

    fun applyConfiguration(draft: ClientConfiguration, onDone: (List<ClientConfigurationIssue>) -> Unit = {}) {
        viewModelScope.launch { onDone(controller.applyConfiguration(draft)) }
    }

    fun resetToDefaults(onDone: (List<ClientConfigurationIssue>) -> Unit = {}) {
        viewModelScope.launch { onDone(controller.resetToDefaults()) }
    }

    fun refreshAll() {
        viewModelScope.launch { controller.refreshAll() }
    }

    fun refreshTasks() {
        viewModelScope.launch { controller.refreshTasks() }
    }

    fun refreshDetail(taskId: String) {
        viewModelScope.launch { controller.refreshDetail(taskId) }
    }

    fun selectTask(taskId: String) {
        viewModelScope.launch { controller.selectTask(taskId) }
    }

    fun closeTask() {
        controller.clearSelection()
    }

    fun createTask(draft: TaskCreateDraft, onResult: (CreateResult) -> Unit = {}) {
        viewModelScope.launch { onResult(controller.createTask(draft)) }
    }

    fun decide(approval: Approval, choice: String, reason: String?) {
        viewModelScope.launch { controller.decide(approval, choice, reason) }
    }

    fun requestControl(task: TaskDetail, kind: ControlKind, reason: String?, retry: Boolean) {
        viewModelScope.launch { controller.requestControl(task, kind, reason, retry) }
    }

    fun retryOutputApply(task: TaskDetail) {
        viewModelScope.launch { controller.retryOutputApply(task) }
    }

    fun reviseGoal(draft: GoalRevisionDraft, onResult: (GoalRevisionResult) -> Unit = {}) {
        viewModelScope.launch { onResult(controller.reviseGoal(draft)) }
    }

    fun requestSteer(task: TaskDetail, instruction: String?, reason: String?, onResult: (SteerResult) -> Unit = {}) {
        viewModelScope.launch { onResult(controller.requestSteer(task, instruction, reason)) }
    }

    fun requestTakeover(
        task: TaskDetail,
        reason: String?,
        targetNodeId: String? = null,
        onResult: (TakeoverResult) -> Unit = {},
    ) {
        viewModelScope.launch { onResult(controller.requestTakeover(task, reason, targetNodeId)) }
    }

    fun refreshContextManifests() {
        viewModelScope.launch { controller.refreshContextManifests() }
    }

    fun loadMoreContextManifests() {
        viewModelScope.launch { controller.loadMoreContextManifests() }
    }

    fun loadNodes() {
        viewModelScope.launch { controller.loadNodes() }
    }

    /** Load nodes for an explicit project (the Create form's draft project). */
    fun loadNodesForProject(projectId: String?) {
        viewModelScope.launch { controller.loadNodes(projectId) }
    }

    fun loadTakeoverNodes(projectId: String?) {
        viewModelScope.launch { controller.loadNodes(projectId) }
    }

    fun clearNodes() {
        controller.clearNodes()
    }

    /** Load accessible projects from the coordinator project registry (PR1). */
    fun loadProjects() {
        viewModelScope.launch { controller.loadProjects() }
    }

    fun completeLogin(cookieHeader: String) {
        viewModelScope.launch { controller.completeLogin(cookieHeader) }
    }

    fun forgetSession() {
        controller.forgetSession()
    }

    fun dismissNotice() {
        controller.dismissNotice()
    }

    fun dismissActionError() {
        controller.dismissActionError()
    }

    fun dismissDecisionBanner() {
        controller.dismissDecisionBanner()
    }

    fun dismissControlBanner() {
        controller.dismissControlBanner()
    }

    fun dismissGoalBanner() {
        controller.dismissGoalBanner()
    }

    fun dismissSteerBanner() {
        controller.dismissSteerBanner()
    }

    fun dismissTakeoverBanner() {
        controller.dismissTakeoverBanner()
    }

    fun clearLoginError() {
        controller.clearLoginError()
    }

    override fun onCleared() {
        refreshJob?.cancel()
        refreshJob = null
        super.onCleared()
    }
}
