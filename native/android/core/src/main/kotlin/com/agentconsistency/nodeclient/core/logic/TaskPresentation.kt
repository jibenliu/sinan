package com.agentconsistency.nodeclient.core.logic

import com.agentconsistency.nodeclient.core.api.displayText
import com.agentconsistency.nodeclient.core.models.Approval
import com.agentconsistency.nodeclient.core.models.ControlCommand
import com.agentconsistency.nodeclient.core.models.ControlReceipt
import com.agentconsistency.nodeclient.core.models.TaskDetail
import com.agentconsistency.nodeclient.core.models.TaskListItem
import com.agentconsistency.nodeclient.core.models.TaskPhase
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonPrimitive

enum class PresentationTone { NEUTRAL, INFO, PENDING, SUCCESS, WARNING, ERROR }

data class TaskGuidance(
    val tone: PresentationTone,
    val title: String,
    val message: String,
)

data class ControlSummary(
    val tone: PresentationTone,
    val headline: String,
    val detail: String?,
    val command: ControlCommand,
)

data class BoundFactItem(
    val key: String,
    val label: String,
    val value: String,
)

/**
 * Pure, testable presentation logic for task phase, approvals, latest control
 * and phase-aware guidance. It mirrors the web and iOS client semantics:
 * - `STOPPING` is never presented as cancelled until the node confirms;
 * - pending approvals only allow decisions when the server marks them
 *   executable;
 * - after REPLAN / REQUEST_REVISION the user is directed to goal revision
 *   (P3), which this client does not implement;
 * - destructive choices warn about their effect before submitting.
 */
object TaskPresentation {
    val pendingStatuses: Set<String> = setOf("PENDING", "DELIVERED", "ACCEPTED")
    val degradedStatuses: Set<String> = setOf("UNSUPPORTED", "REJECTED", "UNKNOWN", "EXPIRED")

    // MARK: - Approvals

    fun approvalKindPriority(kind: String): Int = when (kind) {
        "CORRECTION" -> 0
        "FINAL" -> 1
        else -> 2
    }

    /**
     * Pending approvals, executable first, then CORRECTION before FINAL, then
     * soonest expiry. Deterministic.
     */
    fun pendingApprovals(approvals: List<Approval>): List<Approval> =
        approvals.filter { it.isPending }.sortedWith(
            compareBy<Approval> { !it.isExecutable }
                .thenBy { approvalKindPriority(it.kind) }
                .thenBy { it.remainingSeconds ?: Int.MAX_VALUE }
                .thenBy { it.approvalId },
        )

    fun actionableApproval(task: TaskDetail): Approval? = pendingApprovals(task.approvals).firstOrNull()

    fun approvalStateTone(state: String): PresentationTone = when (state) {
        "PENDING" -> PresentationTone.PENDING
        "DECIDED" -> PresentationTone.SUCCESS
        "EXPIRED" -> PresentationTone.WARNING
        "SUPERSEDED", "REVOKED" -> PresentationTone.NEUTRAL
        else -> PresentationTone.NEUTRAL
    }

    fun approvalStateLabel(state: String): String = when (state) {
        "PENDING" -> "Pending"
        "DECIDED" -> "Decided"
        "EXPIRED" -> "Expired"
        "SUPERSEDED" -> "Superseded"
        "REVOKED" -> "Revoked"
        else -> state
    }

    fun kindLabel(kind: String): String = when (kind) {
        "CORRECTION" -> "Correction"
        "FINAL" -> "Final"
        else -> kind
    }

    fun controlKindLabel(kind: String): String = when (kind) {
        "REQUEST_STOP" -> "Request stop"
        "CANCEL_RUN" -> "Cancel run"
        "REQUEST_REPLAN" -> "Replan"
        "STEER_RUN" -> "Steer active turn"
        "CORRECT" -> "Correct"
        "RETURN_FOR_REVISION" -> "Return for revision"
        else -> kind
    }

