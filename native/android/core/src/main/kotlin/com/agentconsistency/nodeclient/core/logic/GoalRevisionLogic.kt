package com.agentconsistency.nodeclient.core.logic

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.models.Goal
import com.agentconsistency.nodeclient.core.models.GoalParseException
import com.agentconsistency.nodeclient.core.models.GoalRevisionAccepted
import com.agentconsistency.nodeclient.core.models.GoalRevisionRequest
import com.agentconsistency.nodeclient.core.models.GoalText
import com.agentconsistency.nodeclient.core.models.TaskDetail

/**
 * Editable P3 form state. Prefills the current task revision, current goal
 * version, current goal (without the old digest) and a suggested reason when
 * the latest CORRECTION decision was REPLAN / REQUEST_REVISION; the user must
 * supply/confirm a non-empty reason.
 */
data class GoalRevisionDraft(
    val taskId: String,
    val expectedTaskRev: String,
    val parentGoalVersion: String,
    val reason: String = "",
    val goalText: String,
) {
    companion object {
        /** Prefill from the loaded task snapshot. */
        fun fromTask(task: TaskDetail): GoalRevisionDraft {
            val goal = task.goal?.copy(digest = null) ?: GoalText.sample()
            return GoalRevisionDraft(
                taskId = task.taskId,
                expectedTaskRev = task.rev,
                parentGoalVersion = task.goalVersion,
                reason = suggestedReason(task),
                goalText = GoalText.prettyJson(goal),
            )
        }

        /**
         * Suggested reason matching the web client: only a recorded
         * REPLAN / REQUEST_REVISION CORRECTION decision suggests one; otherwise
         * the user supplies the reason.
         */
        fun suggestedReason(task: TaskDetail): String {
            val latestCorrection = task.approvals.firstOrNull { it.kind == "CORRECTION" }
            if (latestCorrection == null || latestCorrection.state != "DECIDED") return ""
            return when (latestCorrection.choice) {
                "REPLAN" -> "Replan requested via correction approval"
                "REQUEST_REVISION" -> "Revision requested via correction approval"
                else -> ""
            }
        }
    }
}

data class GoalRevisionPreparation(
    val taskId: String,
    val request: GoalRevisionRequest,
    val idempotencyKey: String,
    val goal: Goal,
)

data class GoalRevisionOutcome(
    val tone: PresentationTone,
    val title: String,
    val message: String,
    val accepted: GoalRevisionAccepted,
    val previousGoalVersion: String?,
)

/** Result of a P3 attempt, surfaced to the revise-goal editor. */
sealed interface GoalRevisionResult {
    data class Success(val outcome: GoalRevisionOutcome) : GoalRevisionResult

    data class Failure(
        val failure: MutationFailure,
        /** Task snapshot after a conflict refresh, when one was performed. */
        val refreshedTask: TaskDetail? = null,
    ) : GoalRevisionResult
}

/**
 * Pure planning, validation, idempotency and failure mapping for P3 goal
 * revision. Mirrors the web/iOS semantics:
 * - only `HOLDING` / `WAITING_DECISION` tasks are eligible;
 * - `expectedTaskRev` / `parentGoalVersion` are sent to the server, which
 *   rejects stale snapshots with `REV_CONFLICT` / `GOAL_VERSION_CONFLICT`;
 * - a successful revision supersedes pending approvals, expires in-flight
 *   commands, raises `goalVersion`, and queues `START_RUN` for the next run;
 * - nothing is marked revised locally until the server accepts and the task
 *   is refreshed; the new run/epoch is never claimed until the node claims
 *   `START_RUN` and the refreshed task shows it.
 */
object GoalRevisionPlanner {
    val revisionPhases: Set<String> = setOf("HOLDING", "WAITING_DECISION")

    fun canRevise(task: TaskDetail): Boolean = task.phase in revisionPhases

    fun draft(task: TaskDetail): GoalRevisionDraft = GoalRevisionDraft.fromTask(task)

    /** Human-readable reason when P3 is not available in the current phase. */
    fun unavailableReason(task: TaskDetail): String? {
        if (canRevise(task)) return null
        return "Goal revision (P3) requires HOLDING or WAITING_DECISION (current phase ${task.phase})."
    }

