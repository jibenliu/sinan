package com.agentconsistency.nodeclient.core

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.logic.ApprovalPlanner
import com.agentconsistency.nodeclient.core.logic.ControlKind
import com.agentconsistency.nodeclient.core.logic.ControlPlanner
import com.agentconsistency.nodeclient.core.logic.PresentationTone
import com.agentconsistency.nodeclient.core.models.ApprovalDecisionResponse
import com.agentconsistency.nodeclient.core.models.ControlCommand
import com.agentconsistency.nodeclient.core.models.ControlReceipt
import com.agentconsistency.nodeclient.core.models.TaskCommandAccepted
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

class ApprovalPlannerTests {
    @Test
    fun optionsFollowServerOrderAndKindSemantics() {
        val correction = approval(choices = listOf("CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL", "UNKNOWN_CHOICE"))
        val options = ApprovalPlanner.options(correction)
        assertEquals(listOf("CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL", "UNKNOWN_CHOICE"), options.map { it.choice })
        assertEquals(listOf("Approve correction", "Replan", "Request revision", "Cancel"), options.take(4).map { it.label })
        assertTrue(options[3].isDestructive)
        assertTrue(options.take(4).all { it.isSupported })
        val unsupported = options.last()
        assertFalse(unsupported.isSupported)
        assertTrue(unsupported.detail.contains("not supported"))
        assertTrue(options[0].confirmationMessage!!.contains("CORRECTING"))
        assertTrue(options[3].confirmationMessage!!.contains("NOT cancelled immediately"))

        val finalOptions = ApprovalPlanner.options(approval(kind = "FINAL", choices = listOf("ACCEPT", "RETURN", "CORRECT")))
        assertEquals(listOf("Accept", "Return for revision", "CORRECT"), finalOptions.map { it.label })
        assertTrue(finalOptions[1].isDestructive)
        assertFalse(finalOptions[2].isSupported)
    }

    @Test
    fun optionsDisableUnknownApprovalKind() {
        val options = ApprovalPlanner.options(approval(kind = "CUSTOM", choices = listOf("GO")))
        assertFalse(options.single().isSupported)
        assertTrue(options.single().detail.contains("Unsupported approval kind"))
    }

    @Test
    fun validationRejectsStaleOrUnsupportedDecisions() {
        fun codeOf(block: () -> Unit): String? = assertFailsWith<ClientError> { block() }.code

        val pending = approval()
        assertEquals("APPROVAL_FINAL", codeOf { ApprovalPlanner.validate(approval(state = "DECIDED"), "CORRECT") })
        assertEquals(
            "APPROVAL_NOT_EXECUTABLE",
            codeOf { ApprovalPlanner.validate(approval(executable = false), "CORRECT") },
        )
        val notOffered = assertFailsWith<ClientError> { ApprovalPlanner.validate(pending, "ACCEPT") }
        assertEquals(ClientError.Kind.INVALID_REQUEST, notOffered.kind)
        assertTrue(notOffered.message.contains("not offered"))
        val unsupported = assertFailsWith<ClientError> { ApprovalPlanner.validate(approval(choices = listOf("CORRECT", "WEIRD")), "WEIRD") }
        assertTrue(unsupported.message.contains("not supported"))
        val missingDigest = assertFailsWith<ClientError> {
            ApprovalPlanner.validate(approval().copy(boundDigest = " "), "CORRECT")
        }
        assertTrue(missingDigest.message.contains("missing its revision or bound digest"))
    }

    @Test
    fun buildRequestUsesLoadedSnapshotAndTrimsReason() {
        val pending = approval(approvalRev = "4", taskRev = "9")
        val request = ApprovalPlanner.buildRequest(pending, "CORRECT", "  looks good  ")
        assertEquals("CORRECT", request.choice)
        assertEquals("9", request.expectedTaskRev)
        assertEquals("4", request.expectedApprovalRev)
        assertEquals("sha256:bound-digest", request.boundDigest)
        assertEquals("looks good", request.reason)
        assertNull(ApprovalPlanner.buildRequest(pending, "CORRECT", "   ").reason)
        assertNull(ApprovalPlanner.buildRequest(pending, "CORRECT", null).reason)
    }