    fun remainingSecondsText(seconds: Int?): String? {
        if (seconds == null) return null
        if (seconds <= 0) return "expired"
        if (seconds < 60) return "${seconds}s remaining"
        if (seconds < 3600) return "${seconds / 60}m ${seconds % 60}s remaining"
        return "${seconds / 3600}h ${(seconds % 3600) / 60}m remaining"
    }

    /**
     * Key facts bound to an approval, in a stable display order. Unknown extra
     * keys are appended sorted so future coordinator facts remain visible.
     */
    fun boundFacts(approval: Approval): List<BoundFactItem> {
        val facts = approval.boundFacts ?: return emptyList()
        val orderedKeys = listOf(
            "taskId" to "Task",
            "runId" to "Run",
            "nodeId" to "Node",
            "epoch" to "Epoch",
            "goalVersion" to "Goal version",
            "planRef" to "Plan",
            "workspaceRev" to "Workspace rev",
            "capabilityRef" to "Capability",
            "decisionRef" to "Decision",
            "artifactRef" to "Artifact",
            "bundleId" to "Bundle",
            "verifierVersion" to "Verifier",
            "originalActionDigest" to "Original action",
            "replacementPlanDigest" to "Replacement plan",
            "allowedChoiceSet" to "Allowed choices",
        )
        val items = mutableListOf<BoundFactItem>()
        // `preview` is rendered by the dedicated bounded, advisory Workspace
        // preview card. It is never dumped into generic bound facts (raw
        // diffs/fields stay out of this list).
        val handled = mutableSetOf("expiresAt", "preview")
        for ((key, label) in orderedKeys) {
            handled += key
            val value = facts[key] ?: continue
            items += BoundFactItem(key = key, label = label, value = displayFact(value))
        }
        for (key in facts.keys.sorted()) {
            if (key in handled) continue
            val value = facts[key] ?: continue
            items += BoundFactItem(key = key, label = key, value = displayFact(value))
        }
        return items
    }

    private fun displayFact(value: JsonElement): String {
        if (value is JsonArray && value.all { it is JsonPrimitive && it.isString }) {
            return value.joinToString(", ") { (it as JsonPrimitive).content }
        }
        return value.displayText()
    }

    // MARK: - Task phases

    fun phaseTone(phase: String): PresentationTone = when (phase) {
        "QUEUED", "PREPARING", "RUNNING", "HOLDING", "CORRECTING", "VERIFYING", "AWAITING_ACCEPTANCE" -> PresentationTone.INFO
        "WAITING_DECISION", "STOPPING" -> PresentationTone.PENDING
        "DONE" -> PresentationTone.SUCCESS
        "CANCELLED" -> PresentationTone.NEUTRAL
        "BLOCKED", "FAILED" -> PresentationTone.ERROR
        else -> PresentationTone.NEUTRAL
    }

    // MARK: - Guidance

