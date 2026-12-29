package com.agentconsistency.nodeclient.core.logic

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.models.TaskCommandRequest
import com.agentconsistency.nodeclient.core.models.TaskDetail
import java.time.OffsetDateTime
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.intOrNull

data class OutputApplyGuidance(
    val tone: PresentationTone,
    val title: String,
    val message: String,
    val retryAvailable: Boolean,
)

data class OutputApplyRetryPlan(
    val request: TaskCommandRequest,
    val idempotencyKey: String,
)

private data class ParsedOutputApply(
    val taskId: String,
    val projectId: String,
    val runId: String,
    val nodeId: String,
    val attempt: Int,
    val status: String,
    val reasonCode: String,
    val conflictCount: Int,
    val conflictPaths: List<String>,
)

private data class ParsedOutputApplyRetry(
    val commandId: String,
    val status: String,
    val runId: String,
    val targetNodeId: String,
)

/**
 * Validates and presents the separate project-apply projection exposed by Q1.
 * The receipt remains the immutable mirror record; only this projection changes
 * after an explicit retry.
 */
object OutputApplyPresentation {
    private val inFlightStatuses = setOf("PENDING", "DELIVERED", "ACCEPTED")
    private val retryStatuses = inFlightStatuses + setOf("APPLIED", "REJECTED", "UNKNOWN", "UNSUPPORTED", "EXPIRED")

    private fun text(obj: JsonObject, key: String): String? =
        (obj[key] as? JsonPrimitive)?.takeIf { it.isString }?.content

    private fun integer(obj: JsonObject, key: String): Int? =
        (obj[key] as? JsonPrimitive)?.takeUnless { it.isString }?.intOrNull

    private fun safeRelativePath(value: String): Boolean {
        if (value.isEmpty() || value.length > 200 || value != value.trim() ||
            value.startsWith("/") || value.contains("\\") ||
            value.any { it.code < 0x20 || it.code == 0x7F }
        ) return false
        return value.split("/").none { it.isEmpty() || it == "." || it == ".." }
    }

    private fun parse(task: TaskDetail): ParsedOutputApply? {
        val obj = task.outputApply as? JsonObject ?: return null
        val taskId = text(obj, "taskId") ?: return null
        val projectId = text(obj, "projectId") ?: return null
        val runId = text(obj, "runId") ?: return null
        val nodeId = text(obj, "nodeId") ?: return null
        val recordedAt = text(obj, "recordedAt") ?: return null
        if (taskId != task.taskId || projectId != task.projectId ||
            runId != task.currentRunId || nodeId != task.currentRunNodeId ||
            task.taskId.isBlank() || task.projectId.isBlank() ||
            task.currentRunId.isNullOrBlank() || task.currentRunNodeId.isNullOrBlank() ||
            runCatching { OffsetDateTime.parse(recordedAt) }.isFailure
        ) return null
        val attempt = integer(obj, "attempt") ?: return null
        val conflictCount = integer(obj, "conflictCount") ?: return null
        if (attempt !in 0..10_000 || conflictCount !in 0..1_000_000) return null
        val rawPaths = obj["conflictPaths"] as? JsonArray ?: return null
        if (rawPaths.size > 20) return null
        val paths = mutableListOf<String>()
        for (value in rawPaths) {
            val path = (value as? JsonPrimitive)?.takeIf { it.isString }?.content ?: return null
            if (!safeRelativePath(path) || path in paths) return null
            paths += path
        }
        val status = text(obj, "status") ?: return null
        val reason = text(obj, "reasonCode") ?: return null
        val applied = (status == "APPLIED" && reason == "APPLIED") ||
            (status == "SKIPPED" && reason == "NO_CHANGES")
        val conflict = status == "FAILED" && reason == "APPLY_CONFLICT"
        val failed = status == "FAILED" && reason == "APPLY_FAILED"
        if (!applied && !conflict && !failed) return null
        if (conflict) {
            if (conflictCount < 1 || paths.isEmpty() || paths.size > conflictCount) return null
        } else if (conflictCount != 0 || paths.isNotEmpty()) {
            return null
        }
        return ParsedOutputApply(
            taskId, projectId, runId, nodeId, attempt, status, reason, conflictCount, paths,
        )
    }