    @Test
    fun idempotencyKeyIsDeterministicPerSnapshotAndChoice() {
        val pending = approval(approvalRev = "2", taskRev = "5")
        val key = ApprovalPlanner.idempotencyKey(pending, "CORRECT")
        assertEquals("androidclient-decision:appr-1:CORRECT:2:5", key)
        assertEquals(key, ApprovalPlanner.idempotencyKey(pending.copy(), "CORRECT"))
        assertTrue(key != ApprovalPlanner.idempotencyKey(pending, "CANCEL"))
        assertTrue(key != ApprovalPlanner.idempotencyKey(pending.copy(taskRev = "6"), "CORRECT"))
        assertTrue(key != ApprovalPlanner.idempotencyKey(pending.copy(approvalRev = "3"), "CORRECT"))
    }

    @Test
    fun outcomesNeverClaimUnconfirmedCancellationOrAcceptance() {
        val pending = approval()

        val correct = ApprovalPlanner.outcome(
            ApprovalDecisionResponse(decisionId = "d1", taskRev = "6", taskPhase = "CORRECTING", choice = "CORRECT", commandId = "cmd-2"),
            pending,
        )
        assertEquals(PresentationTone.SUCCESS, correct.tone)
        assertEquals("Correction approved", correct.title)
        assertTrue(correct.message.contains("CORRECTING"))
        assertTrue(correct.message.contains("Command cmd-2 queued."))

        val replan = ApprovalPlanner.outcome(
            ApprovalDecisionResponse(decisionId = "d2", taskRev = "6", taskPhase = "WAITING_DECISION", choice = "REPLAN", commandId = "cmd-3"),
            pending,
        )
        assertEquals(PresentationTone.INFO, replan.tone)
        assertTrue(replan.message.contains("remains WAITING_DECISION"))
        assertTrue(replan.message.contains("P3"))

        val revision = ApprovalPlanner.outcome(
            ApprovalDecisionResponse(decisionId = "d3", taskRev = "5", taskPhase = "WAITING_DECISION", choice = "REQUEST_REVISION"),
            pending,
        )
        assertTrue(revision.message.contains("No command was queued"))
        assertTrue(revision.message.contains("P3"))

        val cancelStopping = ApprovalPlanner.outcome(
            ApprovalDecisionResponse(decisionId = "d4", taskRev = "6", taskPhase = "STOPPING", choice = "CANCEL", commandId = "cmd-4"),
            pending,
        )
        assertEquals(PresentationTone.WARNING, cancelStopping.tone)
        assertEquals("Cancel requested", cancelStopping.title)
        assertTrue(cancelStopping.message.contains("not cancelled yet"))
        assertTrue(cancelStopping.message.contains("CANCELLED appears only after the node returns an APPLIED control receipt"))
        assertFalse(cancelStopping.title.contains("cancelled"))

        val cancelConfirmed = ApprovalPlanner.outcome(
            ApprovalDecisionResponse(decisionId = "d5", taskRev = "7", taskPhase = "CANCELLED", choice = "CANCEL"),
            pending,
        )
        assertEquals(PresentationTone.SUCCESS, cancelConfirmed.tone)
        assertEquals("Task cancelled (server-confirmed)", cancelConfirmed.title)

        val accept = ApprovalPlanner.outcome(
            ApprovalDecisionResponse(decisionId = "d6", taskRev = "7", taskPhase = "DONE", choice = "ACCEPT"),
            approval(kind = "FINAL"),
        )
        assertEquals(PresentationTone.SUCCESS, accept.tone)
        assertEquals("Accepted — task DONE", accept.title)

        val returned = ApprovalPlanner.outcome(
            ApprovalDecisionResponse(decisionId = "d7", taskRev = "7", taskPhase = "RUNNING", choice = "RETURN", commandId = "cmd-5"),
            approval(kind = "FINAL"),
        )
        assertEquals(PresentationTone.WARNING, returned.tone)
        assertEquals("Returned for revision", returned.title)
        assertTrue(returned.message.contains("Command cmd-5 queued."))
    }
}

class ControlPlannerTests {
    private fun detail(
        phase: String,
        rev: String = "6",
        epoch: String? = "1",
        runId: String? = "run-1",
        latest: ControlCommand? = null,
        approvals: List<com.agentconsistency.nodeclient.core.models.Approval> = emptyList(),
    ) = taskDetail(
        phase = phase,
        rev = rev,
        runId = runId,
        epoch = epoch,
        latest = latest,
        approvals = approvals,
    )

