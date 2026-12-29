package com.agentconsistency.nodeclient.core.state

import com.agentconsistency.nodeclient.core.config.ClientConfiguration
import com.agentconsistency.nodeclient.core.config.ClientConfigurationResolver
import com.agentconsistency.nodeclient.core.logic.TakeoverTargetPicker
import com.agentconsistency.nodeclient.core.models.TaskDetail

/**
 * Pure state-transition helpers shared by [ClientController] collaborators.
 *
 * Each function copies the fields exactly as the controller historically did,
 * so selection resets, session expiry and sign-out clear the same set of
 * in-flight/banner/audit fields and never silently broaden a reset.
 */

/** Build the initial UI state from persisted non-secret settings. */
internal fun initialState(
    settingsStore: ClientSettingsStore,
    resolver: ClientConfigurationResolver,
): ClientUiState {
    val loaded = settingsStore.load() ?: ClientConfiguration.default
    val resolution = resolver.resolve(loaded)
    return ClientUiState(
        configuration = loaded,
        activeConfiguration = resolution.configuration,
        configurationIssues = resolution.issues,
    )
}

/** Clear all Q6 audit state (task switch, sign-out, selection reset, conflict reset). */
internal fun clearedContextAudit(state: ClientUiState): ClientUiState = state.copy(
    contextManifests = emptyList(),
    contextManifestsError = null,
    isLoadingContextManifests = false,
    contextManifestsUpdatedAt = null,
    contextManifestsTaskID = null,
    contextManifestsHasMore = false,
    contextManifestsCanLoadMore = false,
    contextManifestsNextCursor = "",
    contextManifestsPagesLoaded = 0,
)

/** Clear project-registry state (origin/mode change, sign-out, session expiry). */
internal fun clearedProjects(state: ClientUiState): ClientUiState = state.copy(
    projects = emptyList(),
    projectsError = null,
    isLoadingProjects = false,
    projectsUpdatedAt = null,
)

/**
 * Reset state after the configuration origin or identity mode changed:
 * drop the session, tasks/selection, in-flight writes, banners and discovery
 * state, while keeping the newly applied configuration.
 */
internal fun originOrModeChangedState(state: ClientUiState): ClientUiState = clearedProjects(
    clearedContextAudit(
        state.copy(
            trustedSession = null,
            identityInfo = null,
            tasks = emptyList(),
            taskDetail = null,
            selectedTaskId = null,
            tasksError = null,
            detailError = null,
            decisionBanner = null,
            controlBanner = null,
            steerInFlight = false,
            steerBanner = null,
            takeoverInFlight = false,
            takeoverBanner = null,
            takeoverQueued = null,
            goalRevisionInFlight = false,
            goalBanner = null,
            actionError = null,
            needsSignIn = false,
            identityError = null,
            loginVerificationError = null,
        ),
    ),
)

/** Clear the trusted session and every task/audit/write projection after expiry. */
internal fun sessionExpiredState(state: ClientUiState, message: String): ClientUiState = clearedProjects(
    clearedContextAudit(
        state.copy(
            trustedSession = null,
            identityInfo = null,
            needsSignIn = true,
            identityError = message,
            tasks = emptyList(),
            taskDetail = null,
            selectedTaskId = null,
            tasksError = null,
            detailError = null,
            decisionInFlight = null,
            controlInFlight = null,
            decisionBanner = null,
            controlBanner = null,
            steerInFlight = false,
            steerBanner = null,
            takeoverInFlight = false,
            takeoverBanner = null,
            takeoverQueued = null,
            goalRevisionInFlight = false,
            goalBanner = null,
        ),
    ),
)

/** Clear the local in-memory session and task state after an explicit sign-out. */
internal fun forgottenSessionState(state: ClientUiState, notice: Notice): ClientUiState = clearedProjects(
    clearedContextAudit(
        state.copy(
            trustedSession = null,
            identityInfo = null,
            needsSignIn = true,
            identityError = null,
            tasks = emptyList(),
            taskDetail = null,
            selectedTaskId = null,
            tasksError = null,
            detailError = null,
            decisionBanner = null,
            controlBanner = null,
            steerInFlight = false,
            steerBanner = null,
            takeoverInFlight = false,
            takeoverBanner = null,
            takeoverQueued = null,
            goalRevisionInFlight = false,
            goalBanner = null,
            actionError = null,
            notice = notice,
        ),
    ),
)

