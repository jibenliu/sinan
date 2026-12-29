package com.agentconsistency.nodeclient.core.logic

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.models.ControlCommand
import com.agentconsistency.nodeclient.core.models.NodeInfo
import com.agentconsistency.nodeclient.core.models.TakeoverAccepted
import com.agentconsistency.nodeclient.core.models.TakeoverOutcome
import com.agentconsistency.nodeclient.core.models.TakeoverRecord
import com.agentconsistency.nodeclient.core.models.TakeoverRecordBadge
import com.agentconsistency.nodeclient.core.models.TakeoverRecordRow
import com.agentconsistency.nodeclient.core.models.TakeoverRecordState
import com.agentconsistency.nodeclient.core.models.TakeoverRequest
import com.agentconsistency.nodeclient.core.models.TaskDetail
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/** Result of validating a raw takeover reason (trimmed copy + user-facing error). */
data class TakeoverReasonCheck(
    val trimmed: String,
    val rawLength: Int,
    val error: String?,
) {
    val isValid: Boolean get() = error == null
}

/** Prepared P6 takeover request (trimmed reason, target mode + deterministic key). */
data class TakeoverPlan(
    val taskId: String,
    val reason: String,
    val request: TakeoverRequest,
    val idempotencyKey: String,
    /** Cross-node target node id, or null for same-node fork. */
    val targetNodeId: String? = null,
    /** Source/current node id (excluded from cross-node targets); may be empty if unknown. */
    val sourceNodeId: String = "",
    val crossNode: Boolean = false,
)

/**
 * Card gating/state for the Run takeover (same node) card, computed in core so
 * availability rules are unit-testable without Compose.
 */
data class TakeoverUiState(
    val visible: Boolean,
    val safePhase: Boolean,
    val hasRun: Boolean,
    val epoch: String?,
    val anyControl: ControlCommand?,
    val anyBusy: ControlCommand?,
    val controlRequestBusy: Boolean,
    val queuedPending: Boolean,
    val queuedOutcome: TakeoverOutcome?,
    val available: Boolean,
    val stateText: String?,
    val stateTone: PresentationTone,
    val goalVersion: String,
    /** Parsed Q1 latestTakeover progress, when available. */
    val latestTakeover: TakeoverRecord? = null,
    /** Q1 progress state (EXPORT_PENDING/READY/CLAIMED/FAILED/UNKNOWN/MALFORMED/"") */
    val latestTakeoverState: String? = null,
    val hasLatestTakeover: Boolean = false,
    /** Cross-node progress EXPORT_PENDING/READY (or CLAIMED without a current run) is in flight. */
    val takeoverInProgress: Boolean = false,
    val latestTakeoverMalformed: Boolean = false,
)

/**
 * P6 same-node run takeover planning, gating, 202 queued wording and failure
 * mapping (F25 creator-only; no cross-node target picker).
 *
 * Local ordering mirrors the web client: reason validation, then phase
 * (active-turn phases are rejected with "cancel/stop before takeover"), then
 * known run/epoch, then in-flight control/steer gating. The UI guard is
 * deliberately stricter than the coordinator, which allows takeover in a safe
 * phase and expires in-flight controls/steers.
 */
object TakeoverPlanner {
    const val MAX_REASON_LENGTH = 1000
    const val ACTIVE_TURN_MESSAGE = "cancel/stop before takeover"

    val safePhases: Set<String> = setOf("HOLDING", "WAITING_DECISION", "AWAITING_ACCEPTANCE")
    val activeTurnPhases: Set<String> = setOf("PREPARING", "CORRECTING", "RUNNING")
    val inFlightStatuses: Set<String> = setOf("PENDING", "DELIVERED", "ACCEPTED")

    const val CARD_TITLE = "Run takeover (same node) or cross-node"

    /** Server codes after which task/list (and nodes for TARGET_NODE_UNAVAILABLE) should be refreshed. */
    val refreshCodes: Set<String> = setOf(
        "INVALID_TASK_STATE",
        "REV_CONFLICT",
        "RUN_CONFLICT",
        "EPOCH_STALE",
        "KEY_REUSED",
        "NO_ACTIVE_RUN",
        "NO_NODE_TARGET",
        "TARGET_NODE_UNAVAILABLE",
    )

    const val HINT =
        "Explicit same-node takeover closes the current run and queues a new run/thread on the same node. " +
            "The workspace is preserved via the node's fork/handoff, the goal version stays unchanged, pending approvals are superseded " +
            "and in-flight controls are expired. Only the task creator (same subject) may take over. " +
            "Takeover is available only in HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE — stop or cancel an active turn first. " +
            "Cross-node takeover is optional: select another online node in the same project as the target; the source node exports the " +
            "workspace as a bundle, relays it through the coordinator, and the target node imports it before starting the new run/thread. " +
            "The task stays QUEUED while progress moves EXPORT_PENDING → READY → CLAIMED, and failures block the task fail-closed; " +
            "bundle bytes are never shown."

