package com.agentconsistency.nodeclient.core

import com.agentconsistency.nodeclient.core.logic.ControlPlanner
import com.agentconsistency.nodeclient.core.logic.PresentationTone
import com.agentconsistency.nodeclient.core.logic.TaskPresentation
import com.agentconsistency.nodeclient.core.models.Approval
import com.agentconsistency.nodeclient.core.models.ControlCommand
import com.agentconsistency.nodeclient.core.models.ControlReceipt
import com.agentconsistency.nodeclient.core.models.TaskDetail
import com.agentconsistency.nodeclient.core.models.TaskListItem
import com.agentconsistency.nodeclient.core.models.TaskSummary
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonArray
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

class PresentationTests {
    private fun summary(taskId: String = "task-1", phase: String = "WAITING_DECISION") = TaskSummary(
        taskId = taskId,
        projectId = "P9",
        creator = "actor:U7",
        clientTaskId = "android-task-$taskId",
        goalVersion = "1",
        phase = phase,
        rev = "5",
    )

    @Test
    fun pendingApprovalsAreOrderedDeterministically() {
        val approvals = listOf(
            approval(approvalId = "final-pending", kind = "FINAL", executable = false, remainingSeconds = 30),
            approval(approvalId = "corr-late", kind = "CORRECTION", executable = true, remainingSeconds = 200),
            approval(approvalId = "corr-early", kind = "CORRECTION", executable = true, remainingSeconds = 100),
            approval(approvalId = "decided", state = "DECIDED", executable = false),
            approval(approvalId = "final-actionable", kind = "FINAL", executable = true, remainingSeconds = 60),
        )
        assertEquals(
            listOf("corr-early", "corr-late", "final-actionable", "final-pending"),
            TaskPresentation.pendingApprovals(approvals).map { it.approvalId },
        )
        assertEquals("corr-early", TaskPresentation.actionableApproval(taskDetail(approvals = approvals))?.approvalId)
    }

    @Test
    fun taskListPendingTextMatchesWebSemantics() {
        val empty = TaskListItem(summary = summary(), pendingApprovals = emptyList())
        assertEquals("No pending approvals", TaskPresentation.taskListPendingText(empty))

        val unavailable = TaskListItem(summary = summary(), pendingApprovals = null)
        assertEquals("Approvals unavailable", TaskPresentation.taskListPendingText(unavailable))

        val oneActionable = TaskListItem(
            summary = summary(),
            pendingApprovals = listOf(approval(approvalId = "a1", executable = true)),
        )
        assertEquals("Action needed: 1 pending CORRECTION", TaskPresentation.taskListPendingText(oneActionable))

        val multi = TaskListItem(
            summary = summary(),
            pendingApprovals = listOf(
                approval(approvalId = "a1", kind = "CORRECTION", executable = false),
                approval(approvalId = "a2", kind = "FINAL", executable = false),
            ),
        )
        assertEquals("2 pending approvals (CORRECTION/FINAL)", TaskPresentation.taskListPendingText(multi))
        assertEquals(listOf("CORRECTION", "FINAL"), multi.pendingApprovalKinds)
        assertEquals(2, multi.pendingApprovalCount)
        assertFalse(multi.hasActionableApproval)
    }

    @Test
    fun boundFactsOrderKnownKeysAndAppendUnknownKeys() {
        val withFacts = approval().copy(
            boundFacts = mapOf(
                "epoch" to JsonPrimitive(1),
                "taskId" to JsonPrimitive("task-1"),
                "runId" to JsonPrimitive("run-1"),
                "allowedChoiceSet" to buildJsonArray { add(JsonPrimitive("CORRECT")); add(JsonPrimitive("REPLAN")) },
                "zeta" to JsonPrimitive("last"),
                "alpha" to JsonPrimitive("first"),
                "expiresAt" to JsonPrimitive("2026-12-23T09:00:00Z"),
            ),
        )
        val facts = TaskPresentation.boundFacts(withFacts)
        assertEquals(listOf("taskId", "runId", "epoch", "allowedChoiceSet", "alpha", "zeta"), facts.map { it.key })
        assertEquals("CORRECT, REPLAN", facts.first { it.key == "allowedChoiceSet" }.value)
        assertEquals("1", facts.first { it.key == "epoch" }.value)
        assertEquals("Task", facts.first().label)
        assertEquals(emptyList(), TaskPresentation.boundFacts(approval()))
    }

