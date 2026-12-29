package com.agentconsistency.nodeclient.core.state

import com.agentconsistency.nodeclient.core.api.HttpTransport
import com.agentconsistency.nodeclient.core.api.LiveHttpTransport
import com.agentconsistency.nodeclient.core.config.ClientConfiguration
import com.agentconsistency.nodeclient.core.config.ClientConfigurationIssue
import com.agentconsistency.nodeclient.core.logic.ControlKind
import com.agentconsistency.nodeclient.core.logic.CreateResult
import com.agentconsistency.nodeclient.core.logic.GoalRevisionDraft
import com.agentconsistency.nodeclient.core.logic.GoalRevisionResult
import com.agentconsistency.nodeclient.core.logic.SteerResult
import com.agentconsistency.nodeclient.core.logic.TaskCreateDraft
import com.agentconsistency.nodeclient.core.models.Approval
import com.agentconsistency.nodeclient.core.models.TakeoverResult
import com.agentconsistency.nodeclient.core.models.TaskDetail
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update

/**
 * UI-agnostic client state holder shared by the Compose app and the JVM tests.
 *
 * All network/model logic lives in the core; this class orchestrates:
 * - configuration validation/application and non-secret persistence;
 * - dev vs trusted identity establishment and session expiry handling;
 * - task list/detail refresh, P2 creation, A3 decisions, P4 controls, P3 goal
 *   revision and Q6 context-manifest audit reads;
 * - "never optimistic" semantics: every write is followed by a server
 *   re-fetch and only server-confirmed state is shown.
 *
 * It never logs or persists cookies/tokens. Trusted-mode session cookies stay
 * in memory (and in the Android WebView's own cookie store).
 *
 * The implementation is split across internal collaborators in this package:
 * [ClientControllerRuntime] (state store, identity/session, configuration),
 * [ClientTaskQueryCoordinator] (task list/detail refresh, selection and Q6
 * audit), [ClientTaskActionCoordinator] (create, decide, P4 controls, P3
 * revision), [ClientRunControlCoordinator] (STEER_RUN and P6 takeover),
 * [ClientDiscoveryCoordinator] (project nodes and registry), and
 * [ClientStateReducers] (pure state transitions). This class keeps the public
 * API and wires the collaborators together.
 */