    // MARK: - Reason validation

    /** Trim/validate the P6 audit reason: 1..1000 chars after trimming, no NUL. */
    fun validateReason(raw: String?): TakeoverReasonCheck {
        val original = raw.orEmpty()
        val trimmed = original.trim()
        val error = when {
            trimmed.isEmpty() ->
                "Enter a non-empty takeover reason; whitespace-only reasons are not sent."

            original.contains('\u0000') ->
                "Takeover reason must not contain NUL characters."

            trimmed.length > MAX_REASON_LENGTH ->
                "Takeover reason is too long: ${trimmed.length} characters after trimming (max $MAX_REASON_LENGTH)."

            else -> null
        }
        return TakeoverReasonCheck(trimmed = trimmed, rawLength = original.length, error = error)
    }

    // MARK: - Planning

    /** Cross-node target normalized for the request/key: null for same-node. */
    fun normalizedTargetNodeId(task: TaskDetail, targetNodeId: String?): String? {
        val requested = targetNodeId?.trim().orEmpty()
        if (requested.isEmpty()) return null
        val source = TakeoverTargetPicker.sourceNodeId(task)
        if (source.isNotEmpty() && requested == source) return null
        return requested
    }

    /**
     * Deterministic idempotency key for one takeover attempt.
     *
     * Same-node keys are unchanged from the pre-cross-node implementation
     * (`androidclient-takeover:<taskId>:<rev>:<runId>:<epoch>:<baseline>:<digest>`).
     * Cross-node keys add the target node id and include it in the payload, so
     * changing the target (or payload) yields a new key and a same-key replay
     * of the same attempt reuses it.
     */
    fun idempotencyKey(task: TaskDetail, reason: String, targetNodeId: String? = null): String {
        val runId = task.currentRunId?.trim().orEmpty()
        val epoch = ControlPlanner.runEpoch(task).orEmpty()
        val baseline = task.latestControlCommand?.commandId ?: "none"
        val target = normalizedTargetNodeId(task, targetNodeId)
        if (target == null) {
            val payload = MutationSupport.canonicalJson(
                buildJsonObject {
                    put("taskId", task.taskId)
                    put("expectedTaskRev", task.rev)
                    put("runId", runId)
                    put("epoch", epoch)
                    put("reason", reason)
                    put("baselineCommandId", baseline)
                },
            )
            val digest = MutationSupport.fnv1a64Hex(payload)
            return "androidclient-takeover:${task.taskId}:${task.rev}:$runId:$epoch:$baseline:$digest"
        }
        val payload = MutationSupport.canonicalJson(
            buildJsonObject {
                put("taskId", task.taskId)
                put("expectedTaskRev", task.rev)
                put("runId", runId)
                put("epoch", epoch)
                put("targetNodeId", target)
                put("reason", reason)
                put("baselineCommandId", baseline)
            },
        )
        val digest = MutationSupport.fnv1a64Hex(payload)
        return "androidclient-takeover:${task.taskId}:${task.rev}:$runId:$epoch:$target:$baseline:$digest"
    }