    @Test
    fun labelsAndTonesMatchCoordinatorVocabulary() {
        assertEquals("Correction", TaskPresentation.kindLabel("CORRECTION"))
        assertEquals("Final", TaskPresentation.kindLabel("FINAL"))
        assertEquals("Request stop", TaskPresentation.controlKindLabel("REQUEST_STOP"))
        assertEquals("Cancel run", TaskPresentation.controlKindLabel("CANCEL_RUN"))
        assertEquals("Replan", TaskPresentation.controlKindLabel("REQUEST_REPLAN"))
        assertEquals("Return for revision", TaskPresentation.controlKindLabel("RETURN_FOR_REVISION"))
        assertEquals("Pending", TaskPresentation.approvalStateLabel("PENDING"))
        assertEquals("Decided", TaskPresentation.approvalStateLabel("DECIDED"))
        assertEquals("Expired", TaskPresentation.approvalStateLabel("EXPIRED"))
        assertEquals(PresentationTone.PENDING, TaskPresentation.approvalStateTone("PENDING"))
        assertEquals(PresentationTone.SUCCESS, TaskPresentation.approvalStateTone("DECIDED"))
        assertEquals(PresentationTone.WARNING, TaskPresentation.approvalStateTone("EXPIRED"))
        assertEquals("45s remaining", TaskPresentation.remainingSecondsText(45))
        assertEquals("2m 5s remaining", TaskPresentation.remainingSecondsText(125))
        assertEquals("1h 1m remaining", TaskPresentation.remainingSecondsText(3660))
        assertEquals("expired", TaskPresentation.remainingSecondsText(0))
        assertNull(TaskPresentation.remainingSecondsText(null))
        assertEquals(PresentationTone.ERROR, TaskPresentation.phaseTone("FAILED"))
        assertEquals(PresentationTone.SUCCESS, TaskPresentation.phaseTone("DONE"))
        assertEquals(PresentationTone.NEUTRAL, TaskPresentation.phaseTone("CANCELLED"))
        assertEquals(PresentationTone.PENDING, TaskPresentation.phaseTone("STOPPING"))
    }

    @Test
    fun guidancePrioritizesActionableApprovals() {
        val actionable = taskDetail(
            phase = "WAITING_DECISION",
            approvals = listOf(approval(executable = true)),
        )
        val guidance = TaskPresentation.guidance(actionable)
        assertEquals(PresentationTone.PENDING, guidance.tone)
        assertEquals("Action needed", guidance.title)
        assertTrue(guidance.message.contains("CORRECTION"))

        val notExecutable = taskDetail(
            phase = "WAITING_DECISION",
            approvals = listOf(approval(executable = false)),
        )
        val warning = TaskPresentation.guidance(notExecutable)
        assertEquals(PresentationTone.WARNING, warning.tone)
        assertEquals("Pending approval not executable", warning.title)
    }