/** Select a task for `refreshDetail`: keep matching detail, drop stale banners/audit. */
internal fun detailSelectionState(state: ClientUiState, taskID: String): ClientUiState = clearedContextAudit(
    state.copy(
        selectedTaskId = taskID,
        taskDetail = if (state.taskDetail?.taskId == taskID) state.taskDetail else null,
        detailError = null,
        steerBanner = null,
        takeoverBanner = null,
        takeoverQueued = null,
        goalBanner = null,
    ),
)

/** Select a task for `selectTask`: keep matching detail, drop actions/banners/audit. */
internal fun selectedTaskState(state: ClientUiState, taskID: String): ClientUiState = clearedContextAudit(
    state.copy(
        selectedTaskId = taskID,
        taskDetail = if (state.taskDetail?.taskId == taskID) state.taskDetail else null,
        detailError = null,
        decisionBanner = null,
        controlBanner = null,
        steerBanner = null,
        takeoverBanner = null,
        takeoverQueued = null,
        goalBanner = null,
        actionError = null,
    ),
)

/** Clear the selected task, detail, banners and audit state. */
internal fun clearedSelectionState(state: ClientUiState): ClientUiState = clearedContextAudit(
    state.copy(
        selectedTaskId = null,
        taskDetail = null,
        detailError = null,
        isLoadingDetail = false,
        decisionBanner = null,
        controlBanner = null,
        steerBanner = null,
        takeoverBanner = null,
        takeoverQueued = null,
        goalBanner = null,
        actionError = null,
    ),
)

/** Reset detail/action state when the task list screen reappears with no selection. */
internal fun listAppearedState(state: ClientUiState): ClientUiState = state.copy(
    taskDetail = null,
    detailError = null,
    decisionBanner = null,
    controlBanner = null,
    steerBanner = null,
    takeoverBanner = null,
    takeoverQueued = null,
    goalBanner = null,
    actionError = null,
)

/** Apply a created task: select it, clear stale banners/audit and show the notice. */
internal fun createdTaskState(
    state: ClientUiState,
    taskID: String,
    notice: Notice,
): ClientUiState = clearedContextAudit(
    state.copy(
        notice = notice,
        selectedTaskId = taskID,
        taskDetail = null,
        detailError = null,
        decisionBanner = null,
        controlBanner = null,
        steerBanner = null,
        takeoverBanner = null,
        takeoverQueued = null,
        goalBanner = null,
        actionError = null,
    ),
)

/**
 * Apply a freshly fetched task detail, retiring local takeover tracking once
 * the new run is visible or Q1 progress is present. Cross-node Q1 progress is
 * authoritative over the local 202 tracking; a FAILED/BLOCKED or
 * READY/CLAIMED cross takeover also retires the stale local "Takeover queued"
 * banner (same-node keeps its dismissible banner until the user dismisses it).
 */
internal fun applyLoadedDetail(
    state: ClientUiState,
    detail: TaskDetail,
    clock: () -> Long,
): ClientUiState {
    val queued = state.takeoverQueued
    val progressPresent = TakeoverTargetPicker.hasLatestTakeover(detail)
    val progressState = TakeoverTargetPicker.progressState(detail)
    val newRunAppeared = queued != null && (
        queued.taskId != detail.taskId ||
            (!detail.currentRunId.isNullOrEmpty() && detail.currentRunId != queued.fromRunId)
        )
    val clearQueued = newRunAppeared || progressPresent || progressState == "MALFORMED"
    val clearBanner = state.takeoverBanner?.crossNode == true &&
        (progressState == "READY" || progressState == "CLAIMED" || progressState == "FAILED")
    return state.copy(
        taskDetail = detail,
        detailError = null,
        detailUpdatedAt = clock(),
        isLoadingDetail = false,
        takeoverQueued = if (clearQueued) null else state.takeoverQueued,
        takeoverBanner = if (clearBanner) null else state.takeoverBanner,
    )
}