    /**
     * Validate local preconditions and build the exact P6 body.
     *
     * Same-node: `{expectedTaskRev, runId, epoch, reason}` (`targetNodeId`
     * omitted; a target equal to the current run node is normalized to
     * same-node). Cross-node: the same body plus `targetNodeId`. Offline
     * targets known from the loaded project node list are rejected locally
     * with `TARGET_NODE_UNAVAILABLE`; unknown targets are sent and the
     * coordinator remains authoritative.
     */
    fun prepare(
        task: TaskDetail,
        rawReason: String?,
        targetNodeId: String? = null,
        targetNode: NodeInfo? = null,
    ): TakeoverPlan {
        val check = validateReason(rawReason)
        if (check.error != null) throw ClientError.invalidRequest(check.error)

        if (task.phase in activeTurnPhases) {
            throw ClientError(
                kind = ClientError.Kind.CONFLICT,
                code = "INVALID_TASK_STATE",
                message = "Active turn phase ${task.phase}: $ACTIVE_TURN_MESSAGE.",
            )
        }
        if (task.phase !in safePhases) {
            throw ClientError(
                kind = ClientError.Kind.CONFLICT,
                code = "INVALID_TASK_STATE",
                message = "Takeover requires HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE (current phase ${task.phase}).",
            )
        }
        val runId = task.currentRunId?.trim().orEmpty()
        if (runId.isEmpty()) {
            throw ClientError(
                kind = ClientError.Kind.CONFLICT,
                code = "NO_ACTIVE_RUN",
                message = "Takeover requires a current run; the task has no active run.",
            )
        }
        val epoch = ControlPlanner.runEpoch(task)
            ?: throw ClientError(
                kind = ClientError.Kind.CONFLICT,
                code = "EPOCH_UNAVAILABLE",
                message = "The current run epoch is not exposed in the task projection yet; refresh the task before takeover.",
            )
        val latest = task.latestControlCommand
        if (latest != null && latest.status in inFlightStatuses) {
            throw ClientError(
                kind = ClientError.Kind.CONFLICT,
                code = "CONTROL_IN_PROGRESS",
                message = "Takeover is disabled while ${kindLabel(latest.kind)} command ${latest.commandId} (${latest.status}) is in flight; " +
                    "stop/cancel/P3/P4 remain usable.",
            )
        }
        val rawTarget = targetNodeId?.trim().orEmpty()
        if (rawTarget.contains('\u0000')) {
            throw ClientError.invalidRequest("targetNodeId must not contain NUL characters.")
        }
        val sourceNode = TakeoverTargetPicker.sourceNodeId(task)
        val target = normalizedTargetNodeId(task, rawTarget)
        if (target != null && targetNode != null && targetNode.nodeId.trim() == target && targetNode.online == false) {
            throw ClientError(
                kind = ClientError.Kind.CONFLICT,
                code = "TARGET_NODE_UNAVAILABLE",
                message = "Target node $target is offline; choose an online target node in the same project or same-node takeover.",
            )
        }
        val expectedRev = task.rev.trim().toIntOrNull()?.takeIf { it >= 1 }
            ?: throw ClientError.invalidRequest("Task revision is not a positive integer; refresh the task before takeover.")

        val key = idempotencyKey(task = task, reason = check.trimmed, targetNodeId = target)
        return TakeoverPlan(
            taskId = task.taskId,
            reason = check.trimmed,
            request = TakeoverRequest(
                expectedTaskRev = expectedRev.toString(),
                runId = runId,
                epoch = epoch,
                reason = check.trimmed,
                targetNodeId = target,
            ),
            idempotencyKey = key,
            targetNodeId = target,
            sourceNodeId = sourceNode,
            crossNode = target != null,
        )
    }

    // MARK: - 202 outcome (queued, never complete)

    /**
     * Map the HTTP 202 to a queued outcome. Same-node 202 keeps the existing
     * "awaiting new START_RUN" wording; cross-node 202 (target differs from
     * the source, or `takeoverId`/`state` are present) is an EXPORT_PENDING
     * bundle relay, still explicitly not complete.
     */
    fun outcome(
        accepted: TakeoverAccepted,
        task: TaskDetail,
        sourceNodeIdHint: String? = null,
    ): TakeoverOutcome {
        val taskId = accepted.taskId ?: task.taskId
        val fromRunId = accepted.fromRunId.ifBlank { task.currentRunId.orEmpty() }
        val targetNodeId = accepted.targetNodeId.ifBlank { "unknown" }
        val taskTarget = accepted.targetNodeId.trim()
        val source = task.currentRunNodeId?.trim()?.takeIf { it.isNotEmpty() }
            ?: sourceNodeIdHint?.trim()?.takeIf { it.isNotEmpty() }
            ?: TakeoverTargetPicker.sourceNodeId(task)
        val commandId = accepted.commandId
        val phase = accepted.phase.ifBlank { "QUEUED" }
        val taskRev = accepted.taskRev.ifBlank { task.rev }
        val goalVersion = accepted.goalVersion.ifBlank { task.goalVersion }
        val reason = accepted.reason
        val takeoverId = accepted.takeoverId?.trim()?.takeIf { it.isNotEmpty() }
        val state = accepted.state?.trim()?.takeIf { it.isNotEmpty() }
        val crossNode = takeoverId != null || state == "EXPORT_PENDING" ||
            (source.isNotEmpty() && taskTarget.isNotEmpty() && taskTarget != "unknown" && taskTarget != source)
        if (!crossNode) {
            return TakeoverOutcome(
                taskId = taskId,
                fromRunId = fromRunId,
                targetNodeId = targetNodeId,
                commandId = commandId,
                phase = phase,
                taskRev = taskRev,
                goalVersion = goalVersion,
                reason = reason,
                tone = PresentationTone.PENDING,
                title = "Takeover queued",
                message = "Takeover queued — task is $phase at rev $taskRev; goal v$goalVersion unchanged. " +
                    "Awaiting new START_RUN on node $targetNodeId (new run/thread from $fromRunId; command $commandId). " +
                    "This is not complete; the run handoff card appears after the node claims the new run.",
                crossNode = false,
                sourceNodeId = source.ifEmpty { targetNodeId },
            )
        }
        val progressState = state ?: "EXPORT_PENDING"
        val sourceLabel = source.ifEmpty { "unknown" }
        val idLabel = takeoverId ?: "(pending id)"
        return TakeoverOutcome(
            taskId = taskId,
            fromRunId = fromRunId,
            targetNodeId = targetNodeId,
            commandId = commandId,
            phase = phase,
            taskRev = taskRev,
            goalVersion = goalVersion,
            reason = reason,
            tone = PresentationTone.PENDING,
            title = "Takeover queued",
            message = "Takeover queued — task is $phase at rev $taskRev; goal v$goalVersion unchanged. " +
                "Cross-node takeover $idLabel is $progressState: source node $sourceLabel must export the workspace bundle and upload it " +
                "for target node $targetNodeId (export command $commandId). This is not complete yet; awaiting workspace export/relay and the " +
                "target node's new START_RUN; the run handoff card appears after the target node claims it.",
            crossNode = true,
            takeoverId = takeoverId,
            state = progressState,
            sourceNodeId = sourceLabel,
            exportCommandId = commandId,
        )
    }

