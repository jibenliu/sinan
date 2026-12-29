package com.agentconsistency.nodeclient.core.logic

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.api.displayText
import com.agentconsistency.nodeclient.core.models.ControlCommand
import com.agentconsistency.nodeclient.core.models.TaskCommandAccepted
import com.agentconsistency.nodeclient.core.models.TaskCommandRequest
import com.agentconsistency.nodeclient.core.models.TaskDetail

/**
 * P4 hard control command kinds accepted by the coordinator. Soft
 * active-turn `STEER_RUN` is separate (see [SteerPlanner]) and is never part
 * of stop/cancel/replan options or stop-retry eligibility.
 */
enum class ControlKind(val wire: String, val label: String) {
    REQUEST_STOP("REQUEST_STOP", "Request stop"),
    CANCEL_RUN("CANCEL_RUN", "Cancel run"),
    REQUEST_REPLAN("REQUEST_REPLAN", "Replan");

    companion object {
        fun fromWire(value: String): ControlKind? = entries.firstOrNull { it.wire == value }
    }
}

data class ControlOption(
    val kind: ControlKind,
    val label: String,
    val detail: String,
    val isDestructive: Boolean,
    val confirmationTitle: String,
    val confirmationMessage: String,
    val isRetry: Boolean,
)

/** Reasons why a STOPPING task can (or cannot) retry a degraded stop/cancel. */
data class StoppingRetryContext(
    val runId: String,
    val epoch: String,
    val latestControl: ControlCommand?,
)

data class ControlPlan(
    val request: TaskCommandRequest,
    val idempotencyKey: String,
    val kind: ControlKind,
    val isRetry: Boolean,
)

/** Server-confirmed control request outcome (HTTP 202 means queued, not applied). */
data class ControlOutcome(
    val taskId: String?,
    val commandId: String,
    val kind: ControlKind,
    val status: String,
    val taskPhase: String?,
    val taskRev: String?,
    val tone: PresentationTone,
    val title: String,
    val message: String,
)

/**
 * P4 task-control planning and STOPPING-retry gating, mirroring the
 * coordinator contract and the web/iOS clients:
 *
 * - `REQUEST_STOP` / `CANCEL_RUN` move a stoppable task (with a current run)
 *   to `STOPPING`; `CANCELLED` is only shown after an `APPLIED` node receipt.
 * - `REQUEST_REPLAN` is available from `HOLDING` / `WAITING_DECISION` only.
 * - While `STOPPING`, a retry `REQUEST_STOP`/`CANCEL_RUN` is available only
 *   when no control is in flight (`PENDING`/`DELIVERED`/`ACCEPTED`) and the
 *   latest control is absent or terminal degraded (`UNSUPPORTED`/`REJECTED`/
 *   `UNKNOWN`/`EXPIRED`). Each retry uses a new idempotency key derived from
 *   the latest control; transient replays of the same attempt reuse it.
 * - No optimistic phase changes: the caller refreshes the task after 202.
 */
object ControlPlanner {
    val stoppablePhases: Set<String> = setOf(
        "PREPARING",
        "RUNNING",
        "HOLDING",
        "WAITING_DECISION",
        "CORRECTING",
        "VERIFYING",
        "AWAITING_ACCEPTANCE",
    )
    val replanPhases: Set<String> = setOf("HOLDING", "WAITING_DECISION")
    val inFlightStatuses: Set<String> = setOf("PENDING", "DELIVERED", "ACCEPTED")
    val degradedStatuses: Set<String> = setOf("UNSUPPORTED", "REJECTED", "UNKNOWN", "EXPIRED")

    /**
     * Hard control kinds (stop/cancel/replan). A soft `STEER_RUN` command is
     * never treated as a hard control for stop-retry or in-flight gating.
     */
    val hardControlKinds: Set<String> = setOf("REQUEST_STOP", "CANCEL_RUN", "REQUEST_REPLAN")

    /** The latest hard control command on the task, ignoring any soft `STEER_RUN`. */
    fun hardControl(task: TaskDetail): ControlCommand? =
        task.latestControlCommand?.takeIf { it.kind in hardControlKinds }