    /**
     * All form-level issues. Phase is checked against the loaded task; stale
     * revision/goal-version values are *not* rejected locally so the server
     * returns explicit `REV_CONFLICT` / `GOAL_VERSION_CONFLICT` conflicts that
     * the editor surfaces as conflict notices before refreshing.
     */
    fun validate(task: TaskDetail, draft: GoalRevisionDraft): List<String> {
        val issues = mutableListOf<String>()

        if (!canRevise(task)) {
            issues += "Goal revision requires HOLDING or WAITING_DECISION (current phase ${task.phase}). Refresh the task."
        }
        val draftTaskId = MutationSupport.trimmed(draft.taskId)
        if (draftTaskId.isNotEmpty() && draftTaskId != task.taskId) {
            issues += "Draft task id does not match the loaded task."
        }
        if (!MutationSupport.isNonNegativeInteger(draft.expectedTaskRev)) {
            issues += "Expected task rev must be a non-negative integer."
        }
        if (MutationSupport.trimmed(draft.parentGoalVersion).isEmpty()) {
            issues += "Parent goal version is required."
        } else if (MutationSupport.containsControlCharacters(draft.parentGoalVersion)) {
            issues += "Parent goal version must not contain control characters."
        }
        if (MutationSupport.trimmed(draft.reason).isEmpty()) {
            issues += "A reason is required to revise the goal."
        } else if (MutationSupport.containsControlCharacters(draft.reason, allowNewlines = true)) {
            issues += "Reason must not contain control characters."
        }

        if (MutationSupport.trimmed(draft.goalText).isEmpty()) {
            issues += "Goal JSON must not be empty."
        } else {
            try {
                GoalText.parse(draft.goalText)
            } catch (error: GoalParseException) {
                when (error) {
                    is GoalParseException.Validation -> issues += error.issues
                    is GoalParseException.Empty -> issues += "Goal JSON must not be empty."
                    is GoalParseException.InvalidJson -> issues += error.message ?: "Goal JSON is invalid."
                }
            } catch (error: Exception) {
                issues += "Goal JSON is invalid: ${error.message ?: "unexpected error"}"
            }
        }
        return issues
    }

    /** Build the validated P3 request and deterministic idempotency key. */
    fun prepare(task: TaskDetail, draft: GoalRevisionDraft): GoalRevisionPreparation {
        val issues = validate(task, draft)
        if (issues.isNotEmpty()) {
            throw ClientError.invalidRequest(issues.joinToString(" "))
        }
        val goal = GoalText.parse(draft.goalText)
        val request = GoalRevisionRequest(
            expectedTaskRev = MutationSupport.trimmed(draft.expectedTaskRev),
            parentGoalVersion = MutationSupport.trimmed(draft.parentGoalVersion),
            goal = goal,
            reason = MutationSupport.trimmed(draft.reason),
        )
        return GoalRevisionPreparation(
            taskId = task.taskId,
            request = request,
            idempotencyKey = idempotencyKey(task.taskId, request),
            goal = goal,
        )
    }

    /**
     * Deterministic key for an identical P3 payload: retrying the same
     * snapshot/goal/reason replays safely; any payload change produces a new
     * key, and reusing a key with a changed payload yields `KEY_REUSED`.
     */
    fun idempotencyKey(taskId: String, request: GoalRevisionRequest): String {
        val digest = MutationSupport.fnv1a64Hex(MutationSupport.canonicalGoalRevisionPayload(request))
        return "androidclient-goal:${taskId.trim()}:${request.expectedTaskRev}:${request.parentGoalVersion}:$digest"
    }

    /**
     * Server-confirmed outcome. The new goal version is accepted and a
     * `START_RUN` command is queued; the task is `QUEUED` until the node claims
     * it (creating the next run/epoch), so this never claims a run started.
     * The caller must refresh detail and list afterwards.
     */
    fun outcome(accepted: GoalRevisionAccepted): GoalRevisionOutcome {
        val previous = accepted.previousGoalVersion ?: "?"
        val message = if (accepted.phase == "QUEUED") {
            "Task rev ${accepted.taskRev}, phase QUEUED: START_RUN command ${accepted.commandId} queued. " +
                "Previous goal v$previous; pending approvals were superseded and in-flight commands expired. " +
                "The node will start a new run at goal v${accepted.goalVersion}; the new run/epoch exists only after the node claims START_RUN."
        } else {
            "Task rev ${accepted.taskRev}, phase ${accepted.phase}: START_RUN command ${accepted.commandId} queued for goal v${accepted.goalVersion} " +
                "(previous v$previous). Refresh to follow the new run; no run is marked started until the node claims START_RUN."
        }
        return GoalRevisionOutcome(
            tone = PresentationTone.SUCCESS,
            title = "Goal revised to v${accepted.goalVersion}",
            message = message,
            accepted = accepted,
            previousGoalVersion = accepted.previousGoalVersion,
        )
    }