    // MARK: - Card gating

    /**
     * Drop a locally tracked queued takeover once Q1 progress or the new run
     * supersedes it: a matching `latestTakeover` (same takeover id) or any
     * `FAILED` progress is authoritative; a new current run clears the queued
     * state so the handoff card takes over.
     */
    fun effectiveQueued(task: TaskDetail, queued: TakeoverOutcome?): TakeoverOutcome? {
        if (queued == null) return null
        if (queued.taskId != task.taskId) return null
        val latest = TakeoverTargetPicker.latestProgress(task)
        if (latest != null) {
            if (latest.state == "FAILED") return null
            if (queued.takeoverId != null && latest.takeoverId == queued.takeoverId) return null
        }
        val current = task.currentRunId
        if (!current.isNullOrEmpty() && current != queued.fromRunId) return null
        return queued
    }

    /**
     * Compute Run takeover card visibility/availability, progress text and
     * explanatory state.
     *
     * Progress from Q1 `latestTakeover` is authoritative: `EXPORT_PENDING` and
     * `READY` (and `CLAIMED` without a current run) disable takeover as in
     * progress; `FAILED` (with the task `BLOCKED` fail-closed) stays visible;
     * a historical `CLAIMED`/`FAILED` record does not block a new takeover once
     * the task is safe again with a current run. The card is also visible
     * outside safe phases while progress is shown.
     *
     * @param takeoverRequestInFlight true while this client's takeover POST is in flight.
     * @param controlRequestInFlight true while a stop/cancel/replan/steer request POST is in flight.
     * @param queued locally tracked queued takeover (202) awaiting progress/new run.
     */
    fun evaluate(
        task: TaskDetail,
        takeoverRequestInFlight: Boolean = false,
        controlRequestInFlight: Boolean = false,
        queued: TakeoverOutcome? = null,
    ): TakeoverUiState {
        val phase = task.phase
        val safePhase = phase in safePhases
        val epoch = ControlPlanner.runEpoch(task)
        val runId = task.currentRunId?.trim().orEmpty()
        val hasRun = runId.isNotEmpty() && epoch != null
        val anyControl = task.latestControlCommand
        val anyBusy = anyControl?.takeIf { it.status in inFlightStatuses }
        val queuedOutcome = effectiveQueued(task, queued)
        val queuedPending = queuedOutcome != null

        val rawLatest = TakeoverTargetPicker.hasLatestTakeover(task)
        val progressState = TakeoverTargetPicker.progressState(task)
        val latestRecord = TakeoverTargetPicker.latestProgress(task)
        val malformed = progressState == "MALFORMED"
        val takeoverInProgress = progressState == "EXPORT_PENDING" ||
            progressState == "READY" ||
            (progressState == "CLAIMED" && task.currentRunId.isNullOrEmpty())

        val visible = safePhase || queuedPending || rawLatest
        val available = safePhase && hasRun && anyBusy == null && !controlRequestInFlight &&
            !takeoverRequestInFlight && !queuedPending && !takeoverInProgress
        val sourceLabel = TakeoverTargetPicker.sourceNodeId(task, queuedOutcome).ifEmpty { "—" }
        val targetLabel = TakeoverTargetPicker.progressTargetNodeId(task, queuedOutcome).ifEmpty { "—" }
        val goal = task.goalVersion.ifBlank { "?" }
        val safeInfoText = "Active phase $phase — same-node takeover is available. It queues a new run/thread on the current node; " +
            "goal v$goal stays unchanged; pending approvals will be superseded. " +
            "Choose an online target node for cross-node bundle relay, or keep the same-node fork."

        var stateText: String? = null
        var stateTone = PresentationTone.NEUTRAL
        if (visible) {
            val inProgressPhase = phase == "QUEUED" || !safePhase || queuedPending
            // Q1 progress takes precedence over the local 202 fallback.
            if (latestRecord != null || progressState in TakeoverTargetPicker.KNOWN_PROGRESS_STATES) {
                val pSource = latestRecord?.sourceNodeId?.takeIf { it.isNotBlank() && it != "—" } ?: sourceLabel
                val pTarget = latestRecord?.targetNodeId?.takeIf { it.isNotBlank() && it != "—" } ?: targetLabel
                when {
                    progressState == "EXPORT_PENDING" && inProgressPhase -> {
                        stateTone = PresentationTone.PENDING
                        stateText = "Takeover in progress (EXPORT_PENDING) — exporting workspace from node $pSource to node $pTarget; " +
                            "task is $phase. This is not complete yet; the run handoff card appears after the target node claims the new run."
                    }

                    progressState == "READY" && inProgressPhase -> {
                        stateTone = PresentationTone.PENDING
                        stateText = "Takeover in progress (READY) — workspace bundle ready and awaiting target node $pTarget to claim the new " +
                            "START_RUN. Task is $phase; this is not complete yet; the run handoff card appears after the new run starts."
                    }

                    progressState == "CLAIMED" && !(safePhase && available) -> {
                        stateTone = PresentationTone.PENDING
                        val toRun = latestRecord?.toRunId?.takeIf { it.isNotBlank() && it != "—" } ?: "—"
                        stateText = "Latest takeover CLAIMED by target node $pTarget — new run $toRun is $phase. " +
                            "This is takeover progress, not task completion or approval; see the handoff card."
                    }

                    progressState == "FAILED" && !(safePhase && available) -> {
                        stateTone = PresentationTone.ERROR
                        val blocked = if (phase == "BLOCKED") " (BLOCKED, fail-closed)" else ""
                        stateText = "Latest takeover FAILED — task is $phase$blocked; action is unavailable. See failure details below."
                    }

                    safePhase && available -> {
                        stateTone = PresentationTone.INFO
                        stateText = safeInfoText
                    }
                }
            }
            if (stateText == null) {
                when {
                    queuedPending -> {
                        stateTone = PresentationTone.PENDING
                        val q = queuedOutcome
                        if (q.crossNode) {
                            val qTarget = q.targetNodeId.ifBlank { "unknown" }
                            val qSource = q.sourceNodeId?.takeIf { it.isNotBlank() } ?: "unknown"
                            val qState = q.state?.takeIf { it.isNotBlank() } ?: "EXPORT_PENDING"
                            stateText = "Takeover queued — cross-node $qState from node $qSource to target node $qTarget; " +
                                "awaiting workspace export/relay and the target node's new START_RUN (takeover ${q.takeoverId ?: "pending"}, " +
                                "export command ${q.commandId}). This is not complete yet; the run handoff card appears after the target node claims it."
                        } else {
                            val node = q.targetNodeId.takeIf { it.isNotBlank() && it != "unknown" }
                            stateText = "Takeover queued — awaiting new START_RUN${if (node != null) " on node $node" else ""}. " +
                                "This is not complete yet; the run handoff card appears after the node claims it."
                        }
                    }

                    controlRequestInFlight -> {
                        stateTone = PresentationTone.PENDING
                        stateText = "Takeover is disabled while a control request is in flight; stop/cancel/P3/P4 remain usable."
                    }

                    takeoverRequestInFlight -> {
                        stateTone = PresentationTone.PENDING
                        stateText = "Queuing takeover request; awaiting the server's queued response."
                    }

                    anyBusy != null -> {
                        stateTone = PresentationTone.PENDING
                        stateText = "Takeover is disabled while ${kindLabel(anyBusy.kind)} command ${anyBusy.commandId} " +
                            "(${anyBusy.status}) is in flight; stop/cancel/P3/P4 remain usable."
                    }

                    malformed -> {
                        stateTone = PresentationTone.WARNING
                        stateText = "Takeover progress unavailable (malformed latestTakeover data); task is $phase; no completion is assumed."
                    }

                    !hasRun -> {
                        stateTone = PresentationTone.WARNING
                        stateText = "Takeover unavailable: current run or epoch is not known yet; auto-refresh will enable it when known."
                    }

                    safePhase -> {
                        stateTone = PresentationTone.INFO
                        stateText = safeInfoText
                    }

                    else -> {
                        stateTone = PresentationTone.NEUTRAL
                        stateText = "Takeover is only available in HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE (current phase $phase)."
                    }
                }
            }
        }
        return TakeoverUiState(
            visible = visible,
            safePhase = safePhase,
            hasRun = hasRun,
            epoch = epoch,
            anyControl = anyControl,
            anyBusy = anyBusy,
            controlRequestBusy = controlRequestInFlight,
            queuedPending = queuedPending,
            queuedOutcome = queuedOutcome,
            available = available,
            stateText = stateText,
            stateTone = stateTone,
            goalVersion = task.goalVersion,
            latestTakeover = latestRecord,
            latestTakeoverState = progressState.takeIf { it.isNotEmpty() },
            hasLatestTakeover = rawLatest,
            takeoverInProgress = takeoverInProgress,
            latestTakeoverMalformed = malformed,
        )
    }