    /**
     * Epoch of the current run: `currentRunEpoch` from Q1, or, for older
     * projections, the `epoch` bound fact of a current-run approval.
     */
    fun runEpoch(task: TaskDetail): String? {
        val runId = task.currentRunId?.trim().orEmpty()
        if (runId.isEmpty()) return null
        task.currentRunEpoch?.trim()?.takeIf { it.isNotEmpty() }?.let { return it }
        for (approval in task.approvals) {
            val facts = approval.boundFacts ?: continue
            val factsRunId = facts["runId"]?.let { it.displayText() }?.trim()
            if (factsRunId != runId) continue
            val epoch = facts["epoch"]?.let { it.displayText() }?.trim()
            if (!epoch.isNullOrEmpty()) return epoch
        }
        return null
    }

    /**
     * Returns the retry context when the task is `STOPPING` and a fresh
     * stop/cancel may be queued, otherwise `null`.
     */
    fun retryableStoppingContext(task: TaskDetail): StoppingRetryContext? {
        if (task.phase != "STOPPING") return null
        val runId = task.currentRunId?.trim().orEmpty()
        if (runId.isEmpty()) return null
        val epoch = runEpoch(task) ?: return null
        // STEER_RUN commands are ignored for stop-retry eligibility: only
        // REQUEST_STOP / CANCEL_RUN / REQUEST_REPLAN count as hard controls.
        val control = hardControl(task)
        if (control != null && control.status in inFlightStatuses) return null
        if (control != null && control.status !in degradedStatuses) return null
        return StoppingRetryContext(runId = runId, epoch = epoch, latestControl = control)
    }

    /** Control kinds available for the current task snapshot (excluding retries). */
    fun normalControlKinds(task: TaskDetail): List<ControlKind> {
        if (task.phase == "STOPPING") return emptyList()
        if (task.currentRunId.isNullOrBlank() || runEpoch(task) == null) return emptyList()
        val kinds = mutableListOf<ControlKind>()
        if (task.phase in stoppablePhases) {
            kinds += ControlKind.REQUEST_STOP
            kinds += ControlKind.CANCEL_RUN
        }
        if (task.phase in replanPhases) {
            kinds += ControlKind.REQUEST_REPLAN
        }
        return kinds
    }

    /** Retry controls available while STOPPING after a degraded receipt. */
    fun retryControlKinds(task: TaskDetail): List<ControlKind> =
        if (retryableStoppingContext(task) != null) {
            listOf(ControlKind.REQUEST_STOP, ControlKind.CANCEL_RUN)
        } else {
            emptyList()
        }

    fun options(task: TaskDetail): List<ControlOption> {
        val retryContext = retryableStoppingContext(task)
        if (retryContext != null) {
            return listOf(
                retryOption(ControlKind.REQUEST_STOP, retryContext),
                retryOption(ControlKind.CANCEL_RUN, retryContext),
            )
        }
        return normalControlKinds(task).map { kind -> normalOption(kind) }
    }

    /** Human-readable explanation when [options] is empty. */
    fun unavailableReason(task: TaskDetail): String? {
        if (options(task).isNotEmpty()) return null
        if (task.phase == "STOPPING") {
            val latest = hardControl(task)
            return when {
                latest != null && latest.status in inFlightStatuses ->
                    "Stop/cancel is in flight (${latest.status}); waiting for the node receipt and task refresh."

                task.currentRunId.isNullOrBlank() -> "Task has no current run; stop controls are unavailable."
                runEpoch(task) == null -> "Current run epoch is not exposed yet; refresh the task."
                latest != null && latest.status == "APPLIED" ->
                    "The node confirmed the stop; refresh to confirm CANCELLED."

                else -> "Latest control status ${latest?.status ?: "none"} cannot be retried right now; refresh the task."
            }
        }
        if (task.phase in stoppablePhases || task.phase in replanPhases) {
            return when {
                task.currentRunId.isNullOrBlank() -> "Task has no current run; controls are unavailable."
                runEpoch(task) == null -> "Current run epoch is not exposed yet; refresh the task."
                else -> "No task controls are available in this phase."
            }
        }
        return "Task controls are not available in ${task.phase}."
    }

    fun defaultReason(
        kind: ControlKind,
        retry: Boolean,
        latestControl: ControlCommand? = null,
    ): String {
        val action = when (kind) {
            ControlKind.REQUEST_STOP -> "request stop"
            ControlKind.CANCEL_RUN -> "cancel run"
            ControlKind.REQUEST_REPLAN -> "replan"
        }
        if (!retry) return "android client: $action"
        val status = latestControl?.status?.let { " after $it" }.orEmpty()
        return "android client: retry $action$status"
    }