    @Test
    fun epochComesFromProjectionOrApprovalBoundFacts() {
        assertEquals("1", ControlPlanner.runEpoch(detail("RUNNING")))
        assertNull(ControlPlanner.runEpoch(detail("RUNNING", epoch = null)))
        assertNull(ControlPlanner.runEpoch(detail("RUNNING", runId = null)))

        val fallback = detail(
            "HOLDING",
            epoch = null,
            approvals = listOf(
                approval(approvalId = "a1"),
                approval(approvalId = "a2", taskRev = "6"),
            ),
        )
        // approval() helper has no boundFacts, so fall back to none.
        assertNull(ControlPlanner.runEpoch(fallback))

        val withFacts = detail(
            "HOLDING",
            epoch = null,
            approvals = listOf(
                approval(approvalId = "a2", taskRev = "6").copy(
                    boundFacts = mapOf(
                        "runId" to kotlinx.serialization.json.JsonPrimitive("run-1"),
                        "epoch" to kotlinx.serialization.json.JsonPrimitive(1),
                    ),
                ),
            ),
        )
        assertEquals("1", ControlPlanner.runEpoch(withFacts))
    }

    @Test
    fun optionsReflectPhaseAndRunVisibility() {
        assertEquals(
            listOf(ControlKind.REQUEST_STOP, ControlKind.CANCEL_RUN),
            ControlPlanner.options(detail("RUNNING")).map { it.kind },
        )
        assertEquals(
            listOf(ControlKind.REQUEST_STOP, ControlKind.CANCEL_RUN, ControlKind.REQUEST_REPLAN),
            ControlPlanner.options(detail("HOLDING")).map { it.kind },
        )
        assertEquals(
            listOf(ControlKind.REQUEST_STOP, ControlKind.CANCEL_RUN, ControlKind.REQUEST_REPLAN),
            ControlPlanner.options(detail("WAITING_DECISION")).map { it.kind },
        )
        assertEquals(emptyList(), ControlPlanner.options(detail("QUEUED")))
        assertEquals(emptyList(), ControlPlanner.options(detail("DONE")))
        assertEquals(emptyList(), ControlPlanner.options(detail("CANCELLED")))
        assertEquals(emptyList(), ControlPlanner.options(detail("BLOCKED")))
        assertEquals(emptyList(), ControlPlanner.options(detail("STOPPING", latest = controlCommand(status = "PENDING"))))
        assertEquals(emptyList(), ControlPlanner.options(detail("STOPPING", latest = controlCommand(status = "APPLIED"))))
        assertEquals(emptyList(), ControlPlanner.options(detail("RUNNING", runId = null)))
        assertEquals(emptyList(), ControlPlanner.options(detail("RUNNING", epoch = null)))

        val retry = ControlPlanner.options(
            detail("STOPPING", rev = "7", latest = controlCommand(status = "UNSUPPORTED")),
        )
        assertEquals(listOf(ControlKind.REQUEST_STOP, ControlKind.CANCEL_RUN), retry.map { it.kind })
        assertTrue(retry.all { it.isRetry })
        assertEquals("Retry stop", retry[0].label)
        assertEquals("Retry cancel", retry[1].label)
        assertTrue(retry[0].confirmationMessage.contains("UNSUPPORTED"))
        assertTrue(retry[0].confirmationMessage.contains("CANCELLED appears only after"))

        val retryNoControl = ControlPlanner.options(detail("STOPPING", rev = "7", latest = null))
        assertEquals(2, retryNoControl.size)
        assertTrue(retryNoControl[0].confirmationMessage.contains("No latest control command"))

        val degradations = listOf("UNSUPPORTED", "REJECTED", "UNKNOWN", "EXPIRED")
        for (status in degradations) {
            val options = ControlPlanner.options(detail("STOPPING", rev = "7", latest = controlCommand(status = status)))
            assertEquals(2, options.size, "status $status should be retryable")
        }
        for (status in listOf("PENDING", "DELIVERED", "ACCEPTED", "APPLIED")) {
            val options = ControlPlanner.options(detail("STOPPING", rev = "7", latest = controlCommand(status = status)))
            assertEquals(0, options.size, "status $status must not be retryable")
        }
    }

