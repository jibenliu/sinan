package com.agentconsistency.nodeclient.core

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.api.NodeClientApi
import com.agentconsistency.nodeclient.core.logic.OutputApplyPresentation
import com.agentconsistency.nodeclient.core.logic.OutputApplyRetryPlanner
import com.agentconsistency.nodeclient.core.models.TaskCommandRequest
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class OutputApplyTests {
    private val task = taskDetail(phase = "DONE", currentNodeId = "N3")

    private fun apply(
        status: String = "FAILED",
        reason: String = "APPLY_CONFLICT",
        paths: List<String> = listOf("web/index.html", "web/app.js"),
        count: Int = paths.size,
    ) = buildJsonObject {
        put("taskId", "task-1")
        put("projectId", "P9")
        put("runId", "run-1")
        put("nodeId", "N3")
        put("recordedAt", "2026-12-31T01:02:03Z")
        put("attempt", 0)
        put("status", status)
        put("reasonCode", reason)
        put("conflictCount", count)
        put("conflictPaths", kotlinx.serialization.json.JsonArray(paths.map { JsonPrimitive(it) }))
    }

    private fun retry(status: String, commandId: String = "cmd-retry-1") = buildJsonObject {
        put("commandId", commandId)
        put("kind", "RETRY_OUTPUT_APPLY")
        put("status", status)
        put("runId", "run-1")
        put("epoch", "1")
        put("expectedPhase", "DONE")
        put("instruction", JsonNull)
        put("targetNodeId", "N3")
        put("claimedBy", JsonNull)
        put("nativeReceipt", JsonNull)
        put("createdAt", "2026-12-31T01:02:03Z")
        put("updatedAt", "2026-12-31T01:02:03Z")
    }

    private fun taskWith(
        apply: JsonElement?,
        retry: JsonElement? = null,
    ): com.agentconsistency.nodeclient.core.models.TaskDetail =
        task.copy(outputApply = apply, latestOutputApplyRetry = retry)

    @Test
    fun failedApplyShowsBoundedPathsAndAllowsRetry() {
        val guidance = OutputApplyPresentation.guidance(taskWith(apply()))!!
        assertEquals("Project apply conflict", guidance.title)
        assertTrue(guidance.retryAvailable)
        assertTrue(guidance.message.contains("web/index.html"))
        assertTrue(guidance.message.contains("web/app.js"))
        assertTrue(guidance.message.contains("preserved"))
    }

    @Test
    fun inFlightRetryDisablesTheActionAndRejectedRetryKeepsItAvailable() {
        val pending = OutputApplyPresentation.guidance(
            taskWith(apply(), retry("PENDING"))
        )!!
        assertFalse(pending.retryAvailable)
        assertTrue(pending.message.contains("cmd-retry-1"))
        assertTrue(pending.message.contains("PENDING"))
        val rejected = OutputApplyPresentation.guidance(
            taskWith(apply(), retry("REJECTED"))
        )!!
        assertTrue(rejected.retryAvailable)
        assertTrue(rejected.message.contains("last retry was rejected"))
    }

    @Test
    fun appliedAndInvalidShapesAreDistinct() {
        val applied = OutputApplyPresentation.guidance(
            taskWith(apply("APPLIED", "APPLIED", emptyList(), 0))
        )!!
        assertEquals("Accepted files applied", applied.title)
        assertFalse(applied.retryAvailable)
        assertEquals(
            "No project changes to apply",
            OutputApplyPresentation.guidance(
                taskWith(apply("SKIPPED", "NO_CHANGES", emptyList(), 0))
            )!!.title,
        )
        for (bad in listOf(
            JsonPrimitive("bad"),
            buildJsonObject {
                put("taskId", "other")
                put("projectId", "P9")
                put("runId", "run-1")
                put("nodeId", "N3")
                put("recordedAt", "2026-12-31T01:02:03Z")
                put("attempt", 0)
                put("status", "FAILED")
                put("reasonCode", "APPLY_FAILED")
                put("conflictCount", 0)
                put("conflictPaths", kotlinx.serialization.json.JsonArray(emptyList()))
            },
            apply(paths = emptyList(), count = 2),
        )) {
            assertEquals(null, OutputApplyPresentation.guidance(taskWith(bad)))
        }
    }

    @Test
    fun retryPlannerBuildsOneCommandAndUsesThePreviousAttemptInTheKey() {
        val first = OutputApplyRetryPlanner.prepare(taskWith(apply()))
        assertEquals("RETRY_OUTPUT_APPLY", first.request.kind)
        assertEquals("3", first.request.expectedTaskRev)
        assertEquals("run-1", first.request.runId)
        assertEquals("1", first.request.epoch)
        assertEquals("nodeclient-output-apply-retry:task-1:run-1:initial", first.idempotencyKey)
        val second = OutputApplyRetryPlanner.prepare(
            taskWith(apply(), retry("REJECTED"))
        )
        assertEquals(
            "nodeclient-output-apply-retry:task-1:run-1:cmd-retry-1",
            second.idempotencyKey,
        )
        assertFailsWith<ClientError> {
            OutputApplyRetryPlanner.prepare(taskWith(apply(), retry("PENDING")))
        }
        assertFailsWith<ClientError> {
            OutputApplyRetryPlanner.prepare(taskWith(apply("APPLIED", "APPLIED", emptyList(), 0)))
        }
        assertFailsWith<ClientError> {
            OutputApplyRetryPlanner.prepare(task.copy(phase = "RUNNING"))
        }
    }

    @Test
    fun requestValidationAcceptsTheRetryKindOnlyThroughTheCommandEndpoint() {
        val request = TaskCommandRequest(
            expectedTaskRev = "3",
            runId = "run-1",
            epoch = "1",
            kind = "RETRY_OUTPUT_APPLY",
            reason = "native client: retry project apply",
        )
        assertTrue(NodeClientApi.validateControlRequest(request).isEmpty())
        val bad = request.copy(kind = "UNKNOWN_KIND")
        assertTrue(NodeClientApi.validateControlRequest(bad).any { it.contains("kind must be one of") })
    }
}
