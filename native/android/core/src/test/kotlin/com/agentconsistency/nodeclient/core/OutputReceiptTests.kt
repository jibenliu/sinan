package com.agentconsistency.nodeclient.core

import com.agentconsistency.nodeclient.core.api.JsonSupport
import com.agentconsistency.nodeclient.core.logic.OutputReceiptPresentation
import com.agentconsistency.nodeclient.core.models.TaskDetail
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull
import kotlin.test.assertTrue

class OutputReceiptTests {
    private val task = taskDetail(phase = "DONE", currentNodeId = "N3")
    private val digest = "sha256:" + "a".repeat(64)

    private fun receipt(status: String, reason: String) = buildJsonObject {
        put("projectId", "P9")
        put("taskId", "task-1")
        put("runId", "run-1")
        put("nodeId", "N3")
        put("recordedAt", "2026-12-31T01:02:03Z")
        put("status", status)
        put("reasonCode", reason)
        if (status == "EXPORTED" || reason == "NO_CHANGES") {
            put("manifestDigest", digest)
            put("baselineDigest", if (status == "EXPORTED") "sha256:" + "b".repeat(64) else digest)
            put("fileCount", if (status == "EXPORTED") 3 else 0)
            put("deletedCount", 0)
        }
        if (status == "EXPORTED") {
            put("directoryName", "task-1")
            put("markerDigest", "sha256:" + "c".repeat(64))
        }
    }

    private fun guidance(data: JsonElement?) =
        OutputReceiptPresentation.guidance(task.copy(outputReceipt = data))!!

    @Test
    fun onlyAcceptedRunsShowExportAndUntrustedShapesRemainReadable() {
        val exported = receipt("EXPORTED", "EXPORTED")
        assertNull(OutputReceiptPresentation.guidance(task.copy(phase = "RUNNING", outputReceipt = exported)))
        for (bad in listOf(null, JsonArray(emptyList()), JsonPrimitive("EXPORTED"))) {
            assertEquals("Export unconfirmed", guidance(bad).title)
        }
        val decoded = JsonSupport.json.decodeFromString<TaskDetail>(
            """{"taskId":"task-1","projectId":"P9","goalVersion":"1","rev":"3","phase":"DONE",
                "currentRunId":"run-1","currentRunNodeId":"N3","outputReceipt":$exported}""",
        )
        val summary = OutputReceiptPresentation.guidance(decoded)!!
        assertEquals("Worker reported a local export", summary.title)
        assertTrue(summary.message.contains("3"))
        assertTrue(summary.message.contains("Merge status is unknown"))
        val applied = JsonObject(exported + ("appliedToSource" to JsonPrimitive(true)))
        val appliedSummary = guidance(applied)
        assertEquals("Worker reported a local export", appliedSummary.title)
        assertTrue(appliedSummary.message.contains("applied to the project directory"))
        val deletion = JsonObject(exported + mapOf("fileCount" to JsonPrimitive(0), "deletedCount" to JsonPrimitive(1)))
        assertEquals(summary.title, guidance(deletion).title)
    }

    @Test
    fun rejectsStaleOrMalformedSuccessClaims() {
        val ok = receipt("EXPORTED", "EXPORTED")
        for ((key, value) in listOf(
            "nodeId" to JsonPrimitive("N4"), "runId" to JsonPrimitive("run-2"),
            "projectId" to JsonPrimitive("P8"), "taskId" to JsonPrimitive("task-2"),
            "reasonCode" to JsonPrimitive("EXPORT_FAILED"), "directoryName" to JsonPrimitive("../task-1"),
            "recordedAt" to JsonPrimitive("yesterday"), "markerDigest" to JsonPrimitive("bad"),
            "baselineDigest" to JsonPrimitive(digest), "manifestDigest" to JsonPrimitive("invalid"),
            "fileCount" to JsonPrimitive(0), "fileCount" to JsonPrimitive(2049), "fileCount" to JsonPrimitive("3"),
            "deletedCount" to JsonPrimitive(-1), "deletedCount" to JsonPrimitive(1_000_001),
        )) {
            assertEquals("Export unconfirmed", guidance(JsonObject(ok + (key to value))).title, key)
        }
        assertEquals("Export unconfirmed", guidance(JsonObject(ok - "markerDigest")).title)
    }

    @Test
    fun noChangesRequiresMatchingSnapshotsAndZeroCounts() {
        val noChange = receipt("SKIPPED", "NO_CHANGES")
        assertEquals("No file changes", guidance(noChange).title)
        assertEquals("Export unconfirmed", guidance(JsonObject(noChange + ("fileCount" to JsonPrimitive(1)))).title)
        assertEquals("Export unconfirmed", guidance(JsonObject(noChange - "baselineDigest")).title)
        val contradictory = JsonObject(noChange + ("markerDigest" to JsonPrimitive(digest)))
        assertEquals("Export unconfirmed", guidance(contradictory).title)
    }

    @Test
    fun skipAndFailureReasonsStayDistinct() {
        for (reason in listOf("NOT_CONFIGURED", "WORKSPACE_MISSING", "QUARANTINED")) {
            assertEquals("Export skipped", guidance(receipt("SKIPPED", reason)).title)
            assertEquals("Export unconfirmed", guidance(receipt("FAILED", reason)).title)
        }
        for (reason in listOf(
            "PERMISSION_DENIED", "SNAPSHOT_MISMATCH", "OUTPUT_INVALID", "EXPORT_FAILED",
            "APPLY_CONFLICT", "APPLY_FAILED",
        )) {
            assertEquals("Export failed", guidance(receipt("FAILED", reason)).title)
            assertEquals("Export unconfirmed", guidance(receipt("SKIPPED", reason)).title)
        }
    }
}