    @Test
    fun unavailableReasonExplainsWhyControlsAreHidden() {
        assertNull(ControlPlanner.unavailableReason(detail("RUNNING")))
        assertTrue(ControlPlanner.unavailableReason(detail("RUNNING", runId = null))!!.contains("no current run"))
        assertTrue(ControlPlanner.unavailableReason(detail("RUNNING", epoch = null))!!.contains("epoch"))
        assertTrue(ControlPlanner.unavailableReason(detail("DONE"))!!.contains("not available in DONE"))
        assertTrue(
            ControlPlanner.unavailableReason(detail("STOPPING", latest = controlCommand(status = "DELIVERED")))!!
                .contains("in flight"),
        )
        assertTrue(
            ControlPlanner.unavailableReason(detail("STOPPING", latest = controlCommand(status = "APPLIED")))!!
                .contains("refresh"),
        )
    }

    @Test
    fun planBuildsNormalStopRequestAndDeterministicKey() {
        val task = detail("RUNNING", rev = "6")
        val plan = ControlPlanner.plan(task, ControlKind.REQUEST_STOP)
        assertFalse(plan.isRetry)
        assertEquals("6", plan.request.expectedTaskRev)
        assertEquals("run-1", plan.request.runId)
        assertEquals("1", plan.request.epoch)
        assertEquals("REQUEST_STOP", plan.request.kind)
        assertEquals("android client: request stop", plan.request.reason)
        assertEquals("androidclient-control:task-1:REQUEST_STOP:6:run-1:1", plan.idempotencyKey)
        assertEquals(plan, ControlPlanner.plan(task, ControlKind.REQUEST_STOP))

        val custom = ControlPlanner.plan(task, ControlKind.CANCEL_RUN, "  operator requested  ")
        assertEquals("CANCEL_RUN", custom.request.kind)
        assertEquals("operator requested", custom.request.reason)
        assertEquals("androidclient-control:task-1:CANCEL_RUN:6:run-1:1", custom.idempotencyKey)
        assertTrue(custom.idempotencyKey != plan.idempotencyKey)
    }

    @Test
    fun planBuildsReplanOnlyWhereAllowed() {
        val holding = detail("HOLDING", rev = "4")
        val plan = ControlPlanner.plan(holding, ControlKind.REQUEST_REPLAN)
        assertEquals("REQUEST_REPLAN", plan.request.kind)
        assertFalse(plan.isRetry)
        assertEquals("androidclient-control:task-1:REQUEST_REPLAN:4:run-1:1", plan.idempotencyKey)

        val waiting = ControlPlanner.plan(detail("WAITING_DECISION", rev = "5"), ControlKind.REQUEST_REPLAN)
        assertEquals("5", waiting.request.expectedTaskRev)

        val runningReplan = assertFailsWith<ClientError> { ControlPlanner.plan(detail("RUNNING"), ControlKind.REQUEST_REPLAN) }
        assertEquals("INVALID_TASK_STATE", runningReplan.code)
        val doneStop = assertFailsWith<ClientError> { ControlPlanner.plan(detail("DONE"), ControlKind.REQUEST_STOP) }
        assertEquals("INVALID_TASK_STATE", doneStop.code)
    }

    @Test
    fun planRejectsWhenRunOrEpochIsMissing() {
        val noRun = assertFailsWith<ClientError> { ControlPlanner.plan(detail("RUNNING", runId = null), ControlKind.REQUEST_STOP) }
        assertEquals("NO_ACTIVE_RUN", noRun.code)
        val noEpoch = assertFailsWith<ClientError> { ControlPlanner.plan(detail("RUNNING", epoch = null), ControlKind.REQUEST_STOP) }
        assertEquals("EPOCH_UNAVAILABLE", noEpoch.code)
    }