    /**
     * Map P3/server errors to explicit conflict notices. `REV_CONFLICT`,
     * `GOAL_VERSION_CONFLICT`, `INVALID_TASK_STATE` and `KEY_REUSED` request a
     * refresh; `FORBIDDEN` does not.
     */
    fun failure(error: ClientError): MutationFailure {
        val code = error.code.orEmpty()
        val title = "Goal not revised"
        return when (code) {
            "REV_CONFLICT" -> MutationFailure(
                title = title,
                message = "Conflict (REV_CONFLICT): the task revision changed. The task has been refreshed; review the current revision and submit again.",
                code = code,
                shouldRefresh = true,
            )

            "GOAL_VERSION_CONFLICT" -> MutationFailure(
                title = title,
                message = "Conflict (GOAL_VERSION_CONFLICT): the parent goal version is not the current version. The task has been refreshed; review the current goal and submit again.",
                code = code,
                shouldRefresh = true,
            )

            "INVALID_TASK_STATE" -> MutationFailure(
                title = title,
                message = "Goal revision is not allowed in the current task state (INVALID_TASK_STATE). The task has been refreshed; revision requires HOLDING or WAITING_DECISION.",
                code = code,
                shouldRefresh = true,
            )

            "KEY_REUSED" -> MutationFailure(
                title = title,
                message = "Conflict (KEY_REUSED): the idempotency key was reused with a different payload. The task has been refreshed; review and submit again.",
                code = code,
                shouldRefresh = true,
            )

            "FORBIDDEN" -> MutationFailure(
                title = title,
                message = "Not authorized to revise this task's goal (FORBIDDEN): ${error.message}",
                hint = error.recoverySuggestion,
                code = code,
                shouldRefresh = false,
            )

            "RUN_NOT_FOUND", "NO_NODE_TARGET" -> MutationFailure(
                title = title,
                message = error.userFacingMessage,
                hint = "The task has been refreshed; check the current phase and execution node.",
                code = code,
                shouldRefresh = true,
            )

            else -> MutationFailure(
                title = title,
                message = error.userFacingMessage,
                hint = error.recoverySuggestion,
                code = error.code,
                shouldRefresh = error.isStaleConflict,
            )
        }
    }

    /**
     * After a conflict refresh, update only the optimistic-concurrency guards
     * (`expectedTaskRev`, `parentGoalVersion`) from the refreshed task. The
     * user's edited goal text and reason are **never** overwritten.
     */
    fun syncSnapshotAfterConflict(draft: GoalRevisionDraft, refreshedTask: TaskDetail): GoalRevisionDraft {
        if (refreshedTask.taskId != draft.taskId) return draft
        return draft.copy(
            expectedTaskRev = refreshedTask.rev,
            parentGoalVersion = refreshedTask.goalVersion,
        )
    }

    /**
     * Reset the goal text to the refreshed task's current goal (digest
     * stripped) and sync the snapshot guards; the reason is kept unless
     * [resetReason] is true. Used only by an explicit user action.
     */
    fun resetGoalFromTask(
        draft: GoalRevisionDraft,
        refreshedTask: TaskDetail,
        resetReason: Boolean = false,
    ): GoalRevisionDraft {
        if (refreshedTask.taskId != draft.taskId) return draft
        val goal = refreshedTask.goal?.copy(digest = null) ?: GoalText.sample()
        return draft.copy(
            expectedTaskRev = refreshedTask.rev,
            parentGoalVersion = refreshedTask.goalVersion,
            goalText = GoalText.prettyJson(goal),
            reason = if (resetReason) GoalRevisionDraft.suggestedReason(refreshedTask) else draft.reason,
        )
    }
}
