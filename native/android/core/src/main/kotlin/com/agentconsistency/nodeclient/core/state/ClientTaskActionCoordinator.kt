package com.agentconsistency.nodeclient.core.state

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.logic.ControlKind
import com.agentconsistency.nodeclient.core.logic.ControlOutcome
import com.agentconsistency.nodeclient.core.logic.CreateResult
import com.agentconsistency.nodeclient.core.logic.DecisionOutcome
import com.agentconsistency.nodeclient.core.logic.GoalRevisionDraft
import com.agentconsistency.nodeclient.core.logic.GoalRevisionPlanner
import com.agentconsistency.nodeclient.core.logic.GoalRevisionResult
import com.agentconsistency.nodeclient.core.logic.MutationFailure
import com.agentconsistency.nodeclient.core.logic.PresentationTone
import com.agentconsistency.nodeclient.core.logic.TaskCreateDraft
import com.agentconsistency.nodeclient.core.models.Approval
import com.agentconsistency.nodeclient.core.models.GoalParseException
import com.agentconsistency.nodeclient.core.models.TaskDetail
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update

/**
 * Task-level write orchestration: P2 creation, A3 decisions, P4 control
 * commands and P3 goal revisions.
 *
 * Every write is followed by an authoritative task/list (and, where relevant,
 * audit) re-fetch; no success, cancellation or phase change is shown
 * optimistically. Local validation/gating rejects before any network call.
 */