    /**
     * Build the P4 request + idempotency key for the loaded snapshot. A control
     * request while the task is `STOPPING` is always treated as a retry.
     * Local validation mirrors the coordinator's documented rejections.
     */
    fun plan(
        task: TaskDetail,
        kind: ControlKind,
        reason: String? = null,
        retry: Boolean = false,
    ): ControlPlan {
        val trimmedReason = reason?.trim()?.takeIf { it.isNotEmpty() }
        if (trimmedReason != null &&
            trimmedReason.any { (it.code < 0x20 && it != '\n' && it != '\t') || it.code == 0x7F }
        ) {
            throw ClientError.invalidRequest("Reason must not contain control characters.")
        }
        if (retry && task.phase != "STOPPING") {
            throw ClientError(
                kind = ClientError.Kind.CONFLICT,
                code = "INVALID_TASK_STATE",
                message = "Retry is only available while the task is STOPPING (current phase: ${task.phase}).",
            )
        }

        val epoch = runEpoch(task)
        val runId = task.currentRunId?.trim().orEmpty()
        if (runId.isEmpty()) {
            throw ClientError(
                kind = ClientError.Kind.CONFLICT,
                code = "NO_ACTIVE_RUN",
                message = "Task has no current run; stop/cancel/replan controls are not available.",
            )
        }
        if (epoch == null) {
            throw ClientError(
                kind = ClientError.Kind.CONFLICT,
                code = "EPOCH_UNAVAILABLE",
                message = "The current run epoch is not exposed in the task projection yet; refresh the task before requesting a control.",
            )
        }

        val effectiveRetry: Boolean
        val latestControl: ControlCommand?
        if (task.phase == "STOPPING") {
            if (kind == ControlKind.REQUEST_REPLAN) {
                throw ClientError(
                    kind = ClientError.Kind.CONFLICT,
                    code = "INVALID_TASK_STATE",
                    message = "REQUEST_REPLAN is not available while the task is STOPPING.",
                )
            }
            val context = retryableStoppingContext(task) ?: run {
                val latest = hardControl(task)
                if (latest != null && latest.status in inFlightStatuses) {
                    throw ClientError(
                        kind = ClientError.Kind.CONFLICT,
                        code = "CONTROL_IN_PROGRESS",
                        message = "Control command ${latest.commandId} is already ${latest.status}. Wait for the node receipt and refresh.",
                    )
                }
                throw ClientError(
                    kind = ClientError.Kind.CONFLICT,
                    code = "CONTROL_NOT_RETRYABLE",
                    message = "Latest control command ${latest?.commandId ?: "(none)"} is ${latest?.status ?: "none"} and cannot be retried. Refresh the task.",
                )
            }
            effectiveRetry = true
            latestControl = context.latestControl
        } else {
            if (kind == ControlKind.REQUEST_REPLAN && task.phase !in replanPhases) {
                throw ClientError(
                    kind = ClientError.Kind.CONFLICT,
                    code = "INVALID_TASK_STATE",
                    message = "Replan is only available in HOLDING or WAITING_DECISION (current phase: ${task.phase}).",
                )
            }
            if (kind != ControlKind.REQUEST_REPLAN && task.phase !in stoppablePhases) {
                throw ClientError(
                    kind = ClientError.Kind.CONFLICT,
                    code = "INVALID_TASK_STATE",
                    message = "Stop/cancel is not available in task phase ${task.phase}.",
                )
            }
            effectiveRetry = false
            latestControl = null
        }

        val reasonText = trimmedReason ?: defaultReason(kind, effectiveRetry, latestControl)
        val key = if (effectiveRetry) {
            "androidclient-control-retry:${task.taskId}:${kind.wire}:${task.rev}:$runId:$epoch:${latestControl?.commandId ?: "none"}"
        } else {
            "androidclient-control:${task.taskId}:${kind.wire}:${task.rev}:$runId:$epoch"
        }
        return ControlPlan(
            request = TaskCommandRequest(
                expectedTaskRev = task.rev,
                runId = runId,
                epoch = epoch,
                kind = kind.wire,
                reason = reasonText,
            ),
            idempotencyKey = key,
            kind = kind,
            isRetry = effectiveRetry,
        )
    }