    fun guidance(task: TaskDetail): TaskGuidance {
        val pending = pendingApprovals(task.approvals)
        if (pending.isNotEmpty()) {
            val kinds = uniqueKinds(pending)
            if (pending.any { it.isExecutable }) {
                return TaskGuidance(
                    tone = PresentationTone.PENDING,
                    title = "Action needed",
                    message = "Pending $kinds approval awaiting your decision.",
                )
            }
            return TaskGuidance(
                tone = PresentationTone.WARNING,
                title = "Pending approval not executable",
                message = "A pending $kinds approval cannot be decided right now (task phase, revision or expiry changed). Refresh or wait for the task to reach the required phase.",
            )
        }

        return when (task.phaseValue) {
            TaskPhase.WAITING_DECISION -> {
                val latestChoice = task.approvals.firstOrNull { it.kind == "CORRECTION" && it.state == "DECIDED" }?.choice
                when (latestChoice) {
                    "REPLAN" -> return TaskGuidance(
                        tone = PresentationTone.INFO,
                        title = "Replan recorded",
                        message = "The task remains WAITING_DECISION. Revise the goal (P3) to queue a new run.",
                    )

                    "REQUEST_REVISION" -> return TaskGuidance(
                        tone = PresentationTone.INFO,
                        title = "Revision requested",
                        message = "No command was queued. Revise the goal (P3) to queue a new run.",
                    )
                }
                return TaskGuidance(
                    tone = PresentationTone.INFO,
                    title = "Waiting for decision",
                    message = "No pending approval is available. Revise the goal (P3), or use the controls below to replan or stop the task.",
                )
            }

            TaskPhase.AWAITING_ACCEPTANCE -> return TaskGuidance(
                tone = PresentationTone.INFO,
                title = "Awaiting final acceptance",
                message = "The run is awaiting acceptance. A FINAL approval appears here when a verified bundle is ready.",
            )

            TaskPhase.STOPPING -> {
                val summary = controlSummary(task)
                if (summary != null) {
                    val retryNote = if (ControlPlanner.retryableStoppingContext(task) != null) {
                        " Retry stop/cancel is available below."
                    } else {
                        ""
                    }
                    return TaskGuidance(
                        tone = summary.tone,
                        title = summary.headline,
                        message = (summary.detail ?: "The task remains STOPPING until a node APPLIED control receipt confirms cancellation.") + retryNote,
                    )
                }
                return TaskGuidance(
                    tone = PresentationTone.PENDING,
                    title = "Stopping",
                    message = "Stop/cancel was requested. The task is NOT cancelled until the node returns an APPLIED control receipt.",
                )
            }

            TaskPhase.CANCELLED -> return TaskGuidance(
                tone = PresentationTone.SUCCESS,
                title = "Cancelled",
                message = "The node confirmed cancellation with an APPLIED control receipt. No further approval actions are available.",
            )

            TaskPhase.DONE -> return TaskGuidance(
                tone = PresentationTone.SUCCESS,
                title = "Done",
                message = "Final acceptance was recorded. No further approval actions are available.",
            )

            TaskPhase.HOLDING -> return TaskGuidance(
                tone = PresentationTone.INFO,
                title = "Holding",
                message = "The run is paused for inspection. A CORRECTION approval appears here when the node requests a decision.",
            )

            TaskPhase.CORRECTING -> return TaskGuidance(
                tone = PresentationTone.INFO,
                title = "Correcting",
                message = "The correction was approved; the node is applying it within the allowed scope.",
            )

            TaskPhase.VERIFYING -> return TaskGuidance(
                tone = PresentationTone.INFO,
                title = "Verifying",
                message = "The node submitted evidence; verification is in progress.",
            )

            TaskPhase.RUNNING -> return TaskGuidance(
                tone = PresentationTone.INFO,
                title = "Running",
                message = "The node is working on the current run. Approvals appear here when action is needed.",
            )

            TaskPhase.PREPARING -> return TaskGuidance(
                tone = PresentationTone.INFO,
                title = "Preparing",
                message = "The node is preparing the run.",
            )

            TaskPhase.QUEUED -> return TaskGuidance(
                tone = PresentationTone.INFO,
                title = "Queued",
                message = "A START_RUN command is queued for the node.",
            )

            TaskPhase.BLOCKED -> return TaskGuidance(
                tone = PresentationTone.ERROR,
                title = "Blocked",
                message = "The task is blocked; no approval actions are available.",
            )

            TaskPhase.FAILED -> return TaskGuidance(
                tone = PresentationTone.ERROR,
                title = "Failed",
                message = "The task failed; no approval actions are available.",
            )

            null -> return TaskGuidance(
                tone = PresentationTone.NEUTRAL,
                title = "Phase ${task.phase}",
                message = "No approval actions are available for this phase.",
            )
        }
    }

