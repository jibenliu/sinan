package com.agentconsistency.nodeclient.core.logic

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.models.ControlCommand
import com.agentconsistency.nodeclient.core.models.TaskCommandAccepted
import com.agentconsistency.nodeclient.core.models.TaskCommandRequest
import com.agentconsistency.nodeclient.core.models.TaskDetail
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/** Result of validating a raw steer instruction (trimmed copy + user-facing error). */
data class SteerInstructionCheck(
    val trimmed: String,
    val rawLength: Int,
    val error: String?,
) {
    val isValid: Boolean get() = error == null
}

/** Prepared P4 STEER_RUN request (trimmed instruction, audit reason, deterministic key). */
data class SteerPlan(
    val taskId: String,
    val instruction: String,
    val reason: String,
    val request: TaskCommandRequest,
    val idempotencyKey: String,
)

/** Result of a steer attempt: queued success with refreshed snapshot, or a typed failure. */
sealed interface SteerResult {
    data class Success(val outcome: SteerOutcome, val refreshedTask: TaskDetail?) : SteerResult
    data class Failure(val failure: MutationFailure, val refreshedTask: TaskDetail? = null) : SteerResult
}

/** Server-confirmed queued steer outcome (HTTP 202 means queued, never delivered). */
data class SteerOutcome(
    val taskId: String,
    val commandId: String,
    val kind: String = SteerPlanner.KIND,
    val status: String,
    val taskPhase: String?,
    val taskRev: String?,
    val tone: PresentationTone,
    val title: String,
    val message: String,
)

/** Status view for the latest `latestControlCommand` when it is a STEER_RUN. */
data class SteerStatus(
    val tone: PresentationTone,
    val headline: String,
    val detail: String,
    val command: ControlCommand,
    val delivered: Boolean,
    /** Bounded/sanitized latest instruction text (empty when none recorded). */
    val instructionText: String,
    val instructionTotalLength: Int,
    val instructionTruncated: Boolean,
    /** Display line `Latest steer instruction: …` with bounded note (empty when none). */
    val instructionHeadline: String,
)

/**
 * Everything the Steer card needs to render for a task snapshot, computed in
 * core so gating (active phase, run/epoch, one-in-flight steer, hard control
 * in flight, request in flight) is unit-testable without Compose.
 */
data class SteerControlState(
    val visible: Boolean,
    val activePhase: Boolean,
    val hasRun: Boolean,
    val showInput: Boolean,
    val inputAvailable: Boolean,
    val clearAvailable: Boolean,
    val steerControl: ControlCommand?,
    val hardControl: ControlCommand?,
    val steerInFlight: Boolean,
    val hardControlInFlight: Boolean,
    val status: SteerStatus?,
    val stateText: String?,
    val stateTone: PresentationTone,
    /** True when stop/cancel/retry controls remain offered while a steer is pending. */
    val stopCancelAvailableWhileSteerPending: Boolean,
)

/**
 * P4 `STEER_RUN` planning, validation, status and gating (soft active-turn
 * steer), mirroring the coordinator contract and the web client:
 *
 * - allowed only in `PREPARING`, `CORRECTING` or `RUNNING`;
 * - instruction trimmed 1..4000 chars, no NUL; audit `reason` defaults to
 *   `android client: steer active turn`;
 * - deterministic idempotency key per task snapshot + latest command +
 *   exact payload, so a transient retry of the same attempt replays safely
 *   while a later attempt (or changed instruction/rev/run/epoch/reason) gets a
 *   fresh key;
 * - HTTP 202 is queued only: no task phase/rev/run/lease/approval changes and
 *   delivery is only shown after a node `APPLIED` receipt;
 * - one in-flight steer per run (`PENDING`/`DELIVERED`/`ACCEPTED`); stop and
 *   cancel remain available while a steer is pending; steer is disabled while
 *   a hard control is in flight.
 */
object SteerPlanner {
    const val KIND = "STEER_RUN"
    const val TITLE = "Steer active turn"
    const val DEFAULT_REASON = "android client: steer active turn"
    const val MAX_INSTRUCTION_LENGTH = 4000
    const val DISPLAY_MAX_INSTRUCTION_LENGTH = SafeText.INSTRUCTION_DISPLAY_MAX

    const val NOTE =
        "Soft guidance for the active turn only. Steer cannot expand permissions or override the goal, hard guard, P0 or deny rules; " +
            "the node may reject a stale or unsupported steer (F10: steers arriving after the turn ended or changed are rejected). " +
            "Delivery is shown only after an APPLIED control receipt — a queued 202 is not delivery."

