package com.agentconsistency.nodeclient.core.logic

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.models.Approval
import com.agentconsistency.nodeclient.core.models.ApprovalDecisionRequest
import com.agentconsistency.nodeclient.core.models.ApprovalDecisionResponse
import com.agentconsistency.nodeclient.core.models.ApprovalKind

data class ApprovalChoiceOption(
    val choice: String,
    val label: String,
    val detail: String,
    val isDestructive: Boolean,
    val isSupported: Boolean,
    val confirmationTitle: String? = null,
    val confirmationMessage: String? = null,
)

/**
 * Server-confirmed decision outcome. Derived only from the A3 response; the UI
 * then reloads the task and never flips an approval/phase optimistically.
 */
data class DecisionOutcome(
    val approvalId: String,
    val choice: String,
    val decisionId: String,
    val taskRev: String,
    val taskPhase: String?,
    val commandId: String?,
    val tone: PresentationTone,
    val title: String,
    val message: String,
)

object ApprovalPlanner {
    val correctionChoices: List<String> = listOf("CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL")
    val finalChoices: List<String> = listOf("ACCEPT", "RETURN")

    /** Choices the client knows how to present with rich semantics for a kind. */
    fun expectedChoices(forKind: String): List<String>? = when (forKind) {
        "CORRECTION" -> correctionChoices
        "FINAL" -> finalChoices
        else -> null
    }

    /**
     * Build the choice list for the approval's `kind` + server `choices`, in
     * server order. Unknown or kind-mismatched choices are shown disabled with
     * an explanation instead of silently disappearing.
     */
    fun options(approval: Approval): List<ApprovalChoiceOption> {
        val kind = approval.kindValue
        if (kind == null) {
            return approval.choices.map { choice ->
                ApprovalChoiceOption(
                    choice = choice,
                    label = choice,
                    detail = "Unsupported approval kind '${approval.kind}'; use the web client.",
                    isDestructive = false,
                    isSupported = false,
                )
            }
        }
        val expected = (expectedChoices(kind.wire) ?: emptyList()).toSet()
        return approval.choices.map { choice ->
            val descriptor = if (choice in expected) descriptor(kind, choice) else null
            if (descriptor == null) {
                ApprovalChoiceOption(
                    choice = choice,
                    label = choice,
                    detail = "This choice is not supported by the native client; use the web client.",
                    isDestructive = false,
                    isSupported = false,
                )
            } else {
                ApprovalChoiceOption(
                    choice = choice,
                    label = descriptor.label,
                    detail = descriptor.detail,
                    isDestructive = descriptor.isDestructive,
                    isSupported = true,
                    confirmationTitle = descriptor.confirmationTitle,
                    confirmationMessage = descriptor.confirmationMessage,
                )
            }
        }
    }

    /**
     * Validate local preconditions before submitting a decision. Returns
     * actionable [ClientError]s for stale/not-executable/unknown choices.
     */
    fun validate(approval: Approval, choice: String) {
        if (!approval.isPending) {
            throw ClientError(
                kind = ClientError.Kind.CONFLICT,
                code = "APPROVAL_FINAL",
                message = "Approval ${approval.approvalId} is no longer pending (state: ${approval.state}). Refresh before deciding.",
            )
        }
        if (!approval.isExecutable) {
            throw ClientError(
                kind = ClientError.Kind.CONFLICT,
                code = "APPROVAL_NOT_EXECUTABLE",
                message = "Approval ${approval.approvalId} is not executable right now (task phase, revision or expiry changed). Refresh the task.",
            )
        }
        if (choice !in approval.choices) {
            throw ClientError.invalidRequest("Choice '$choice' is not offered for approval ${approval.approvalId}.")
        }
        val kind = approval.kindValue
        if (kind == null || expectedChoices(kind.wire)?.contains(choice) != true) {
            throw ClientError.invalidRequest(
                "Choice '$choice' is not supported for ${approval.kind} approvals by this client.",
            )
        }
        if (approval.boundDigest.isBlank() || approval.taskRev.isBlank() || approval.approvalRev.isBlank()) {
            throw ClientError.invalidRequest(
                "Approval ${approval.approvalId} is missing its revision or bound digest; refresh before deciding.",
            )
        }
    }

    /**
     * Build the A3 request using the loaded approval snapshot. On stale state
     * the server rejects with 409/410/412; the UI then refreshes.
     */
    fun buildRequest(approval: Approval, choice: String, reason: String? = null): ApprovalDecisionRequest {
        validate(approval, choice)
        val trimmedReason = reason?.trim()
        return ApprovalDecisionRequest(
            choice = choice,
            expectedTaskRev = approval.taskRev,
            expectedApprovalRev = approval.approvalRev,
            boundDigest = approval.boundDigest,
            reason = trimmedReason?.takeIf { it.isNotEmpty() },
        )
    }

    fun idempotencyKey(approval: Approval, choice: String): String =
        "androidclient-decision:${approval.approvalId}:$choice:${approval.approvalRev}:${approval.taskRev}"