    private fun uniqueKinds(approvals: List<Approval>): String {
        val seen = mutableSetOf<String>()
        val kinds = mutableListOf<String>()
        for (approval in approvals) {
            if (seen.add(approval.kind)) kinds += approval.kind
        }
        return kinds.joinToString("/")
    }

    // MARK: - Latest control

    fun controlSummary(task: TaskDetail): ControlSummary? {
        val control = task.latestControlCommand ?: return null
        val phase = task.phase
        // Soft active-turn steer has its own delivery/staleness semantics and
        // is independent of the STOPPING/CANCELLED control path.
        if (control.kind == SteerPlanner.KIND) {
            val steer = SteerPlanner.status(control)
            return ControlSummary(
                tone = steer.tone,
                headline = steer.headline,
                detail = steer.detail,
                command = control,
            )
        }
        val kindLabel = controlKindLabel(control.kind)
        val receipt = controlReceiptText(control.nativeReceipt)
        val suffix = if (receipt.isEmpty()) "" else " ($receipt)"
        val retryable = ControlPlanner.retryableStoppingContext(task) != null
        val retryNote = if (retryable) " Retry stop/cancel is available below." else ""

        if (phase == "STOPPING") {
            if (control.status in pendingStatuses) {
                return ControlSummary(
                    tone = PresentationTone.PENDING,
                    headline = "Stop/cancel pending node confirmation",
                    detail = "Command ${control.commandId} ($kindLabel): ${control.status}. Task is STOPPING; cancellation is not confirmed yet.",
                    command = control,
                )
            }
            if (control.status == "APPLIED") {
                return ControlSummary(
                    tone = PresentationTone.PENDING,
                    headline = "Stop confirmed by node; awaiting task refresh",
                    detail = "Command ${control.commandId} ($kindLabel): APPLIED$suffix. The task is still STOPPING in this snapshot; refresh to confirm CANCELLED.",
                    command = control,
                )
            }
            return when (control.status) {
                "UNSUPPORTED" -> ControlSummary(
                    tone = PresentationTone.WARNING,
                    headline = "Stop unconfirmed (UNSUPPORTED)",
                    detail = "Command ${control.commandId} ($kindLabel): UNSUPPORTED$suffix. Task remains STOPPING; cancellation is not confirmed.$retryNote",
                    command = control,
                )

                "REJECTED" -> ControlSummary(
                    tone = PresentationTone.ERROR,
                    headline = "Stop rejected by node",
                    detail = "Command ${control.commandId} ($kindLabel): REJECTED$suffix. Task remains STOPPING; cancellation is not confirmed.$retryNote",
                    command = control,
                )

                "UNKNOWN" -> ControlSummary(
                    tone = PresentationTone.WARNING,
                    headline = "Stop outcome unconfirmed (UNKNOWN)",
                    detail = "Command ${control.commandId} ($kindLabel): UNKNOWN$suffix. Task remains STOPPING; cancellation is not confirmed.$retryNote",
                    command = control,
                )

                "EXPIRED" -> ControlSummary(
                    tone = PresentationTone.WARNING,
                    headline = "Stop command expired",
                    detail = "Command ${control.commandId} ($kindLabel): EXPIRED$suffix. The command expired before node confirmation; the task remains STOPPING.$retryNote",
                    command = control,
                )

                else -> ControlSummary(
                    tone = PresentationTone.WARNING,
                    headline = "Stop unconfirmed",
                    detail = "Command ${control.commandId} ($kindLabel): ${control.status}$suffix. Task remains STOPPING; cancellation is not confirmed.$retryNote",
                    command = control,
                )
            }
        }

        if (phase == "CANCELLED") {
            if ((control.kind == "REQUEST_STOP" || control.kind == "CANCEL_RUN") && control.status == "APPLIED") {
                return ControlSummary(
                    tone = PresentationTone.SUCCESS,
                    headline = "Cancelled — node confirmed with APPLIED receipt",
                    detail = "Command ${control.commandId} ($kindLabel): APPLIED$suffix. The node confirmed cancellation.",
                    command = control,
                )
            }
            return ControlSummary(
                tone = PresentationTone.INFO,
                headline = "Task is CANCELLED",
                detail = "Latest control command ${control.commandId} ($kindLabel): ${control.status}$suffix.",
                command = control,
            )
        }

        if (phase == "WAITING_DECISION" && control.kind == "REQUEST_REPLAN") {
            if (control.status in pendingStatuses) {
                return ControlSummary(
                    tone = PresentationTone.PENDING,
                    headline = "Replan queued — waiting for node confirmation",
                    detail = "Command ${control.commandId} (Replan): ${control.status}. Pending approvals were superseded; the task remains WAITING_DECISION.",
                    command = control,
                )
            }
            if (control.status == "APPLIED") {
                return ControlSummary(
                    tone = PresentationTone.SUCCESS,
                    headline = "Replan acknowledged",
                    detail = "Command ${control.commandId} (Replan): APPLIED$suffix. The task remains WAITING_DECISION; revise the goal (P3) to queue a new run.",
                    command = control,
                )
            }
            if (control.status in degradedStatuses) {
                return ControlSummary(
                    tone = if (control.status == "REJECTED") PresentationTone.ERROR else PresentationTone.WARNING,
                    headline = "Replan not confirmed (${control.status})",
                    detail = "Command ${control.commandId} (Replan): ${control.status}$suffix. Task remains WAITING_DECISION; revise the goal (P3) or retry replan below.",
                    command = control,
                )
            }
            return ControlSummary(
                tone = PresentationTone.INFO,
                headline = "Replan status ${control.status}",
                detail = "Command ${control.commandId} (Replan): ${control.status}$suffix. Task remains WAITING_DECISION.",
                command = control,
            )
        }

        if (control.status in pendingStatuses) {
            return ControlSummary(
                tone = PresentationTone.PENDING,
                headline = "$kindLabel queued",
                detail = "Command ${control.commandId} ($kindLabel): ${control.status} — awaiting node confirmation (task phase $phase).",
                command = control,
            )
        }
        if (control.status in degradedStatuses) {
            return ControlSummary(
                tone = if (control.status == "REJECTED") PresentationTone.ERROR else PresentationTone.WARNING,
                headline = "$kindLabel: ${control.status}",
                detail = "Command ${control.commandId} ($kindLabel): ${control.status}$suffix (task phase $phase).",
                command = control,
            )
        }
        return ControlSummary(
            tone = if (control.status == "APPLIED") PresentationTone.SUCCESS else PresentationTone.INFO,
            headline = "$kindLabel: ${control.status}",
            detail = "Command ${control.commandId} ($kindLabel): ${control.status}$suffix (task phase $phase).",
            command = control,
        )
    }

    fun controlReceiptText(receipt: ControlReceipt?): String {
        if (receipt == null) return ""
        val parts = mutableListOf<String>()
        receipt.status?.trim()?.takeIf { it.isNotEmpty() }?.let { parts += "receipt $it" }
        receipt.reason?.trim()?.takeIf { it.isNotEmpty() }?.let { parts += "reason: $it" }
        receipt.nativeRef?.trim()?.takeIf { it.isNotEmpty() }?.let { parts += "nativeRef: $it" }
        return parts.joinToString("; ")
    }

    // MARK: - Task list row text

    fun taskListPendingText(item: TaskListItem): String {
        val pending = item.pendingApprovals ?: return "Approvals unavailable"
        if (pending.isEmpty()) return "No pending approvals"
        val kinds = uniqueKinds(pending)
        val base = if (pending.size == 1) {
            "1 pending $kinds"
        } else {
            "${pending.size} pending approvals ($kinds)"
        }
        return if (item.hasActionableApproval) "Action needed: $base" else base
    }
}