    // MARK: - Failure mapping

    /**
     * Map a server failure to a user-facing failure. `INVALID_TASK_STATE`,
     * `REV_CONFLICT`, `RUN_CONFLICT`, `EPOCH_STALE`, `KEY_REUSED`,
     * `NO_ACTIVE_RUN`, `NO_NODE_TARGET` and `TARGET_NODE_UNAVAILABLE` refresh
     * task/list (and nodes for `TARGET_NODE_UNAVAILABLE`); `FORBIDDEN`,
     * `NODE_FORBIDDEN` and `UNAUTHENTICATED` do not.
     */
    fun failure(error: ClientError): MutationFailure {
        val code = error.code.orEmpty()
        val message = when (code) {
            "REV_CONFLICT" ->
                "Conflict (REV_CONFLICT): the task revision changed. The task has been refreshed; reopen takeover and retry."

            "RUN_CONFLICT" ->
                "Takeover failed: runId does not match the current run (RUN_CONFLICT). The task has been refreshed; retry."

            "EPOCH_STALE" ->
                "Takeover failed: the run epoch is stale (EPOCH_STALE). The task has been refreshed; retry."

            "INVALID_TASK_STATE" -> {
                val detail = error.message.trim().takeIf { it.isNotEmpty() && it != "The request conflicts with the current task state." }
                "Takeover is not allowed in the current task state (INVALID_TASK_STATE)" +
                    (if (detail != null) ": $detail" else "") +
                    ". Takeover requires HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE; cancel/stop an active turn before takeover. " +
                    "The task has been refreshed."
            }

            "FORBIDDEN" ->
                "Not authorized for run takeover (FORBIDDEN): ${error.message}. Only the task creator (same subject) may take over; " +
                    "choosing a target node does not change ownership."

            "UNAUTHENTICATED" -> "Not authenticated for run takeover (UNAUTHENTICATED): ${error.message}"

            "NODE_FORBIDDEN" -> "Run takeover rejects node credentials (NODE_FORBIDDEN): ${error.message}"

            "TARGET_NODE_UNAVAILABLE" ->
                "Target node unavailable (TARGET_NODE_UNAVAILABLE): ${error.message}. " +
                    "Choose an online target node in the same project or same-node takeover. " +
                    "The task and node list have been refreshed; reopen takeover and retry."

            "KEY_REUSED" ->
                "Conflict (KEY_REUSED): the takeover idempotency key was reused with a different payload. " +
                    "The task has been refreshed; reopen takeover and retry."

            "NO_ACTIVE_RUN" ->
                "Takeover failed: the task has no active run (NO_ACTIVE_RUN). The task has been refreshed."

            "NO_NODE_TARGET" ->
                "Takeover failed: the current run has no target node (NO_NODE_TARGET). The task has been refreshed."

            else -> error.message
        }
        return MutationFailure(
            title = "Takeover not queued",
            message = message,
            hint = error.recoverySuggestion,
            code = code.takeIf { it.isNotEmpty() },
            shouldRefresh = code in refreshCodes,
        )
    }