    @Test
    fun guidanceCoversEveryPhase() {
        assertEquals("Queued", TaskPresentation.guidance(taskDetail(phase = "QUEUED", runId = null, epoch = null)).title)
        assertEquals("Preparing", TaskPresentation.guidance(taskDetail(phase = "PREPARING")).title)
        assertEquals("Running", TaskPresentation.guidance(taskDetail(phase = "RUNNING")).title)
        assertEquals("Holding", TaskPresentation.guidance(taskDetail(phase = "HOLDING")).title)
        assertEquals("Waiting for decision", TaskPresentation.guidance(taskDetail(phase = "WAITING_DECISION")).title)
        assertEquals("Correcting", TaskPresentation.guidance(taskDetail(phase = "CORRECTING")).title)
        assertEquals("Verifying", TaskPresentation.guidance(taskDetail(phase = "VERIFYING")).title)
        assertEquals("Awaiting final acceptance", TaskPresentation.guidance(taskDetail(phase = "AWAITING_ACCEPTANCE")).title)
        assertEquals("Done", TaskPresentation.guidance(taskDetail(phase = "DONE")).title)
        assertEquals("Blocked", TaskPresentation.guidance(taskDetail(phase = "BLOCKED")).title)
        assertEquals("Failed", TaskPresentation.guidance(taskDetail(phase = "FAILED")).title)
        assertEquals("Cancelled", TaskPresentation.guidance(taskDetail(phase = "CANCELLED")).title)
        assertEquals("Phase MYSTERY", TaskPresentation.guidance(taskDetail(phase = "MYSTERY")).title)

        val replanDecided = taskDetail(
            phase = "WAITING_DECISION",
            approvals = listOf(approval(state = "DECIDED").copy(choice = "REPLAN")),
        )
        assertEquals("Replan recorded", TaskPresentation.guidance(replanDecided).title)
        val revisionDecided = taskDetail(
            phase = "WAITING_DECISION",
            approvals = listOf(approval(state = "DECIDED").copy(choice = "REQUEST_REVISION")),
        )
        assertEquals("Revision requested", TaskPresentation.guidance(revisionDecided).title)
    }

    @Test
    fun stoppingGuidanceNeverClaimsCancellation() {
        val pending = taskDetail(
            phase = "STOPPING",
            latest = controlCommand(status = "PENDING", expectedPhase = "STOPPING"),
        )
        val pendingGuidance = TaskPresentation.guidance(pending)
        assertEquals(PresentationTone.PENDING, pendingGuidance.tone)
        assertTrue(pendingGuidance.message.contains("not confirmed yet"))
        assertFalse(pendingGuidance.title.contains("Cancelled"))

        val unsupported = taskDetail(
            phase = "STOPPING",
            latest = controlCommand(status = "UNSUPPORTED", expectedPhase = "STOPPING", receipt = ControlReceipt(status = "UNSUPPORTED", reason = "no native cancel")),
        )
        val unsupportedGuidance = TaskPresentation.guidance(unsupported)
        assertEquals(PresentationTone.WARNING, unsupportedGuidance.tone)
        assertTrue(unsupportedGuidance.title.contains("UNSUPPORTED"))
        assertTrue(unsupportedGuidance.message.contains("Retry stop/cancel is available below."))
        assertTrue(unsupportedGuidance.message.contains("not confirmed"))

        val applied = taskDetail(
            phase = "CANCELLED",
            latest = controlCommand(status = "APPLIED", expectedPhase = "STOPPING"),
        )
        assertEquals(PresentationTone.SUCCESS, TaskPresentation.guidance(applied).tone)
        assertEquals("Cancelled", TaskPresentation.guidance(applied).title)

        val stoppingButApplied = taskDetail(
            phase = "STOPPING",
            latest = controlCommand(status = "APPLIED", expectedPhase = "STOPPING"),
        )
        assertEquals("Stop confirmed by node; awaiting task refresh", TaskPresentation.guidance(stoppingButApplied).title)
    }