internal class ClientTaskActionCoordinator(
    private val context: ClientControllerContext,
    private val refresh: ClientTaskQueryCoordinator,
) {
    private val _state: MutableStateFlow<ClientUiState> get() = context.state

    suspend fun createTask(draft: TaskCreateDraft): CreateResult {
        val service = context.makeService()
            ?: return CreateResult.Failure("Sign in and apply a valid configuration before creating a task.")
        if (_state.value.isCreating) {
            return CreateResult.Failure("A task creation is already in progress.")
        }
        _state.update { it.copy(isCreating = true) }
        try {
            val created = service.createTask(draft, _state.value.taskTools)
            _state.update {
                createdTaskState(
                    it,
                    created.accepted.taskId,
                    Notice(
                        tone = PresentationTone.SUCCESS,
                        title = "Task created",
                        message = "Created ${created.accepted.taskId} (command ${created.accepted.commandId}, phase ${created.accepted.phase}).",
                    ),
                )
            }
            refresh.refreshAll(silent = false)
            return CreateResult.Success(created)
        } catch (error: GoalParseException) {
            return CreateResult.Failure(
                message = error.message ?: "Goal JSON is invalid.",
                goalIssues = error.issues.ifEmpty { listOf(error.message ?: "Goal JSON is invalid.") },
                code = null,
            )
        } catch (error: CancellationException) {
            throw error
        } catch (error: ClientError) {
            if (context.handleUnauthenticatedIfNeeded(error)) {
                return CreateResult.Failure(error.userFacingMessage, code = error.code)
            }
            val hint = error.recoverySuggestion?.let { " $it" }.orEmpty()
            return CreateResult.Failure(error.userFacingMessage + hint, code = error.code)
        } catch (error: Exception) {
            return CreateResult.Failure(error.message ?: "Task creation failed.")
        } finally {
            _state.update { it.copy(isCreating = false) }
        }
    }

    /** Implementation of [ClientController.decide]. */
    suspend fun decide(approval: Approval, choice: String, reason: String?) {
        val service = context.makeService()
        if (service == null) {
            _state.update {
                it.copy(
                    actionError = ActionError(
                        title = "Sign in required",
                        message = "No active session is available.",
                        hint = "Sign in and refresh the task.",
                    ),
                )
            }
            return
        }
        if (_state.value.decisionInFlight != null || _state.value.goalRevisionInFlight) return
        _state.update {
            it.copy(
                decisionInFlight = "${approval.approvalId}:$choice",
                decisionBanner = null,
                steerBanner = null,
                goalBanner = null,
                actionError = null,
            )
        }
        try {
            val outcome: DecisionOutcome = service.decide(approval = approval, choice = choice, reason = reason)
            refresh.refreshTaskAndList(service, approval.taskId ?: _state.value.selectedTaskId)
            _state.update { it.copy(decisionBanner = outcome) }
        } catch (error: CancellationException) {
            throw error
        } catch (error: ClientError) {
            if (context.handleUnauthenticatedIfNeeded(error)) return
            _state.update {
                it.copy(
                    actionError = ActionError(
                        title = "Decision not recorded",
                        message = error.userFacingMessage,
                        hint = error.recoverySuggestion,
                    ),
                )
            }
            if (error.isStaleConflict) {
                refresh.refreshTaskAndList(service, approval.taskId ?: _state.value.selectedTaskId)
            }
        } catch (error: Exception) {
            _state.update {
                it.copy(
                    actionError = ActionError(
                        title = "Decision not recorded",
                        message = error.message ?: "Unexpected error while submitting the decision.",
                        hint = null,
                    ),
                )
            }
        } finally {
            _state.update { it.copy(decisionInFlight = null) }
        }
    }

    /** Implementation of [ClientController.requestControl]. */
    suspend fun requestControl(
        task: TaskDetail,
        kind: ControlKind,
        reason: String? = null,
        retry: Boolean = false,
    ) {
        val service = context.makeService()
        if (service == null) {
            _state.update {
                it.copy(
                    actionError = ActionError(
                        title = "Sign in required",
                        message = "No active session is available.",
                        hint = "Sign in and refresh the task.",
                    ),
                )
            }
            return
        }
        if (_state.value.controlInFlight != null || _state.value.goalRevisionInFlight || _state.value.steerInFlight) return
        _state.update {
            it.copy(
                controlInFlight = "${task.taskId}:${kind.wire}:${if (retry) "retry" else "new"}",
                controlBanner = null,
                steerBanner = null,
                goalBanner = null,
                actionError = null,
            )
        }
        try {
            val outcome: ControlOutcome = service.requestControl(
                task = task,
                kind = kind,
                reason = reason,
                retry = retry,
            )
            refresh.refreshTaskAndList(service, task.taskId)
            _state.update { it.copy(controlBanner = outcome) }
        } catch (error: CancellationException) {
            throw error
        } catch (error: ClientError) {
            if (context.handleUnauthenticatedIfNeeded(error)) return
            _state.update {
                it.copy(
                    actionError = ActionError(
                        title = "Control not queued",
                        message = error.userFacingMessage,
                        hint = error.recoverySuggestion,
                    ),
                )
            }
            val refreshCodes = setOf("CONTROL_IN_PROGRESS", "CONTROL_NOT_RETRYABLE")
            if (error.isStaleConflict || error.code in refreshCodes) {
                refresh.refreshTaskAndList(service, task.taskId)
            }
        } catch (error: Exception) {
            _state.update {
                it.copy(
                    actionError = ActionError(
                        title = "Control not queued",
                        message = error.message ?: "Unexpected error while requesting the control.",
                        hint = null,
                    ),
                )
            }
        } finally {
            _state.update { it.copy(controlInFlight = null) }
        }
    }

    /** Implementation of [ClientController.retryOutputApply]. */
    suspend fun retryOutputApply(task: TaskDetail) {
        val service = context.makeService()
        if (service == null) {
            _state.update {
                it.copy(
                    actionError = ActionError(
                        title = "Sign in required",
                        message = "No active session is available.",
                        hint = "Sign in and refresh the task.",
                    ),
                )
            }
            return
        }
        if (_state.value.isWriteInFlight) return
        _state.update {
            it.copy(
                outputApplyRetryInFlight = true,
                actionError = null,
            )
        }
        try {
            service.retryOutputApply(task)
            refresh.refreshTaskAndList(service, task.taskId)
        } catch (error: CancellationException) {
            throw error
        } catch (error: ClientError) {
            if (context.handleUnauthenticatedIfNeeded(error)) return
            _state.update {
                it.copy(
                    actionError = ActionError(
                        title = "Apply retry not queued",
                        message = error.userFacingMessage,
                        hint = error.recoverySuggestion,
                    ),
                )
            }
            val refreshCodes = setOf("OUTPUT_APPLY_NOT_RETRYABLE", "OUTPUT_APPLY_IN_PROGRESS")
            if (error.isStaleConflict || error.code in refreshCodes) {
                refresh.refreshTaskAndList(service, task.taskId)
            }
        } catch (error: Exception) {
            _state.update {
                it.copy(
                    actionError = ActionError(
                        title = "Apply retry not queued",
                        message = error.message ?: "Unexpected error while requesting the apply retry.",
                        hint = null,
                    ),
                )
            }
        } finally {
            _state.update { it.copy(outputApplyRetryInFlight = false) }
        }
    }

    /** Implementation of [ClientController.reviseGoal]. */
    suspend fun reviseGoal(draft: GoalRevisionDraft): GoalRevisionResult {
        val service = context.makeService()
            ?: return GoalRevisionResult.Failure(
                MutationFailure(title = "Goal not revised", message = "Sign in and apply a valid configuration first."),
            )
        val snapshot = _state.value
        if (snapshot.goalRevisionInFlight || snapshot.controlInFlight != null || snapshot.steerInFlight || snapshot.decisionInFlight != null || snapshot.isCreating) {
            return GoalRevisionResult.Failure(
                MutationFailure(
                    title = "Goal not revised",
                    message = "Another task action is already in progress. Wait for it to finish, then submit again.",
                ),
            )
        }
        val task = snapshot.taskDetail
        if (task == null || task.taskId != draft.taskId) {
            return GoalRevisionResult.Failure(
                MutationFailure(title = "Goal not revised", message = "Load the task before revising its goal."),
            )
        }
        val validation = GoalRevisionPlanner.validate(task, draft)
        if (validation.isNotEmpty()) {
            return GoalRevisionResult.Failure(
                MutationFailure(
                    title = "Goal not revised",
                    message = validation.joinToString(" "),
                    shouldRefresh = false,
                ),
            )
        }
        _state.update {
            it.copy(
                goalRevisionInFlight = true,
                goalBanner = null,
                actionError = null,
                decisionBanner = null,
                controlBanner = null,
            )
        }
        try {
            val outcome = service.reviseGoal(task = task, draft = draft)
            refresh.loadDetail(using = service, taskID = draft.taskId, showLoading = false, refreshAudit = true)
            refresh.loadTasks(using = service, showLoading = false)
            _state.update { it.copy(goalBanner = outcome) }
            return GoalRevisionResult.Success(outcome)
        } catch (error: CancellationException) {
            throw error
        } catch (error: ClientError) {
            if (context.handleUnauthenticatedIfNeeded(error)) {
                return GoalRevisionResult.Failure(
                    MutationFailure(
                        title = "Goal not revised",
                        message = error.userFacingMessage,
                        hint = error.recoverySuggestion,
                        code = error.code,
                        shouldRefresh = false,
                    ),
                )
            }
            val failure = GoalRevisionPlanner.failure(error)
            var refreshedTask: TaskDetail? = null
            if (failure.shouldRefresh) {
                refresh.loadDetail(using = service, taskID = draft.taskId, showLoading = false, refreshAudit = false)
                refresh.loadTasks(using = service, showLoading = false)
                refreshedTask = _state.value.taskDetail?.takeIf { it.taskId == draft.taskId }
            }
            return GoalRevisionResult.Failure(failure = failure, refreshedTask = refreshedTask)
        } catch (error: Exception) {
            return GoalRevisionResult.Failure(
                MutationFailure(
                    title = "Goal not revised",
                    message = error.message ?: "Unexpected error while revising the goal.",
                ),
            )
        } finally {
            _state.update { it.copy(goalRevisionInFlight = false) }
        }
    }
}
