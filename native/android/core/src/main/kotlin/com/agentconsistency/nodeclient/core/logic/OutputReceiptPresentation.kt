package com.agentconsistency.nodeclient.core.logic

import com.agentconsistency.nodeclient.core.models.TaskDetail
import java.time.OffsetDateTime
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.intOrNull

/** Optional Q1 data must match the accepted run before it can describe a local export. */
object OutputReceiptPresentation {
    private val digest = Regex("sha256:[0-9a-f]{64}")
    private val directory = Regex("[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
    private val fields = setOf("taskId", "projectId", "runId", "nodeId", "recordedAt", "status", "reasonCode")
    private val snapshotFields = fields + setOf("manifestDigest", "baselineDigest", "fileCount", "deletedCount")
    private val exportFields = snapshotFields + setOf("directoryName", "markerDigest")
    private val appliedExportFields = exportFields + setOf("appliedToSource")
    private val unknown = TaskGuidance(
        PresentationTone.NEUTRAL, "Export unconfirmed",
        "No valid receipt for this run. Refresh or check the worker in the Web console.",
    )

    fun guidance(task: TaskDetail): TaskGuidance? {
        if (task.phase != "DONE") return null
        val receipt = task.outputReceipt as? JsonObject ?: return unknown
        fun text(key: String) = (receipt[key] as? JsonPrimitive)?.takeIf { it.isString }?.content
        fun count(key: String) = (receipt[key] as? JsonPrimitive)?.takeUnless { it.isString }?.intOrNull
        if (task.taskId.isBlank() || task.projectId.isBlank() ||
            task.taskId.length > 200 || task.projectId.length > 200 ||
            task.currentRunId.isNullOrBlank() || task.currentRunNodeId.isNullOrBlank() ||
            text("taskId") != task.taskId || text("projectId") != task.projectId ||
            text("runId") != task.currentRunId || text("nodeId") != task.currentRunNodeId ||
            runCatching { OffsetDateTime.parse(text("recordedAt").orEmpty()) }.isFailure
        ) return unknown

        val reason = text("reasonCode")
        val status = text("status")
        val expectedFields = when {
            status == "EXPORTED" -> if ("appliedToSource" in receipt) appliedExportFields else exportFields
            status == "SKIPPED" && reason == "NO_CHANGES" -> snapshotFields
            else -> fields
        }
        if (receipt.keys != expectedFields) return unknown
        val applied = when (val value = receipt["appliedToSource"]) {
            null -> false
            is JsonPrimitive -> {
                if (value.isString || value.content != "true") return unknown
                true
            }
            else -> return unknown
        }
        if (status == "EXPORTED" || (status == "SKIPPED" && reason == "NO_CHANGES")) {
            val manifest = text("manifestDigest").orEmpty()
            val baseline = text("baselineDigest").orEmpty()
            val files = count("fileCount") ?: return unknown
            val deleted = count("deletedCount") ?: return unknown
            if (!digest.matches(manifest) || !digest.matches(baseline) ||
                files !in 0..2048 || deleted !in 0..1_000_000
            ) return unknown
            if (status == "EXPORTED") {
                if (reason != "EXPORTED" || manifest == baseline || files + deleted == 0 ||
                    !digest.matches(text("markerDigest").orEmpty()) ||
                    text("directoryName") != task.taskId || !directory.matches(task.taskId)
                ) return unknown
                return TaskGuidance(
                    PresentationTone.INFO, "Worker reported a local export",
                    "Files exported: $files. Deletions listed: $deleted." +
                        (if (applied) " Accepted files were also applied to the project directory." else "") +
                        " Verify the copy on the worker. Merge status is unknown.",
                )
            }
            if (manifest != baseline || files != 0 || deleted != 0) return unknown
            return TaskGuidance(
                PresentationTone.NEUTRAL, "No file changes",
                "The worker skipped export because the snapshot matched the baseline.",
            )
        }
        val detail = when (status) {
            "SKIPPED" -> when (reason) {
                "NOT_CONFIGURED" -> "No output folder is configured."
                "WORKSPACE_MISSING" -> "The worker could not find the workspace."
                "QUARANTINED" -> "The workspace is quarantined."
                else -> return unknown
            }
            "FAILED" -> when (reason) {
                "PERMISSION_DENIED" -> "The worker lacks permission to export."
                "SNAPSHOT_MISMATCH" -> "The snapshot changed before export."
                "OUTPUT_INVALID" -> "The worker could not validate the output."
                "EXPORT_FAILED" -> "The worker could not export the files."
                "APPLY_CONFLICT" -> "The project changed after the task started, so the accepted files were not applied."
                "APPLY_FAILED" -> "The worker could not apply the accepted files to the project."
                else -> return unknown
            }
            else -> return unknown
        }
        val title = if (status == "SKIPPED") "Export skipped" else "Export failed"
        return TaskGuidance(PresentationTone.WARNING, title, "$detail Check the Web console before continuing.")
    }
}