    val allowedPhases: Set<String> = setOf("PREPARING", "CORRECTING", "RUNNING")
    val inFlightStatuses: Set<String> = setOf("PENDING", "DELIVERED", "ACCEPTED")
    val hardControlKinds: Set<String> = setOf("REQUEST_STOP", "CANCEL_RUN", "REQUEST_REPLAN")

    /** Server codes after which the task/list should be refreshed. */
    val refreshCodes: Set<String> = setOf(
        "STEER_IN_PROGRESS",
        "CONTROL_IN_PROGRESS",
        "INVALID_TASK_STATE",
        "REV_CONFLICT",
        "RUN_CONFLICT",
        "EPOCH_STALE",
        "KEY_REUSED",
        "NO_ACTIVE_RUN",
    )

    // MARK: - Instruction validation

    /**
     * Validate a raw steer instruction locally (no POST):
     * NUL rejected, outer whitespace trimmed, whitespace-only rejected,
     * trimmed length 1..[MAX_INSTRUCTION_LENGTH].
     */
    fun validateInstruction(raw: String?): SteerInstructionCheck {
        val original = raw.orEmpty()
        val trimmed = original.trim()
        val error = when {
            trimmed.isEmpty() ->
                "Enter a non-empty steer instruction; whitespace-only instructions are not sent."

            original.contains('\u0000') ->
                "Steer instruction must not contain NUL characters."

            trimmed.length > MAX_INSTRUCTION_LENGTH ->
                "Steer instruction is too long: ${trimmed.length} characters after trimming (max $MAX_INSTRUCTION_LENGTH)."

            else -> null
        }
        return SteerInstructionCheck(trimmed = trimmed, rawLength = original.length, error = error)
    }

    fun isSteer(control: ControlCommand?): Boolean = control?.kind == KIND

    fun latestSteerControl(task: TaskDetail): ControlCommand? =
        task.latestControlCommand?.takeIf { it.kind == KIND }

    fun latestHardControl(task: TaskDetail): ControlCommand? =
        task.latestControlCommand?.takeIf { it.kind in hardControlKinds }

    // MARK: - Planning

    /**
     * Build the deterministic idempotency key for one steer attempt.
     *
     * The key covers the snapshot guards, the trimmed instruction, the audit
     * reason, the request kind and the id of the latest command (so a steer
     * sent after a previous terminal steer gets a fresh key, while an
     * identical retry of the same attempt replays the cached 202).
     */
    fun idempotencyKey(
        task: TaskDetail,
        instruction: String,
        reason: String,
    ): String {
        val runId = task.currentRunId?.trim().orEmpty()
        val epoch = ControlPlanner.runEpoch(task).orEmpty()
        val baseline = task.latestControlCommand?.commandId ?: "none"
        val payload = MutationSupport.canonicalJson(
            buildJsonObject {
                put("taskId", task.taskId)
                put("expectedTaskRev", task.rev)
                put("runId", runId)
                put("epoch", epoch)
                put("kind", KIND)
                put("instruction", instruction)
                put("reason", reason)
                put("baselineCommandId", baseline)
            },
        )
        val digest = MutationSupport.fnv1a64Hex(payload)
        return "androidclient-steer:${task.taskId}:${task.rev}:$runId:$epoch:$baseline:$digest"
    }