    @Test
    fun controlSummaryExplainsEveryStopAndReplanState() {
        fun summaryFor(phase: String, control: ControlCommand) =
            assertNotNull(TaskPresentation.controlSummary(taskDetail(phase = phase, latest = control)))

        val pending = summaryFor("STOPPING", controlCommand(status = "PENDING"))
        assertEquals(PresentationTone.PENDING, pending.tone)
        assertFalse(pending.headline.contains("Cancelled"))

        val unsupported = summaryFor("STOPPING", controlCommand(status = "UNSUPPORTED", receipt = ControlReceipt(status = "UNSUPPORTED", reason = "no native cancel")))
        assertEquals(PresentationTone.WARNING, unsupported.tone)
        assertTrue(unsupported.detail!!.contains("not confirmed"))
        assertTrue(unsupported.detail!!.contains("Retry stop/cancel is available below."))
        assertTrue(unsupported.detail!!.contains("reason: no native cancel"))

        val rejected = summaryFor("STOPPING", controlCommand(status = "REJECTED"))
        assertEquals(PresentationTone.ERROR, rejected.tone)
        val unknown = summaryFor("STOPPING", controlCommand(status = "UNKNOWN"))
        assertEquals(PresentationTone.WARNING, unknown.tone)
        val expired = summaryFor("STOPPING", controlCommand(status = "EXPIRED"))
        assertEquals(PresentationTone.WARNING, expired.tone)

        val confirmed = summaryFor("CANCELLED", controlCommand(status = "APPLIED", receipt = ControlReceipt(status = "APPLIED", nativeRef = "turn-1")))
        assertEquals(PresentationTone.SUCCESS, confirmed.tone)
        assertTrue(confirmed.headline.contains("Cancelled"))
        assertTrue(confirmed.detail!!.contains("nativeRef: turn-1"))

        val replanPending = summaryFor("WAITING_DECISION", controlCommand(kind = "REQUEST_REPLAN", status = "PENDING", expectedPhase = "WAITING_DECISION"))
        assertEquals(PresentationTone.PENDING, replanPending.tone)
        assertTrue(replanPending.headline.contains("Replan queued"))

        val replanApplied = summaryFor("WAITING_DECISION", controlCommand(kind = "REQUEST_REPLAN", status = "APPLIED", expectedPhase = "WAITING_DECISION"))
        assertEquals(PresentationTone.SUCCESS, replanApplied.tone)
        assertTrue(replanApplied.detail!!.contains("P3"))

        val replanRejected = summaryFor("WAITING_DECISION", controlCommand(kind = "REQUEST_REPLAN", status = "REJECTED", expectedPhase = "WAITING_DECISION"))
        assertEquals(PresentationTone.ERROR, replanRejected.tone)
        assertTrue(replanRejected.detail!!.contains("retry replan"))

        val genericPending = summaryFor("RUNNING", controlCommand(kind = "REQUEST_STOP", status = "DELIVERED", expectedPhase = "STOPPING"))
        assertTrue(genericPending.headline.contains("queued"))

        assertNull(TaskPresentation.controlSummary(taskDetail(phase = "RUNNING", latest = null)))
        assertEquals("", TaskPresentation.controlReceiptText(null))
        assertEquals("receipt APPLIED; reason: done", TaskPresentation.controlReceiptText(ControlReceipt(status = "APPLIED", reason = "done")))
    }

    @Test
    fun retryableStoppingDetectionMatchesControlPlanner() {
        val task = taskDetail(
            phase = "STOPPING",
            rev = "7",
            latest = controlCommand(status = "UNKNOWN"),
        )
        assertNotNull(ControlPlanner.retryableStoppingContext(task))
        assertNull(ControlPlanner.retryableStoppingContext(taskDetail(phase = "RUNNING")))
        assertNull(
            ControlPlanner.retryableStoppingContext(
                taskDetail(phase = "STOPPING", rev = "7", latest = controlCommand(status = "PENDING")),
            ),
        )
        assertNull(
            ControlPlanner.retryableStoppingContext(
                taskDetail(phase = "STOPPING", rev = "7", latest = controlCommand(status = "APPLIED")),
            ),
        )
        assertNotNull(ControlPlanner.retryableStoppingContext(taskDetail(phase = "STOPPING", rev = "7", latest = null)))
    }
}