    /**
     * Local failure for a takeover rejected by client-side validation/gating:
     * keep the precise local message and never request a refresh (the POST was
     * never sent).
     */
    fun localFailure(error: ClientError): MutationFailure {
        val code = error.code.orEmpty()
        return MutationFailure(
            title = "Takeover not queued",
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
        SteerPlanner.KIND -> "Steer active turn"
        else -> kind
    }
}

/**
 * Permissive decoder/display helpers for Q1 `latestTakeover` progress
 * (cross-node `takeover_requests`; `null` for same-node/no takeover). The
 * Android client renders it read-only: bundle bytes/archives and unknown raw
 * fields are never read or displayed.
 */
object TakeoverRecordParser {
    const val ADVISORY_NOTE =
        "Advisory coordinator-reported progress of the latest cross-node takeover request. Same-node takeover does not populate this record. " +
            "Task detail and the run handoff remain authoritative; bundle bytes and archives are never shown."

    fun parse(raw: JsonElement?): TakeoverRecordState {
        if (raw == null || raw is JsonNull) return TakeoverRecordState.Absent
        val obj = raw as? JsonObject ?: return TakeoverRecordState.Malformed("takeover progress is not an object")
        val warnings = mutableListOf<String>()
        var missing = 0
        var cut = false
        fun text(element: JsonElement?, max: Int, required: Boolean): String {
            val value = when (element) {
                null, is JsonNull -> null
                is JsonPrimitive -> element.content
                else -> null // objects/arrays are never dumped into display text
            }
            if (value.isNullOrEmpty()) {
                if (required) missing += 1
                return HandoffLimits.MISSING_TEXT
            }
            val sanitized = SafeText.stripControlCharacters(value, keepNewlines = false)
            if (value.length > max || sanitized.length > max) {
                cut = true
                return sanitized.take(max - 1) + "…"
            }
            return sanitized
        }
        val takeoverId = text(obj["takeoverId"], 128, required = true)
        val taskId = text(obj["taskId"], 128, required = true)
        val state = text(obj["state"], 64, required = true)
        val fromRunId = text(obj["fromRunId"], 128, required = true)
        val fromEpoch = text(obj["fromEpoch"], 32, required = true)
        val fromGoalVersion = text(obj["fromGoalVersion"], 32, required = true)
        val sourceNodeId = text(obj["sourceNodeId"], 128, required = true)
        val targetNodeId = text(obj["targetNodeId"], 128, required = true)
        val exportCommandId = text(obj["exportCommandId"], 128, required = false)
        val startCommandId = text(obj["startCommandId"], 128, required = false)
        val toRunId = text(obj["toRunId"], 128, required = false)
        val bundleDigest = text(obj["bundleDigest"], 128, required = false)
        val bundleSize = text(obj["bundleSize"], 32, required = false)
        val error = text(obj["error"], 512, required = false)
        val reason = text(obj["reason"], 512, required = true)
        val createdAt = text(obj["createdAt"], 64, required = true)
        val updatedAt = text(obj["updatedAt"], 64, required = true)
        if (cut) warnings += "Long takeover text fields were truncated for display."
        if (missing > 0) warnings += "$missing takeover field(s) were missing or malformed and displayed as —."
        return TakeoverRecordState.Available(
            TakeoverRecord(
                takeoverId = takeoverId,
                taskId = taskId,
                state = state,
                fromRunId = fromRunId,
                fromEpoch = fromEpoch,
                fromGoalVersion = fromGoalVersion,
                sourceNodeId = sourceNodeId,
                targetNodeId = targetNodeId,
                exportCommandId = exportCommandId,
                startCommandId = startCommandId,
                toRunId = toRunId,
                bundleDigest = bundleDigest,
                bundleSize = bundleSize,
                error = error,
                reason = reason,
                createdAt = createdAt,
                updatedAt = updatedAt,
                warnings = warnings,
            ),
        )
    }