    @Test
    fun planBuildsRetryWithFreshKeyPerAttemptAndMirrorsServerRejections() {
        val task = detail("STOPPING", rev = "8", latest = controlCommand(commandId = "cmd-ctrl-7", status = "UNSUPPORTED"))
        val retry = ControlPlanner.plan(task, ControlKind.REQUEST_STOP)
        assertTrue(retry.isRetry)
        assertEquals("8", retry.request.expectedTaskRev)
        assertEquals("android client: retry request stop after UNSUPPORTED", retry.request.reason)
        assertEquals(
            "androidclient-control-retry:task-1:REQUEST_STOP:8:run-1:1:cmd-ctrl-7",
            retry.idempotencyKey,
        )
        assertEquals(retry, ControlPlanner.plan(task, ControlKind.REQUEST_STOP, retry = true))
        assertTrue(retry.idempotencyKey != ControlPlanner.plan(task, ControlKind.CANCEL_RUN).idempotencyKey)

        // A later attempt (new task rev / new latest control) gets a new key.
        val nextTask = detail(
            "STOPPING",
            rev = "9",
            latest = controlCommand(commandId = "cmd-ctrl-8", status = "REJECTED"),
        )
        assertTrue(retry.idempotencyKey != ControlPlanner.plan(nextTask, ControlKind.REQUEST_STOP).idempotencyKey)

        val pending = detail("STOPPING", rev = "7", latest = controlCommand(status = "PENDING"))
        val inProgress = assertFailsWith<ClientError> { ControlPlanner.plan(pending, ControlKind.REQUEST_STOP) }
        assertEquals("CONTROL_IN_PROGRESS", inProgress.code)
        assertEquals(ClientError.Kind.CONFLICT, inProgress.kind)

        val applied = detail("STOPPING", rev = "7", latest = controlCommand(status = "APPLIED"))
        val notRetryable = assertFailsWith<ClientError> { ControlPlanner.plan(applied, ControlKind.CANCEL_RUN) }
        assertEquals("CONTROL_NOT_RETRYABLE", notRetryable.code)

        val replanStopping = assertFailsWith<ClientError> { ControlPlanner.plan(task, ControlKind.REQUEST_REPLAN) }
        assertEquals("INVALID_TASK_STATE", replanStopping.code)

        val retryElsewhere = assertFailsWith<ClientError> {
            ControlPlanner.plan(detail("RUNNING"), ControlKind.REQUEST_STOP, retry = true)
        }
        assertEquals("INVALID_TASK_STATE", retryElsewhere.code)
    }

    @Test
    fun planRejectsControlCharactersInReason() {
        val error = assertFailsWith<ClientError> {
            ControlPlanner.plan(detail("RUNNING"), ControlKind.REQUEST_STOP, "bad\u0000reason")
        }
        assertEquals(ClientError.Kind.INVALID_REQUEST, error.kind)
    }

    @Test
    fun outcomeNeverClaimsCancelledFromAcceptedResponse() {
        val task = detail("RUNNING", rev = "6")
        val stop = ControlPlanner.outcome(
            TaskCommandAccepted(
                taskId = "task-1",
                commandId = "cmd-ctrl-9",
                kind = "REQUEST_STOP",
                status = "PENDING",
                phase = "STOPPING",
                taskRev = "7",
            ),
            ControlKind.REQUEST_STOP,
            task,
        )
        assertEquals(PresentationTone.PENDING, stop.tone)
        assertEquals("Stop requested", stop.title)
        assertEquals("PENDING", stop.status)
        assertTrue(stop.message.contains("NOT cancelled yet"))
        assertTrue(stop.message.contains("CANCELLED appears only after the node returns an APPLIED control receipt"))
        assertTrue(stop.message.contains("UNSUPPORTED"))
        assertFalse(stop.title.contains("cancelled"))

        val cancel = ControlPlanner.outcome(
            TaskCommandAccepted(commandId = "cmd-ctrl-10", kind = "CANCEL_RUN", status = "PENDING", phase = "STOPPING"),
            ControlKind.CANCEL_RUN,
            task,
        )
        assertEquals("Cancel requested", cancel.title)
        assertTrue(cancel.message.contains("NOT cancelled yet"))

        val replan = ControlPlanner.outcome(
            TaskCommandAccepted(commandId = "cmd-ctrl-11", kind = "REQUEST_REPLAN", status = "PENDING", phase = "WAITING_DECISION"),
            ControlKind.REQUEST_REPLAN,
            detail("WAITING_DECISION"),
        )
        assertEquals(PresentationTone.INFO, replan.tone)
        assertEquals("Replan requested", replan.title)
        assertTrue(replan.message.contains("remains WAITING_DECISION"))
        assertTrue(replan.message.contains("P3"))
    }
}