    /**
     * Validate local preconditions and build the P4 STEER_RUN request.
     *
     * Local ordering mirrors the web client: instruction validation, then
     * active phase, then known run/epoch, then hard-control-in-flight and
     * steer-in-flight gating. Server-side rev/run/epoch conflicts are
     * intentionally left to the coordinator so it can return its explicit
     * `REV_CONFLICT` / `RUN_CONFLICT` / `EPOCH_STALE` codes.
     */
    fun prepare(task: TaskDetail, rawInstruction: String?, reason: String? = null): SteerPlan {
        val check = validateInstruction(rawInstruction)
        if (check.error != null) throw ClientError.invalidRequest(check.error)

        if (task.phase !in allowedPhases) {
            throw ClientError(
                kind = ClientError.Kind.CONFLICT,
                code = "INVALID_TASK_STATE",
                message = "Steer is only available while the task is PREPARING, CORRECTING or RUNNING (current phase: ${task.phase}).",
            )
        }
        val runId = task.currentRunId?.trim().orEmpty()
        if (runId.isEmpty()) {
            throw ClientError(
                kind = ClientError.Kind.CONFLICT,
                code = "NO_ACTIVE_RUN",
                message = "Steer requires a current run; the task has no active run.",
            )
        }
        val epoch = ControlPlanner.runEpoch(task)
            ?: throw ClientError(
                kind = ClientError.Kind.CONFLICT,
                code = "EPOCH_UNAVAILABLE",
                message = "The current run epoch is not exposed in the task projection yet; refresh the task before steering.",
            )

        val latest = task.latestControlCommand
        val hardControl = latest?.takeIf { it.kind in hardControlKinds }
        if (hardControl != null && hardControl.status in inFlightStatuses) {
            throw ClientError(
                kind = ClientError.Kind.CONFLICT,
                code = "CONTROL_IN_PROGRESS",
                message = "Steer is disabled while ${kindLabel(hardControl.kind)} command ${hardControl.commandId} is ${hardControl.status}.",
            )
        }
        val steerControl = latest?.takeIf { it.kind == KIND }
        if (steerControl != null && steerControl.status in inFlightStatuses) {
            throw ClientError(
                kind = ClientError.Kind.CONFLICT,
                code = "STEER_IN_PROGRESS",
                message = "Steer command ${steerControl.commandId} is already ${steerControl.status}; wait for its terminal receipt before sending another steer.",
            )
        }

        val trimmedReason = reason?.trim()?.takeIf { it.isNotEmpty() } ?: DEFAULT_REASON
        if (trimmedReason.any { (it.code < 0x20 && it != '\n' && it != '\t') || it.code == 0x7F }) {
            throw ClientError.invalidRequest("Reason must not contain control characters.")
        }

        val key = idempotencyKey(task = task, instruction = check.trimmed, reason = trimmedReason)
        return SteerPlan(
            taskId = task.taskId,
            instruction = check.trimmed,
            reason = trimmedReason,
            request = TaskCommandRequest(
                expectedTaskRev = task.rev,
                runId = runId,
                epoch = epoch,
                kind = KIND,
                reason = trimmedReason,
                instruction = check.trimmed,
            ),
            idempotencyKey = key,
        )
    }

    // MARK: - 202 outcome (queued, never delivered)

    /**
     * Map the HTTP 202 to a queued outcome. This never claims delivery, a
     * phase/rev change, or a run/approval change: the refreshed task's
     * `latestControlCommand` is authoritative for delivery.
     */
    fun outcome(accepted: TaskCommandAccepted, task: TaskDetail): SteerOutcome {
        val status = accepted.status.ifBlank { "PENDING" }
        val commandId = accepted.commandId
        val phase = accepted.phase ?: task.phase
        val rev = accepted.taskRev ?: task.rev
        return SteerOutcome(
            taskId = accepted.taskId ?: task.taskId,
            commandId = commandId,
            status = status,
            taskPhase = phase,
            taskRev = rev,
            tone = PresentationTone.PENDING,
            title = "Steer queued",
            message = "Command $commandId queued (status $status). The task remains $phase at rev $rev; no task phase, run, lease or approval changed. " +
                "The steer is NOT delivered yet: delivery is shown only after the node returns an APPLIED control receipt. " +
                "If the node/harness cannot steer an active turn it reports UNSUPPORTED or REJECTED and nothing is delivered.",
        )
    }

    // MARK: - Latest STEER_RUN status projection