    /**
     * Map the server's A3 response to a user-facing summary. Never claims an
     * outcome the server did not return (`CANCELLED` requires a later APPLIED
     * control receipt; REPLAN/REQUEST_REVISION stay WAITING_DECISION and need
     * a P3 goal revision).
     */
    fun outcome(response: ApprovalDecisionResponse, approval: Approval): DecisionOutcome {
        val choice = response.choice ?: approval.choice ?: ""
        val phase = response.taskPhase
        val commandSuffix = response.commandId?.takeIf { it.isNotEmpty() }?.let { " Command $it queued." }.orEmpty()
        val phaseSuffix = phase?.let { " Server reports task phase $it at rev ${response.taskRev}." }.orEmpty()

        val tone: PresentationTone
        val title: String
        val message: String
        when (choice) {
            "CORRECT" -> {
                tone = PresentationTone.SUCCESS
                title = "Correction approved"
                message = "The server recorded CORRECT.$phaseSuffix$commandSuffix The node applies the correction within the allowed scope."
            }

            "REPLAN" -> {
                tone = PresentationTone.INFO
                title = "Replan recorded"
                message = "The task remains WAITING_DECISION.$commandSuffix Revise the goal (P3) to queue a new run."
            }

            "REQUEST_REVISION" -> {
                tone = PresentationTone.INFO
                title = "Revision requested"
                message = "No command was queued.$phaseSuffix Revise the goal (P3) to queue a new run."
            }

            "CANCEL" -> {
                if (phase == "CANCELLED") {
                    tone = PresentationTone.SUCCESS
                    title = "Task cancelled (server-confirmed)"
                    message = "The server reports the task is CANCELLED.$commandSuffix"
                } else {
                    tone = PresentationTone.WARNING
                    title = "Cancel requested"
                    message = "The task is not cancelled yet.$phaseSuffix$commandSuffix CANCELLED appears only after the node returns an APPLIED control receipt."
                }
            }

            "ACCEPT" -> {
                tone = PresentationTone.SUCCESS
                if (phase == "DONE") {
                    title = "Accepted — task DONE"
                    message = "Final acceptance was recorded.$phaseSuffix The task is done."
                } else {
                    title = "Acceptance recorded"
                    message = "The server accepted the decision.$phaseSuffix"
                }
            }

            "RETURN" -> {
                tone = PresentationTone.WARNING
                title = "Returned for revision"
                message = "The task was returned for modification.$phaseSuffix$commandSuffix"
            }

            else -> {
                tone = PresentationTone.INFO
                title = "Decision recorded"
                message = "The server recorded $choice.$phaseSuffix$commandSuffix"
            }
        }

        return DecisionOutcome(
            approvalId = response.approvalId ?: approval.approvalId,
            choice = choice,
            decisionId = response.decisionId,
            taskRev = response.taskRev,
            taskPhase = phase,
            commandId = response.commandId,
            tone = tone,
            title = title,
            message = message,
        )
    }

    private data class Descriptor(
        val label: String,
        val detail: String,
        val isDestructive: Boolean,
        val confirmationTitle: String,
        val confirmationMessage: String,
    )

    private fun descriptor(kind: ApprovalKind, choice: String): Descriptor? = when (kind to choice) {
        ApprovalKind.CORRECTION to "CORRECT" -> Descriptor(
            label = "Approve correction",
            detail = "Task moves to CORRECTING and the node applies the correction within the allowed scope.",
            isDestructive = false,
            confirmationTitle = "Approve CORRECT?",
            confirmationMessage = "The task moves to CORRECTING and the node will apply the correction within the allowed scope.",
        )

        ApprovalKind.CORRECTION to "REPLAN" -> Descriptor(
            label = "Replan",
            detail = "Task stays WAITING_DECISION; pending approvals are superseded and a replan command is queued. Revise the goal (P3) afterwards.",
            isDestructive = false,
            confirmationTitle = "Submit REPLAN?",
            confirmationMessage = "The task stays in WAITING_DECISION, pending approvals are superseded and the node is asked to process a replan command. Revise the goal (P3) afterwards to queue a new run.",
        )

        ApprovalKind.CORRECTION to "REQUEST_REVISION" -> Descriptor(
            label = "Request revision",
            detail = "No command is queued. The task stays WAITING_DECISION until a goal revision (P3) is submitted.",
            isDestructive = false,
            confirmationTitle = "Request REQUEST_REVISION?",
            confirmationMessage = "The decision is recorded without a queued command. The task stays WAITING_DECISION; submit a goal revision (P3) to queue a new run.",
        )

        ApprovalKind.CORRECTION to "CANCEL" -> Descriptor(
            label = "Cancel",
            detail = "Task moves to STOPPING. CANCELLED appears only after the node returns an APPLIED control receipt.",
            isDestructive = true,
            confirmationTitle = "Submit CANCEL?",
            confirmationMessage = "The task moves to STOPPING. It is NOT cancelled immediately: CANCELLED appears only after the node confirms with an APPLIED control receipt. If native cancellation is unavailable the node reports UNSUPPORTED and the task remains STOPPING.",
        )

        ApprovalKind.FINAL to "ACCEPT" -> Descriptor(
            label = "Accept",
            detail = "Task moves to DONE and the current run closes.",
            isDestructive = false,
            confirmationTitle = "Accept final result?",
            confirmationMessage = "Final acceptance moves the task to DONE and closes the current run. This is a human acceptance decision; it cannot be undone from the app.",
        )

        ApprovalKind.FINAL to "RETURN" -> Descriptor(
            label = "Return for revision",
            detail = "Task moves to RUNNING and a RETURN_FOR_REVISION command is queued.",
            isDestructive = true,
            confirmationTitle = "Return for revision?",
            confirmationMessage = "The task moves back to RUNNING and a RETURN_FOR_REVISION command is queued for the node. Describe the required changes in the reason if helpful.",
        )

        else -> null
    }
}