    private fun parseRetry(task: TaskDetail): ParsedOutputApplyRetry? {
        val obj = task.latestOutputApplyRetry as? JsonObject ?: return null
        val commandId = text(obj, "commandId") ?: return null
        val status = text(obj, "status") ?: return null
        val kind = text(obj, "kind") ?: return null
        val runId = text(obj, "runId") ?: return null
        val targetNodeId = text(obj, "targetNodeId") ?: return null
        val expectedPhase = text(obj, "expectedPhase") ?: return null
        if (commandId.isBlank() || kind != "RETRY_OUTPUT_APPLY" || status !in retryStatuses ||
            runId != task.currentRunId || targetNodeId != task.currentRunNodeId || expectedPhase != "DONE"
        ) return null
        return ParsedOutputApplyRetry(commandId, status, runId, targetNodeId)
    }

    fun guidance(task: TaskDetail): OutputApplyGuidance? {
        if (task.phase != "DONE") return null
        val apply = parse(task) ?: return null
        val retry = parseRetry(task)
        val busy = retry?.status in inFlightStatuses
        if (apply.status == "APPLIED") {
            return OutputApplyGuidance(
                PresentationTone.SUCCESS,
                "Accepted files applied",
                "The worker applied the accepted result to the project directory.",
                retryAvailable = false,
            )
        }
        if (apply.status == "SKIPPED") {
            return OutputApplyGuidance(
                PresentationTone.NEUTRAL,
                "No project changes to apply",
                "The accepted files already match the project baseline.",
                retryAvailable = false,
            )
        }
        val title = if (apply.reasonCode == "APPLY_CONFLICT") "Project apply conflict" else "Project apply failed"
        val detail = if (apply.reasonCode == "APPLY_CONFLICT") {
            "Conflicting project paths: ${apply.conflictPaths.joinToString(", ")}." +
                if (apply.conflictCount > apply.conflictPaths.size) {
                    " ... and ${apply.conflictCount - apply.conflictPaths.size} more conflict(s) not listed."
                } else ""
        } else {
            "Could not apply the accepted files to the project. Check project permissions, links and the worker log."
        }
        val retryNote = when {
            busy -> " Retry command ${retry?.commandId} is ${retry?.status}; wait for the worker."
            retry?.status == "REJECTED" -> " The last retry was rejected. Resolve the conflict and retry again."
            retry?.status == "APPLIED" -> " The worker reports the retry applied; refresh to confirm the project state."
            else -> ""
        }
        return OutputApplyGuidance(
            PresentationTone.ERROR,
            title,
            "$detail The accepted output mirror is preserved.$retryNote",
            retryAvailable = !busy,
        )
    }

    fun retryContext(task: TaskDetail): Pair<String, String>? {
        val apply = parse(task) ?: return null
        val retry = parseRetry(task)
        return apply.runId to (retry?.commandId ?: "initial")
    }

    fun retryInFlight(task: TaskDetail): Boolean {
        val retry = parseRetry(task) ?: return false
        return retry.status in inFlightStatuses
    }

    fun isFailed(task: TaskDetail): Boolean =
        parse(task)?.status == "FAILED"
}

object OutputApplyRetryPlanner {
    fun prepare(task: TaskDetail): OutputApplyRetryPlan {
        if (OutputApplyPresentation.guidance(task) == null) {
            throw ClientError.invalidRequest("No validated project-apply state is available. Refresh the task and retry.")
        }
        if (!OutputApplyPresentation.isFailed(task)) {
            throw ClientError.invalidRequest("The current accepted run has no failed project apply to retry.")
        }
        if (task.phase != "DONE") {
            throw ClientError.invalidRequest("Project apply retry requires the task to be DONE.")
        }
        val runId = task.currentRunId?.trim().orEmpty()
        val epoch = task.currentRunEpoch?.trim().orEmpty()
        val nodeId = task.currentRunNodeId?.trim().orEmpty()
        if (runId.isEmpty() || epoch.isEmpty() || nodeId.isEmpty()) {
            throw ClientError.invalidRequest("The accepted run, epoch or node is not known yet. Refresh the task and retry.")
        }
        val context = OutputApplyPresentation.retryContext(task)
            ?: throw ClientError.invalidRequest("No validated project-apply state is available. Refresh the task and retry.")
        if (OutputApplyPresentation.retryInFlight(task)) {
            throw ClientError.invalidRequest(
                "A project apply retry is already in flight. Wait for the worker and refresh the task."
            )
        }
        val request = TaskCommandRequest(
            expectedTaskRev = task.rev,
            runId = runId,
            epoch = epoch,
            kind = "RETRY_OUTPUT_APPLY",
            reason = "native client: retry project apply",
        )
        return OutputApplyRetryPlan(
            request = request,
            idempotencyKey = "nodeclient-output-apply-retry:${task.taskId}:$runId:${context.second}",
        )
    }
}