    /**
     * Map the 202 response to a user-facing summary. HTTP 202 means queued,
     * not applied: this never claims CANCELLED and never fakes a node receipt.
     */
    fun outcome(response: TaskCommandAccepted, kind: ControlKind, task: TaskDetail): ControlOutcome {
        val status = response.status.ifBlank { "PENDING" }
        val commandId = response.commandId
        val taskId = response.taskId ?: task.taskId
        val title: String
        val message: String
        val tone: PresentationTone
        when (kind) {
            ControlKind.REQUEST_STOP, ControlKind.CANCEL_RUN -> {
                title = if (kind == ControlKind.CANCEL_RUN) "Cancel requested" else "Stop requested"
                tone = PresentationTone.PENDING
                message = "Command $commandId queued (status $status). The task is STOPPING and is NOT cancelled yet: " +
                    "CANCELLED appears only after the node returns an APPLIED control receipt. " +
                    "If native cancellation is unavailable the node reports UNSUPPORTED/UNKNOWN and the task remains STOPPING."
            }

            ControlKind.REQUEST_REPLAN -> {
                title = "Replan requested"
                tone = PresentationTone.INFO
                message = "Command $commandId queued (status $status). The task remains WAITING_DECISION; pending approvals are superseded. " +
                    "Revise the goal (P3) to queue a new run."
            }
        }
        return ControlOutcome(
            taskId = taskId,
            commandId = commandId,
            kind = kind,
            status = status,
            taskPhase = response.phase,
            taskRev = response.taskRev,
            tone = tone,
            title = title,
            message = message,
        )
    }

    private fun normalOption(kind: ControlKind): ControlOption = when (kind) {
        ControlKind.REQUEST_STOP -> ControlOption(
            kind = kind,
            label = "Request stop",
            detail = "Task moves to STOPPING; the node is asked to stop the current turn. CANCELLED only appears after the node returns an APPLIED receipt.",
            isDestructive = true,
            confirmationTitle = "Submit Request stop?",
            confirmationMessage = "The task moves to STOPPING and the node is asked to stop the current turn. " +
                "The task is NOT cancelled immediately: CANCELLED appears only after the node confirms with an APPLIED control receipt. " +
                "If native cancellation is unavailable the node reports UNSUPPORTED and the task remains STOPPING.\n\nSubmit Request stop?",
            isRetry = false,
        )

        ControlKind.CANCEL_RUN -> ControlOption(
            kind = kind,
            label = "Cancel run",
            detail = "Task moves to STOPPING and is NOT cancelled immediately; CANCELLED appears only after the node returns an APPLIED receipt.",
            isDestructive = true,
            confirmationTitle = "Submit Cancel run?",
            confirmationMessage = "The task moves to STOPPING and is NOT cancelled immediately: CANCELLED is shown only after the node " +
                "confirms with an APPLIED control receipt. If native cancellation is unavailable the node reports UNSUPPORTED " +
                "and the task remains STOPPING.\n\nSubmit Cancel run?",
            isRetry = false,
        )

        ControlKind.REQUEST_REPLAN -> ControlOption(
            kind = kind,
            label = "Replan",
            detail = "Task moves to / stays WAITING_DECISION, pending approvals are superseded and the node is asked to replan. Revise the goal (P3) afterwards.",
            isDestructive = false,
            confirmationTitle = "Submit Replan?",
            confirmationMessage = "The task moves to (or stays in) WAITING_DECISION, pending approvals are superseded and the node is asked to " +
                "process a replan command. Revise the goal (P3) afterwards to queue a new run.\n\nSubmit Replan?",
            isRetry = false,
        )
    }

    private fun retryOption(kind: ControlKind, context: StoppingRetryContext): ControlOption {
        val latest = context.latestControl
        val latestText = if (latest == null) {
            "No latest control command is exposed by the task projection. "
        } else {
            "Latest control command ${latest.commandId} (${TaskPresentation.controlKindLabel(latest.kind)}) is ${latest.status}. "
        }
        val action = if (kind == ControlKind.CANCEL_RUN) "cancel" else "stop"
        val label = if (kind == ControlKind.CANCEL_RUN) "Retry cancel" else "Retry stop"
        return ControlOption(
            kind = kind,
            label = label,
            detail = "Queue a fresh $action command for the same run/epoch. The task stays STOPPING; CANCELLED only after an APPLIED receipt.",
            isDestructive = true,
            confirmationTitle = "Retry ${kind.label}?",
            confirmationMessage = "Latest control was degraded, so a fresh ${kind.label} command will be queued for the same run/epoch. " +
                "$latestText" +
                "The task stays STOPPING and is NOT cancelled immediately: CANCELLED appears only after the node confirms " +
                "with an APPLIED control receipt. A new Idempotency-Key is used for this retry attempt.\n\nRetry ${kind.label}?",
            isRetry = true,
        )
    }
}