class ClientController(
    private val settingsStore: ClientSettingsStore,
    private val transportFactory: () -> HttpTransport = { LiveHttpTransport() },
    private val clock: () -> Long = { System.currentTimeMillis() },
) {
    private val runtime = ClientControllerRuntime(settingsStore, transportFactory, clock)
    private val taskQuery = ClientTaskQueryCoordinator(runtime)
    private val discovery = ClientDiscoveryCoordinator(runtime)
    private val taskActions = ClientTaskActionCoordinator(runtime, taskQuery)
    private val runControls = ClientRunControlCoordinator(runtime, taskQuery, discovery)

    val state: StateFlow<ClientUiState> = runtime.state.asStateFlow()

    // MARK: - Lifecycle / configuration

    /** Called once from the app root; establishes identity and loads tasks. */
    suspend fun start() {
        runtime.start(taskQuery)
    }

    /**
     * Validate and apply a configuration draft. Returns validation issues
     * (empty on success). Persists non-secret settings and rebuilds the session
     * when the mode or origin changed.
     */
    suspend fun applyConfiguration(draft: ClientConfiguration): List<ClientConfigurationIssue> =
        runtime.applyConfiguration(draft, taskQuery)

    suspend fun resetToDefaults(): List<ClientConfigurationIssue> =
        runtime.resetToDefaults(taskQuery)

    // MARK: - Login / session

    suspend fun completeLogin(cookieHeader: String) {
        runtime.completeLogin(cookieHeader, taskQuery)
    }

    /**
     * Forget the in-memory edge session. The WebView may still hold the
     * oauth2-proxy SSO cookie in its own cookie store (system-managed), so a
     * fresh sign-in can complete without re-entering credentials if the IdP
     * session is alive.
     */
    fun forgetSession() {
        runtime.forgetSession()
    }

    // MARK: - Task list / detail refresh

    suspend fun refreshAll(silent: Boolean = false) {
        taskQuery.refreshAll(silent)
    }

    suspend fun refreshTasks() {
        taskQuery.refreshTasks()
    }

    suspend fun refreshDetail(taskID: String) {
        taskQuery.refreshDetail(taskID)
    }

    /** Open a task detail screen: selects the task and loads authoritative detail. */
    suspend fun selectTask(taskID: String) {
        taskQuery.selectTask(taskID)
    }

    fun clearSelection() {
        taskQuery.clearSelection()
    }

    /** Called when the list screen becomes visible again. */
    fun listAppeared() {
        taskQuery.listAppeared()
    }

    // MARK: - Create / decide / controls

    suspend fun createTask(draft: TaskCreateDraft): CreateResult = taskActions.createTask(draft)

    /**
     * Submit an A3 decision for the loaded approval snapshot. Disables other
     * decisions during the request, shows only server-confirmed outcomes and
     * refreshes the authoritative task/list afterwards.
     */
    suspend fun decide(approval: Approval, choice: String, reason: String?) {
        taskActions.decide(approval, choice, reason)
    }

    /**
     * Queue a P4 control command (or STOPPING retry). The 202 response is shown
     * as "queued/not cancelled yet" and the task is re-fetched; cancellation is
     * only displayed if the refreshed task reports CANCELLED with an APPLIED
     * receipt.
     */
    suspend fun requestControl(
        task: TaskDetail,
        kind: ControlKind,
        reason: String? = null,
        retry: Boolean = false,
    ) {
        taskActions.requestControl(task, kind, reason, retry)
    }

    /**
     * Queue one explicit project-apply retry for an accepted DONE snapshot.
     * The command is record-only; the refreshed Q1 outputApply/latestOutputApplyRetry
     * projections remain authoritative.
     */
    suspend fun retryOutputApply(task: TaskDetail) {
        taskActions.retryOutputApply(task)
    }

    // MARK: - P4 STEER_RUN (soft active-turn steer)

    /**
     * Send a P4 `STEER_RUN` instruction for the loaded task snapshot.
     *
     * - Local validation/gating (instruction trimmed 1..4000, no NUL; active
     *   phase; known run/epoch; no steer/hard control in flight) rejects before
     *   any network call and returns the failure for the Steer card; the draft
     *   instruction stays in the UI for retry.
     * - On HTTP 202 the task/list are re-fetched and a queued banner is set:
     *   it never claims delivery, a phase/rev change or a run/approval change.
     *   Delivery is shown solely from the refreshed `latestControlCommand`
     *   after a node `APPLIED` receipt; `REJECTED` (incl. F10 stale),
     *   `UNSUPPORTED`, `UNKNOWN` and `EXPIRED` are shown from that same
     *   projection with the node's `nativeReceipt.reason`.
     * - Conflict/state/in-progress codes (`STEER_IN_PROGRESS`,
     *   `CONTROL_IN_PROGRESS`, `INVALID_TASK_STATE`, `REV_CONFLICT`,
     *   `RUN_CONFLICT`, `EPOCH_STALE`, `KEY_REUSED`, `NO_ACTIVE_RUN`) refresh
     *   task/list; `FORBIDDEN` does not. The result carries the refreshed
     *   snapshot for the caller.
     */
    suspend fun requestSteer(
        task: TaskDetail,
        instruction: String?,
        reason: String? = null,
    ): SteerResult = runControls.requestSteer(task, instruction, reason)

    fun dismissSteerBanner() {
        runtime.state.update { it.copy(steerBanner = null) }
    }

    // MARK: - P6 run takeover (same-node fork / cross-node bundle relay)

    /**
     * Queue an explicit run takeover for the loaded task snapshot.
     *
     * - `targetNodeId` empty/null (or equal to the current run's node) is the
     *   same-node fork; a different target (from the loaded project node list)
     *   is cross-node workspace bundle relay. The target node is also resolved
     *   from the loaded nodes state so an offline target is rejected locally;
     *   the server remains authoritative (`TARGET_NODE_UNAVAILABLE`).
     * - Local validation/gating (reason trimmed 1..1000, no NUL; safe phase
     *   HOLDING/WAITING_DECISION/AWAITING_ACCEPTANCE; known run/epoch; no
     *   in-flight control/steer; no queued/in-progress takeover) rejects before
     *   any network call; the reason stays in the open confirmation for retry.
     * - On HTTP 202 the task/list are re-fetched and the queued outcome is
     *   tracked locally ("Takeover queued — not complete"). Cross-node Q1
     *   `latestTakeover` progress (EXPORT_PENDING → READY → CLAIMED / FAILED)
     *   supersedes the local queued tracking; same-node queued tracking clears
     *   once the new run appears. The refreshed task is always authoritative.
     * - State/conflict/target codes (`INVALID_TASK_STATE`, `REV_CONFLICT`,
     *   `RUN_CONFLICT`, `EPOCH_STALE`, `KEY_REUSED`, `NO_ACTIVE_RUN`,
     *   `NO_NODE_TARGET`, `TARGET_NODE_UNAVAILABLE`) refresh task/list;
     *   `TARGET_NODE_UNAVAILABLE` also refreshes project nodes.
     *   `FORBIDDEN`, `NODE_FORBIDDEN` and `UNAUTHENTICATED` do not refresh.
     */
    suspend fun requestTakeover(
        task: TaskDetail,
        reason: String?,
        targetNodeId: String? = null,
    ): TakeoverResult = runControls.requestTakeover(task, reason, targetNodeId)

    fun dismissTakeoverBanner() {
        runtime.state.update { it.copy(takeoverBanner = null) }
    }

    // MARK: - P3 goal revision

    /**
     * Submit a P3 goal revision for the loaded task snapshot.
     *
     * - Local validation (phase gating, rev/parent/reason, full goal) rejects
     *   invalid drafts before any network call.
     * - On a server conflict (`REV_CONFLICT`, `GOAL_VERSION_CONFLICT`,
     *   `INVALID_TASK_STATE`, `KEY_REUSED`) the task and list are refreshed and
     *   the result carries the refreshed snapshot so the editor can sync the
     *   rev/parent guards without overwriting the user's draft goal/reason.
     * - On success the task/list (and Q6 audit summaries) are re-fetched and a
     *   queued-goal banner is set; no run is claimed started until the refreshed
     *   task shows the node-claimed run/epoch.
     */
    suspend fun reviseGoal(draft: GoalRevisionDraft): GoalRevisionResult = taskActions.reviseGoal(draft)

    // MARK: - Q6 context-manifest audit summaries

    /**
     * Reload Q6 audit summaries for the selected task from the first page
     * (bounded to `ContextAudit.MAX_PAGES_PER_BATCH` pages per call).
     */
    suspend fun refreshContextManifests() {
        taskQuery.refreshContextManifests()
    }

    /**
     * Fetch the next bounded Q6 batch after the last loaded cursor and prepend
     * it (newest first) to the displayed summaries. No-op unless the current
     * task has an advancing cursor and `hasMore`.
     */
    suspend fun loadMoreContextManifests() {
        taskQuery.loadMoreContextManifests()
    }

    // MARK: - Project nodes / registry discovery

    /**
     * Fetch project nodes from P1. `projectID` defaults to the configured
     * project; the takeover picker passes the task's project id and the create
     * form passes the draft project id. A different project's list is cleared
     * before loading so stale nodes are never offered. A newer load (for
     * example after selecting another project) supersedes an in-flight one:
     * stale results are discarded instead of overwriting the current project.
     */
    suspend fun loadNodes(projectID: String? = null) {
        discovery.loadNodes(projectID)
    }

    fun clearNodes() {
        discovery.clearNodes()
    }

    /**
     * Load accessible projects from `GET /api/v1/projects` (coordinator
     * filtered by the caller's identity/claims).
     *
     * The last successful list is kept on a non-auth failure so a refresh
     * error does not wipe the picker; [ClientUiState.projectsError] carries
     * the error. An authentication failure follows the normal trusted-session
     * expiry path (clears session and projects, prompts sign-in). No-op while
     * another project load is in flight, when the configuration is invalid or
     * when no identity (trusted sign-in) is available.
     */
    suspend fun loadProjects() {
        discovery.loadProjects()
    }

    // MARK: - Auto-refresh / UI notices

    /**
     * One auto-refresh tick. Called by the app's refresh loop; returns true
     * when a silent refresh was actually started. Suppressed while a write or
     * another refresh is in flight, when auto-refresh is disabled, or when the
     * session/identity is not ready.
     */
    suspend fun autoRefreshTick(): Boolean {
        val snapshot = runtime.state.value
        val config = snapshot.activeConfiguration ?: return false
        if (!config.autoRefreshEnabled) return false
        if (runtime.currentIdentity() == null) return false
        if (snapshot.isWriteInFlight || snapshot.isRefreshing) return false
        taskQuery.refreshAll(silent = true)
        return true
    }

    fun dismissNotice() {
        runtime.state.update { it.copy(notice = null) }
    }

    fun dismissActionError() {
        runtime.state.update { it.copy(actionError = null) }
    }

    fun dismissDecisionBanner() {
        runtime.state.update { it.copy(decisionBanner = null) }
    }

    fun dismissControlBanner() {
        runtime.state.update { it.copy(controlBanner = null) }
    }

    fun dismissGoalBanner() {
        runtime.state.update { it.copy(goalBanner = null) }
    }

    fun clearLoginError() {
        runtime.state.update { it.copy(loginVerificationError = null) }
    }
}