    fun decode(task: TaskDetail): TakeoverRecordState = parse(task.latestTakeover)

    fun malformedMessage(reason: String): String =
        "Takeover progress unavailable: malformed takeover data ($reason). No takeover fields are shown; task controls are unaffected."

    fun taskMismatchWarning(record: TakeoverRecord, taskId: String): String? {
        if (record.taskId.isBlank() || record.taskId == HandoffLimits.MISSING_TEXT) return null
        if (taskId.isBlank() || record.taskId == taskId) return null
        return "Takeover taskId ${record.taskId} differs from current task $taskId; shown as advisory takeover progress only."
    }

    fun stateKnown(state: String): Boolean = state in TakeoverTargetPicker.KNOWN_PROGRESS_STATES

    fun stateLabel(state: String): String = when (state) {
        "EXPORT_PENDING" -> "Export pending"
        "READY" -> "Bundle ready"
        "CLAIMED" -> "Claimed by target"
        "FAILED" -> "Failed"
        else -> state
    }

    fun stateTone(state: String): PresentationTone = when (state) {
        "EXPORT_PENDING", "READY" -> PresentationTone.PENDING
        "CLAIMED" -> PresentationTone.SUCCESS
        "FAILED" -> PresentationTone.ERROR
        else -> PresentationTone.NEUTRAL
    }

    fun bundleSizeText(record: TakeoverRecord): String =
        TakeoverTargetPicker.bundleBytesLabel(record.bundleSize)