    fun status(control: ControlCommand): SteerStatus {
        val status = control.status.ifBlank { "UNKNOWN" }
        val commandId = control.commandId
        val receipt = TaskPresentation.controlReceiptText(control.nativeReceipt)
        val receiptSuffix = if (receipt.isEmpty()) "" else " ($receipt)"
        val createdSuffix = control.createdAt?.trim()?.takeIf { it.isNotEmpty() }?.let { " Queued at $it." }.orEmpty()
        val instruction = SafeText.instruction(control.instruction)
        val instructionHeadline = if (instruction.totalLength == 0) {
            ""
        } else {
            "Latest steer instruction: ${instruction.display}" + if (instruction.truncated) " ${instruction.note}" else ""
        }

        val tone: PresentationTone
        val headline: String
        val detail: String
        val delivered: Boolean
        when (status) {
            "PENDING" -> {
                tone = PresentationTone.PENDING
                delivered = false
                headline = "Steer queued — not delivered yet"
                detail = "Steer queued — command $commandId is PENDING; awaiting node delivery. It is NOT delivered yet."
            }

            "DELIVERED", "ACCEPTED" -> {
                tone = PresentationTone.PENDING
                delivered = false
                headline = "Steer awaiting node receipt"
                detail = "Steer command $commandId is $status — awaiting node receipt; delivery is not confirmed yet."
            }

            "APPLIED" -> {
                tone = PresentationTone.SUCCESS
                delivered = true
                headline = "Steer delivered — node APPLIED receipt"
                detail = "Steer delivered — command $commandId APPLIED$receiptSuffix. The node delivered the soft instruction to the active turn; " +
                    "this is not goal approval or execution proof."
            }

            "REJECTED" -> {
                tone = PresentationTone.ERROR
                delivered = false
                headline = "Steer rejected by node"
                detail = "Steer rejected — command $commandId REJECTED$receiptSuffix. The instruction was not applied to the active turn " +
                    "(stale/ended/changed turn or F10 guard)."
            }

            "UNSUPPORTED" -> {
                tone = PresentationTone.WARNING
                delivered = false
                headline = "Steer unsupported on this node"
                detail = "Steer unsupported — command $commandId UNSUPPORTED$receiptSuffix. This node/harness does not support native " +
                    "active-turn steering; no instruction was delivered."
            }

            "UNKNOWN" -> {
                tone = PresentationTone.WARNING
                delivered = false
                headline = "Steer outcome unknown"
                detail = "Steer outcome unknown — command $commandId UNKNOWN$receiptSuffix; delivery is not confirmed."
            }

            "EXPIRED" -> {
                tone = PresentationTone.WARNING
                delivered = false
                headline = "Steer command expired"
                detail = "Steer expired — command $commandId EXPIRED$receiptSuffix; delivery is not confirmed."
            }

            else -> {
                tone = PresentationTone.INFO
                delivered = false
                headline = "Steer command $status"
                detail = "Steer command $commandId: $status$receiptSuffix."
            }
        }
        return SteerStatus(
            tone = tone,
            headline = headline,
            detail = detail + createdSuffix,
            command = control,
            delivered = delivered,
            instructionText = instruction.text,
            instructionTotalLength = instruction.totalLength,
            instructionTruncated = instruction.truncated,
            instructionHeadline = instructionHeadline,
        )
    }

    // MARK: - Card gating

    /**
     * Compute the Steer card visibility, input gating, latest outcome and
     * explanatory text for a task snapshot.
     *
     * @param steerRequestInFlight true while this client's steer POST is in
     *   flight (never true for a merely PENDING steer command).
     * @param controlRequestInFlight true while this client's stop/cancel/replan
     *   POST is in flight.
     */
    fun evaluate(
        task: TaskDetail,
        steerRequestInFlight: Boolean = false,
        controlRequestInFlight: Boolean = false,
    ): SteerControlState {
        val phase = task.phase
        val activePhase = phase in allowedPhases
        val runId = task.currentRunId?.trim().orEmpty()
        val epoch = ControlPlanner.runEpoch(task)
        val hasRun = runId.isNotEmpty() && epoch != null
        val latest = task.latestControlCommand
        val steerControl = latest?.takeIf { it.kind == KIND }
        val hardControl = latest?.takeIf { it.kind in hardControlKinds }
        val steerBusy = steerControl != null && steerControl.status in inFlightStatuses
        val hardBusy = hardControl != null && hardControl.status in inFlightStatuses
        val visible = activePhase || steerControl != null
        val busy = steerRequestInFlight || controlRequestInFlight
        val inputAvailable = activePhase && hasRun && !hardBusy && !steerBusy && !busy
        val clearAvailable = activePhase && !busy
        val status = steerControl?.let { status(it) }

        val stateTone: PresentationTone
        val stateText: String?
        when {
            !activePhase -> {
                stateTone = PresentationTone.NEUTRAL
                stateText = "Task is $phase; steer is only available during PREPARING, CORRECTING or RUNNING. Showing the latest steer outcome."
            }

            !hasRun -> {
                stateTone = PresentationTone.WARNING
                stateText = "Steer unavailable: current run or epoch is not known yet; auto-refresh will enable it when available."
            }

            steerBusy -> {
                stateTone = PresentationTone.PENDING
                stateText = "Steer command ${steerControl!!.commandId} is ${steerControl.status} — awaiting node confirmation; " +
                    "steer input is disabled until a terminal steer receipt." +
                    if (hardBusy) "" else " Request stop / Cancel run remain available."
            }

            controlRequestInFlight -> {
                stateTone = PresentationTone.PENDING
                stateText = "Steer is disabled while a task control request is in flight."
            }

            steerRequestInFlight -> {
                stateTone = PresentationTone.PENDING
                stateText = "Sending steer instruction; awaiting the server's queued response."
            }

            hardBusy -> {
                stateTone = PresentationTone.PENDING
                stateText = "Steer is disabled while ${kindLabel(hardControl!!.kind)} command ${hardControl.commandId} " +
                    "(${hardControl.status}) is in flight."
            }

            else -> {
                stateTone = PresentationTone.INFO
                stateText = "Active turn ($phase) — steer is available as soft guidance. Request stop / Cancel run remain available independently."
            }
        }

        return SteerControlState(
            visible = visible,
            activePhase = activePhase,
            hasRun = hasRun,
            showInput = visible && activePhase,
            inputAvailable = inputAvailable,
            clearAvailable = clearAvailable,
            steerControl = steerControl,
            hardControl = hardControl,
            steerInFlight = steerBusy,
            hardControlInFlight = hardBusy,
            status = status,
            stateText = stateText,
            stateTone = stateTone,
            stopCancelAvailableWhileSteerPending = ControlPlanner.options(task).isNotEmpty(),
        )
    }

