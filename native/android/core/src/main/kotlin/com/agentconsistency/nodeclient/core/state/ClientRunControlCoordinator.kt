package com.agentconsistency.nodeclient.core.state

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.logic.MutationFailure
import com.agentconsistency.nodeclient.core.logic.SteerPlanner
import com.agentconsistency.nodeclient.core.logic.SteerResult
import com.agentconsistency.nodeclient.core.logic.TakeoverPlanner
import com.agentconsistency.nodeclient.core.logic.TakeoverTargetPicker
import com.agentconsistency.nodeclient.core.models.NodeInfo
import com.agentconsistency.nodeclient.core.models.TakeoverResult
import com.agentconsistency.nodeclient.core.models.TaskDetail
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update

/**
 * Run-level P4/P6 write orchestration: soft `STEER_RUN` instructions and
 * same-node/cross-node run takeover.
 *
 * Both actions gate locally before any network call, re-fetch the
 * authoritative task/list after HTTP 202 and only report queued outcomes (never
 * delivery or completion); the refreshed server projection is always source of
 * truth for receipts and takeover progress.
 */
internal class ClientRunControlCoordinator(
    private val context: ClientControllerContext,
    private val refresh: ClientTaskQueryCoordinator,
    private val discovery: ClientDiscoveryCoordinator,
) {
    private val _state: MutableStateFlow<ClientUiState> get() = context.state

    // MARK: - P4 STEER_RUN (soft active-turn steer)

    /** Implementation of [ClientController.requestSteer]. */
    suspend fun requestSteer(
        task: TaskDetail,
        instruction: String?,
        reason: String? = null,
    ): SteerResult {
        val service = context.makeService()
            ?: return SteerResult.Failure(
                MutationFailure(title = "Steer not sent", message = "Sign in and apply a valid configuration first."),
            )
        val snapshot = _state.value
        if (snapshot.steerInFlight || snapshot.controlInFlight != null || snapshot.goalRevisionInFlight ||
            snapshot.decisionInFlight != null || snapshot.isCreating
        ) {
            return SteerResult.Failure(
                MutationFailure(
                    title = "Steer not sent",
                    message = "Another task action is already in progress. Wait for it to finish, then send the steer again.",
                ),
            )
        }
        val loaded = snapshot.taskDetail
        if (loaded == null || loaded.taskId != task.taskId) {
            return SteerResult.Failure(
                MutationFailure(title = "Steer not sent", message = "Load the task before sending a steer instruction."),
            )
        }
        val plan = try {
            SteerPlanner.prepare(task = task, rawInstruction = instruction, reason = reason)
        } catch (error: ClientError) {
            return SteerResult.Failure(failure = SteerPlanner.localFailure(error), refreshedTask = loaded)
        }

        _state.update {
            it.copy(
                steerInFlight = true,
                steerBanner = null,
                controlBanner = null,
                actionError = null,
            )
        }
        try {
            val outcome = service.requestSteer(
                task = task,
                instruction = plan.instruction,
                reason = plan.reason,
            )
            refresh.refreshTaskAndList(service, task.taskId)
            _state.update { it.copy(steerBanner = outcome) }
            return SteerResult.Success(outcome = outcome, refreshedTask = _state.value.taskDetail)
        } catch (error: CancellationException) {
            throw error
        } catch (error: ClientError) {
            if (context.handleUnauthenticatedIfNeeded(error)) {
                return SteerResult.Failure(
                    failure = MutationFailure(
                        title = "Steer not sent",
                        message = error.userFacingMessage,
                        hint = error.recoverySuggestion,
                        code = error.code,
                    ),
                )
            }
            val failure = SteerPlanner.failure(error)
            _state.update {
                it.copy(
                    actionError = ActionError(
                        title = failure.title,
                        message = failure.message,
                        hint = failure.hint,
                    ),
                )
            }
            var refreshed: TaskDetail? = _state.value.taskDetail
            if (failure.shouldRefresh) {
                refresh.refreshTaskAndList(service, task.taskId)
                refreshed = _state.value.taskDetail
            }
            return SteerResult.Failure(failure = failure, refreshedTask = refreshed)
        } catch (error: Exception) {
            val failure = MutationFailure(
                title = "Steer not sent",
                message = error.message ?: "Unexpected error while sending the steer instruction.",
                hint = null,
            )
            _state.update {
                it.copy(actionError = ActionError(title = failure.title, message = failure.message, hint = null))
            }
            return SteerResult.Failure(failure = failure)
        } finally {
            _state.update { it.copy(steerInFlight = false) }
        }
    }

    // MARK: - P6 run takeover (same-node fork / cross-node bundle relay)

    /** Implementation of [ClientController.requestTakeover]. */
    suspend fun requestTakeover(
        task: TaskDetail,
        reason: String?,
        targetNodeId: String? = null,
    ): TakeoverResult {
        val service = context.makeService()
            ?: return TakeoverResult.Failure(
                MutationFailure(title = "Takeover not queued", message = "Sign in and apply a valid configuration first."),
            )
        val snapshot = _state.value
        if (snapshot.takeoverInFlight || snapshot.controlInFlight != null || snapshot.steerInFlight ||
            snapshot.goalRevisionInFlight || snapshot.decisionInFlight != null || snapshot.isCreating
        ) {
            return TakeoverResult.Failure(
                MutationFailure(
                    title = "Takeover not queued",
                    message = "Another task action is already in progress. Wait for it to finish, then try takeover again.",
                ),
            )
        }
        val loaded = snapshot.taskDetail
        if (loaded == null || loaded.taskId != task.taskId) {
            return TakeoverResult.Failure(
                MutationFailure(title = "Takeover not queued", message = "Load the task before starting a takeover."),
            )
        }
        if (TakeoverPlanner.effectiveQueued(task, snapshot.takeoverQueued) != null) {
            return TakeoverResult.Failure(
                MutationFailure(
                    title = "Takeover not queued",
                    message = "A takeover is already queued and awaiting the new START_RUN; wait for the task to refresh.",
                ),
                refreshedTask = loaded,
            )
        }
        val preEval = TakeoverPlanner.evaluate(task, queued = snapshot.takeoverQueued)
        if (preEval.takeoverInProgress) {
            return TakeoverResult.Failure(
                MutationFailure(
                    title = "Takeover not queued",
                    message = "A cross-node takeover is already in progress; wait for the task to reach READY/CLAIMED or FAILED.",
                ),
                refreshedTask = loaded,
            )
        }
        val targetNode: NodeInfo? = targetNodeId
            ?.trim()
            ?.takeIf { it.isNotEmpty() }
            ?.let { id ->
                if (snapshot.nodesProjectId == task.projectId) snapshot.nodes.firstOrNull { it.nodeId.trim() == id } else null
            }
        val plan = try {
            TakeoverPlanner.prepare(
                task = task,
                rawReason = reason,
                targetNodeId = targetNodeId,
                targetNode = targetNode,
            )
        } catch (error: ClientError) {
            return TakeoverResult.Failure(
                failure = TakeoverPlanner.localFailure(error),
                refreshedTask = loaded,
            )
        }

        _state.update {
            it.copy(
                takeoverInFlight = true,
                takeoverBanner = null,
                controlBanner = null,
                steerBanner = null,
                actionError = null,
            )
        }
        try {
            val outcome = service.requestTakeover(
                task = task,
                reason = plan.reason,
                targetNodeId = plan.targetNodeId,
                targetNode = targetNode,
            )
            refresh.refreshTaskAndList(service, task.taskId)
            val refreshed = _state.value.taskDetail
            val newRunAppeared = refreshed != null && refreshed.taskId == outcome.taskId &&
                !refreshed.currentRunId.isNullOrEmpty() && refreshed.currentRunId != outcome.fromRunId
            val progressPresent = refreshed?.let { TakeoverTargetPicker.hasLatestTakeover(it) } == true
            _state.update {
                it.copy(
                    takeoverBanner = outcome,
                    takeoverQueued = if (newRunAppeared || progressPresent) null else outcome,
                )
            }
            return TakeoverResult.Success(outcome = outcome, refreshedTask = refreshed)
        } catch (error: CancellationException) {
            throw error
        } catch (error: ClientError) {
            if (context.handleUnauthenticatedIfNeeded(error)) {
                return TakeoverResult.Failure(
                    failure = MutationFailure(
                        title = "Takeover not queued",
                        message = error.userFacingMessage,
                        hint = error.recoverySuggestion,
                        code = error.code,
                    ),
                )
            }
            val failure = TakeoverPlanner.failure(error)
            _state.update {
                it.copy(
                    actionError = ActionError(
                        title = failure.title,
                        message = failure.message,
                        hint = failure.hint,
                    ),
                )
            }
            var refreshed: TaskDetail? = _state.value.taskDetail
            if (failure.shouldRefresh) {
                refresh.refreshTaskAndList(service, task.taskId)
                if (failure.code == "TARGET_NODE_UNAVAILABLE") {
                    discovery.loadNodes(projectID = task.projectId)
                }
                refreshed = _state.value.taskDetail
            }
            return TakeoverResult.Failure(failure = failure, refreshedTask = refreshed)
        } catch (error: Exception) {
            val failure = MutationFailure(
                title = "Takeover not queued",
                message = error.message ?: "Unexpected error while queuing the takeover.",
                hint = null,
            )
            _state.update {
                it.copy(actionError = ActionError(title = failure.title, message = failure.message, hint = null))
            }
            return TakeoverResult.Failure(failure = failure)
        } finally {
            _state.update { it.copy(takeoverInFlight = false) }
        }
    }
}