    /**
     * Human-readable progress text for a record (never assumes completion for
     * unknown states; includes the task phase when provided). Mirrors the web
     * `takeoverProgressText`.
     */
    fun stateDetail(record: TakeoverRecord, taskPhase: String? = null): String {
        val phase = taskPhase?.trim()?.takeIf { it.isNotEmpty() } ?: "UNKNOWN"
        val id = record.takeoverId.ifBlank { HandoffLimits.MISSING_TEXT }
        val source = record.sourceNodeId.ifBlank { HandoffLimits.MISSING_TEXT }
        val target = record.targetNodeId.ifBlank { HandoffLimits.MISSING_TEXT }
        val exportId = record.exportCommandId.takeIf { it.isNotBlank() && it != HandoffLimits.MISSING_TEXT }
        val startId = record.startCommandId.takeIf { it.isNotBlank() && it != HandoffLimits.MISSING_TEXT }
        val toRun = record.toRunId.takeIf { it.isNotBlank() && it != HandoffLimits.MISSING_TEXT }
        val digest = record.bundleDigest.takeIf { it.isNotBlank() && it != HandoffLimits.MISSING_TEXT }
        val error = record.error.takeIf { it.isNotBlank() && it != HandoffLimits.MISSING_TEXT }
        return when (record.state) {
            "EXPORT_PENDING" ->
                "Takeover $id: EXPORT_PENDING — exporting workspace from source node $source to target node $target" +
                    (if (exportId != null) " (export command $exportId)" else "") +
                    ". Task is $phase; this is not complete yet. Awaiting workspace export/relay and the target node's new START_RUN."

            "READY" ->
                "Takeover $id: READY — workspace bundle is ready (digest ${digest ?: HandoffLimits.MISSING_TEXT}, " +
                    "size ${bundleSizeText(record)}) and awaiting target node $target to claim new START_RUN " +
                    "${startId ?: HandoffLimits.MISSING_TEXT}. Task is $phase; this is not complete yet."

            "CLAIMED" ->
                "Takeover $id: CLAIMED — target node $target claimed new run ${toRun ?: HandoffLimits.MISSING_TEXT} from source node $source" +
                    (if (startId != null) " (start command $startId)" else "") +
                    ". Task is $phase; see the run handoff card for prior-run context. Target claim is not task completion or approval."

            "FAILED" ->
                "Takeover $id: FAILED — ${error ?: "error detail was not provided"}. Task is $phase" +
                    (if (phase == "BLOCKED") " (BLOCKED, fail-closed)" else "") +
                    "; no new run was started and the workspace bundle relay did not complete."

            else -> "Takeover $id: state ${record.state} — progress is not recognized; task is $phase; no completion is assumed."
        }
    }

    fun badges(record: TakeoverRecord): List<TakeoverRecordBadge> {
        val badges = mutableListOf(
            TakeoverRecordBadge(stateLabel(record.state), stateTone(record.state)),
        )
        if (record.targetNodeId != HandoffLimits.MISSING_TEXT) {
            badges += TakeoverRecordBadge("target: ${record.targetNodeId}", PresentationTone.NEUTRAL)
        }
        if (record.toRunId != HandoffLimits.MISSING_TEXT) {
            badges += TakeoverRecordBadge("${record.fromRunId} → ${record.toRunId}", PresentationTone.INFO)
        } else if (record.sourceNodeId != HandoffLimits.MISSING_TEXT && record.targetNodeId != HandoffLimits.MISSING_TEXT) {
            badges += TakeoverRecordBadge("${record.sourceNodeId} → ${record.targetNodeId}", PresentationTone.NEUTRAL)
        }
        if (record.bundleDigest != HandoffLimits.MISSING_TEXT) {
            badges += TakeoverRecordBadge("bundle ready", PresentationTone.PENDING)
        }
        return badges
    }

    fun summaryRows(record: TakeoverRecord): List<TakeoverRecordRow> = listOf(
        TakeoverRecordRow("takeoverId", record.takeoverId),
        TakeoverRecordRow("taskId", record.taskId),
        TakeoverRecordRow("state", record.state),
        TakeoverRecordRow("fromRunId", record.fromRunId),
        TakeoverRecordRow("fromEpoch", record.fromEpoch),
        TakeoverRecordRow("fromGoalVersion", record.fromGoalVersion),
        TakeoverRecordRow("sourceNodeId", record.sourceNodeId),
        TakeoverRecordRow("targetNodeId", record.targetNodeId),
        TakeoverRecordRow("exportCommandId", record.exportCommandId),
        TakeoverRecordRow("startCommandId", record.startCommandId),
        TakeoverRecordRow("toRunId", record.toRunId),
        TakeoverRecordRow("bundleDigest", record.bundleDigest),
        TakeoverRecordRow("bundleSize", bundleSizeText(record)),
        TakeoverRecordRow("error", record.error),
        TakeoverRecordRow("reason", record.reason),
        TakeoverRecordRow("createdAt", record.createdAt),
        TakeoverRecordRow("updatedAt", record.updatedAt),
    )
}