    // MARK: - Failure mapping

    /**
     * Map a local or server failure to a user-facing failure. Conflict/state
     * codes set `shouldRefresh`; `FORBIDDEN` and local validation do not.
     * `STEER_IN_PROGRESS`, `CONTROL_IN_PROGRESS`, `INVALID_TASK_STATE`,
     * `REV_CONFLICT`, `RUN_CONFLICT`, `EPOCH_STALE`, `KEY_REUSED`,
     * `NO_ACTIVE_RUN` refresh task/list. A definitive 4xx ends the attempt;
     * the caller may keep the instruction for a human retry.
     */
    fun failure(error: ClientError): MutationFailure {
        val code = error.code.orEmpty()
        val message = when (code) {
            "STEER_IN_PROGRESS" ->
                "Steer not sent (STEER_IN_PROGRESS): another steer command is already in flight for this run. " +
                    "Wait for its terminal receipt; the task has been refreshed."

            "CONTROL_IN_PROGRESS" ->
                "Steer not sent (CONTROL_IN_PROGRESS): another control command is already in flight. " +
                    "Wait for its terminal receipt; the task has been refreshed."

            "INVALID_TASK_STATE" ->
                "Steer is not allowed in the current task state (INVALID_TASK_STATE). Steer is only available in " +
                    "PREPARING, CORRECTING or RUNNING. The task has been refreshed."

            "REV_CONFLICT" ->
                "Conflict (REV_CONFLICT): the task revision changed. The task has been refreshed; review the state and retry."

            "RUN_CONFLICT" ->
                "Steer failed: runId does not match the current run (RUN_CONFLICT). The task has been refreshed; retry."

            "EPOCH_STALE" ->
                "Steer failed: the run epoch is stale (EPOCH_STALE). The task has been refreshed; retry."

            "KEY_REUSED" ->
                "Conflict (KEY_REUSED): the steer idempotency key was reused with a different payload. " +
                    "The task has been refreshed; retry."

            "FORBIDDEN" -> "Not authorized to steer this task (FORBIDDEN): ${error.message}"

            "NO_ACTIVE_RUN" ->
                "Steer failed: the task has no active run (NO_ACTIVE_RUN). The task has been refreshed."

            "EPOCH_UNAVAILABLE" ->
                "The current run epoch is not exposed in the task projection yet; refresh the task and retry."

            else -> error.message
        }
        return MutationFailure(
            title = "Steer not sent",
            message = message,
            hint = error.recoverySuggestion,
            code = code.takeIf { it.isNotEmpty() },
            shouldRefresh = code in refreshCodes,
        )
    }

    /**
     * Local failure for a steer request rejected by client-side gating. Local
     * preconditions were checked against the loaded snapshot without a network
     * call, so no refresh is requested; the Steer card shows the reason and
     * keeps the instruction for the user.
     */
    fun localFailure(error: ClientError): MutationFailure {
        val code = error.code.orEmpty()
        // Keep the precise local gating/validation message (phase, run/epoch,
        // in-flight command ids) instead of the server-conflict wording, and
        // never request a refresh for a request that was not sent.
        return MutationFailure(
            title = "Steer not sent",
            message = error.message,
            hint = error.recoverySuggestion,
            code = code.takeIf { it.isNotEmpty() },
            shouldRefresh = false,
        )
    }

    private fun kindLabel(kind: String): String = when (kind) {
        "REQUEST_STOP" -> "Request stop"
        "CANCEL_RUN" -> "Cancel run"
        "REQUEST_REPLAN" -> "Replan"
        KIND -> TITLE
        else -> kind
    }
}
