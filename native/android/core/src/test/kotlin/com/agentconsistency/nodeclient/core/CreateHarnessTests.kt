package com.agentconsistency.nodeclient.core

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.api.NodeClientApi
import com.agentconsistency.nodeclient.core.logic.TaskCreateDraft
import com.agentconsistency.nodeclient.core.logic.TaskCreatePlanner
import com.agentconsistency.nodeclient.core.models.GoalText
import com.agentconsistency.nodeclient.core.models.NodeEnvironmentInfo
import com.agentconsistency.nodeclient.core.models.NodeInfo
import com.agentconsistency.nodeclient.core.models.TaskCreateRequest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertTrue

/** Regression tests for requiring an explicit Codex/Claude harness on create. */
class CreateHarnessTests {
    private fun node(reportedHarness: String?): NodeInfo = NodeInfo(
        nodeId = "N3",
        capabilityRef = "K1",
        lastSeen = "2026-12-23T04:00:00Z",
        online = true,
        availableActions = listOf("write"),
        environment = NodeEnvironmentInfo(harness = reportedHarness),
    )

    @Test
    fun initialDraftHasNoHarnessSelected() {
        val fresh = TaskCreateDraft()
        val sample = TaskCreateDraft.sample()
        assertEquals("", fresh.harness)
        assertEquals("", sample.harness)
        assertFalse(fresh.isHarnessSelected)
        assertFalse(sample.isHarnessSelected)
    }

    @Test
    fun createCannotSubmitWithoutExplicitHarness() {
        val draft = TaskCreateDraft.sample()
        val issues = TaskCreatePlanner.validate(draft)
        assertTrue(issues.contains(TaskCreatePlanner.MISSING_HARNESS_MESSAGE), "issues: $issues")

        val error = assertFailsWith<ClientError> { TaskCreatePlanner.prepare(draft) }
        assertEquals(ClientError.Kind.INVALID_REQUEST, error.kind)
        assertTrue(error.message.contains("Select a harness explicitly"), "message: ${error.message}")

        val request = TaskCreateRequest(
            clientTaskId = "id-1",
            projectId = "P9",
            nodeId = "N3",
            harness = "",
            mode = "MANAGED_WRITE",
            capabilityRef = "K1",
            sopRef = "sop",
            goal = GoalText.sample(),
        )
        val requestIssues = NodeClientApi.validateCreateRequest(request)
        assertTrue(requestIssues.contains(TaskCreatePlanner.MISSING_HARNESS_MESSAGE), "issues: $requestIssues")
    }

    @Test
    fun selectingNodeDoesNotAutoFillHarness() {
        var draft = TaskCreateDraft.sample()
        draft = draft.selectNode(node("codex"))
        assertEquals("N3", draft.nodeId)
        assertEquals("K1", draft.capabilityRef)
        assertEquals("", draft.harness, "reportedHarness must not be inferred into the form")
        assertFalse(draft.isHarnessSelected)

        val explicit = draft.copy(harness = "claude").selectNode(node("codex"))
        assertEquals("claude", explicit.harness, "an explicit selection must be preserved on node pick")
    }

    @Test
    fun explicitCodexAndClaudeWork() {
        for (harness in TaskCreateDraft.harnessOptions) {
            val draft = TaskCreateDraft.sample(harness = harness)
            assertTrue(draft.isHarnessSelected)
            assertTrue(TaskCreatePlanner.validate(draft).isEmpty(), "issues: ${TaskCreatePlanner.validate(draft)}")
            val prepared = TaskCreatePlanner.prepare(draft)
            assertEquals(harness, prepared.request.harness)
            assertTrue(NodeClientApi.validateCreateRequest(prepared.request).isEmpty())
        }
    }

    @Test
    fun unknownOrWhitespaceHarnessIsRejected() {
        for (raw in listOf(" ", "gpt", "CODEX")) {
            val draft = TaskCreateDraft.sample(harness = raw)
            assertFalse(draft.isHarnessSelected, "raw: '$raw'")
            val issues = TaskCreatePlanner.validate(draft)
            assertTrue(issues.any { it.contains("harness", ignoreCase = true) }, "issues: $issues")
            val error = assertFailsWith<ClientError> { TaskCreatePlanner.prepare(draft) }
            assertEquals(ClientError.Kind.INVALID_REQUEST, error.kind)
        }
    }
}
