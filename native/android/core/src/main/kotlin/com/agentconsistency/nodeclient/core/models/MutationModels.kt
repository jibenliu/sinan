package com.agentconsistency.nodeclient.core.models

import com.agentconsistency.nodeclient.core.api.FlexibleNullableStringSerializer
import com.agentconsistency.nodeclient.core.api.FlexibleStringSerializer
import kotlinx.serialization.KSerializer
import kotlinx.serialization.Serializable
import kotlinx.serialization.SerializationException
import kotlinx.serialization.descriptors.buildClassSerialDescriptor
import kotlinx.serialization.descriptors.element
import kotlinx.serialization.encoding.Decoder
import kotlinx.serialization.encoding.Encoder
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonDecoder
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonEncoder
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

// MARK: - P3 goal revision

/**
 * `POST /api/v1/tasks/{taskId}/goals` body. `expectedTaskRev` and
 * `parentGoalVersion` guard against revising a stale task snapshot; `reason`
 * is required and recorded in the goal version / task events.
 */
@Serializable
data class GoalRevisionRequest(
    val expectedTaskRev: String,
    val parentGoalVersion: String,
    val goal: Goal,
    val reason: String,
)

/**
 * `202` response from P3: a new goal version and a queued `START_RUN` command.
 * The task moves to `QUEUED`; the new run/epoch do **not** exist until the node
 * claims the command and starts the next run.
 */
@Serializable
data class GoalRevisionAccepted(
    val taskId: String,
    @Serializable(with = FlexibleStringSerializer::class) val goalVersion: String,
    @Serializable(with = FlexibleNullableStringSerializer::class) val previousGoalVersion: String? = null,
    val phase: String,
    @Serializable(with = FlexibleStringSerializer::class) val taskRev: String,
    val commandId: String,
)

// MARK: - Q6 context-manifest audit summaries

/**
 * Summary-only view of one Q6 ContextManifest audit record.
 *
 * Only summary metadata is decoded and retained: goal version, run/command
 * references, plan reference, P0/manifest digests, token estimate, renderer,
 * counts and timestamps. The raw manifest `includedEvidence`, `omittedEntries`
 * and `summarySources` contents are counted and discarded during decoding, so
 * evidence references, cookies or tokens never enter client state or the UI.
 */
@Serializable(with = ContextManifestSummarySerializer::class)
data class ContextManifestSummary(
    val manifestId: String,
    val taskId: String,
    val runId: String,
    val commandId: String? = null,
    val goalVersion: String,
    val p0Digest: String,
    val manifestDigest: String,
    val createdAt: String,
    val planRef: String = "",
    val renderer: String? = null,
    val tokenEstimate: String? = null,
    val tokenEstimateValue: Int? = null,
    val includedEvidenceCount: Int = 0,
    val omittedEntriesCount: Int = 0,
    val summarySourcesCount: Int = 0,
) {
    val goalLabel: String get() = "goal v$goalVersion"

    val countsText: String
        get() = "included $includedEvidenceCount · omitted $omittedEntriesCount · summary sources $summarySourcesCount"

    val tokenEstimateText: String get() = tokenEstimate ?: "not reported"

    val rendererText: String get() = renderer ?: "—"
}

object ContextManifestSummarySerializer : KSerializer<ContextManifestSummary> {
    override val descriptor = buildClassSerialDescriptor("com.agentconsistency.ContextManifestSummary") {
        element<String>("manifestId")
        element<String>("taskId")
        element<String>("runId")
        element<String?>("commandId", isOptional = true)
        element<String>("goalVersion")
        element<String>("p0Digest")
        element<String>("manifestDigest")
        element<String>("createdAt")
        element<String>("planRef", isOptional = true)
        element<String?>("renderer", isOptional = true)
        element<String?>("tokenEstimate", isOptional = true)
        element<Int?>("tokenEstimateValue", isOptional = true)
        element<Int>("includedEvidenceCount", isOptional = true)
        element<Int>("omittedEntriesCount", isOptional = true)
        element<Int>("summarySourcesCount", isOptional = true)
    }

    override fun serialize(encoder: Encoder, value: ContextManifestSummary) {
        val jsonEncoder = encoder as? JsonEncoder
            ?: throw SerializationException("ContextManifestSummary can only be encoded to JSON")
        jsonEncoder.encodeJsonElement(
            buildJsonObject {
                put("manifestId", value.manifestId)
                put("taskId", value.taskId)
                put("runId", value.runId)
                if (value.commandId != null) put("commandId", value.commandId)
                put("goalVersion", value.goalVersion)
                put("p0Digest", value.p0Digest)
                put("manifestDigest", value.manifestDigest)
                put("createdAt", value.createdAt)
                put("planRef", value.planRef)
                if (value.renderer != null) put("renderer", value.renderer)
                if (value.tokenEstimate != null) put("tokenEstimate", value.tokenEstimate)
                if (value.tokenEstimateValue != null) put("tokenEstimateValue", value.tokenEstimateValue)
                put("includedEvidenceCount", value.includedEvidenceCount)
                put("omittedEntriesCount", value.omittedEntriesCount)
                put("summarySourcesCount", value.summarySourcesCount)
            },
        )
    }

    override fun deserialize(decoder: Decoder): ContextManifestSummary {
        val jsonDecoder = decoder as? JsonDecoder
            ?: throw SerializationException("ContextManifestSummary can only be decoded from JSON")
        val element = jsonDecoder.decodeJsonElement()
        val record = element as? JsonObject
            ?: throw SerializationException("context-manifests items must be JSON objects")
        return summaryFromRecord(record)
    }

    private fun summaryFromRecord(record: JsonObject): ContextManifestSummary {
        val manifest = record.objectValue("manifest")
        val goalVersion = record.text("goalVersion") ?: manifest?.text("goalVersion") ?: ""
        val p0Digest = record.text("p0Digest") ?: manifest?.text("p0Digest") ?: ""
        val createdAt = record.text("createdAt") ?: manifest?.text("createdAt") ?: ""

        val planRef: String
        val renderer: String?
        val tokenEstimateText: String?
        val tokenEstimateValue: Int?
        val includedCount: Int
        val omittedCount: Int
        val summarySourcesCount: Int

        if (manifest != null) {
            planRef = manifest.text("planRef") ?: ""
            renderer = manifest.objectValue("renderer")?.let { renderer ->
                val parts = listOfNotNull(
                    renderer.text("name")?.takeIf { it.isNotEmpty() },
                    renderer.text("version")?.takeIf { it.isNotEmpty() },
                )
                parts.joinToString(" ").takeIf { it.isNotEmpty() }
            }
            val tokenEstimate = manifest.objectValue("tokenEstimate")
            tokenEstimateValue = tokenEstimate?.intValue("value")
            tokenEstimateText = tokenEstimateValue?.let { value ->
                val method = tokenEstimate?.text("method")
                if (method.isNullOrEmpty()) "$value tokens" else "$value tokens ($method)"
            }
            includedCount = manifest.arraySize("includedEvidence")
            omittedCount = manifest.arraySize("omittedEntries")
            summarySourcesCount = manifest.arraySize("summarySources")
        } else {
            // Flat summary shape (e.g. re-decoding a serialized summary). Raw
            // manifest evidence is never present in this shape.
            planRef = record.text("planRef") ?: ""
            renderer = record.text("renderer")
            tokenEstimateValue = record.intValue("tokenEstimateValue")
            tokenEstimateText = record.text("tokenEstimate")
            includedCount = record.intValue("includedEvidenceCount") ?: 0
            omittedCount = record.intValue("omittedEntriesCount") ?: 0
            summarySourcesCount = record.intValue("summarySourcesCount") ?: 0
        }

        return ContextManifestSummary(
            manifestId = record.text("manifestId") ?: "",
            taskId = record.text("taskId") ?: "",
            runId = record.text("runId") ?: "",
            commandId = record.text("commandId"),
            goalVersion = goalVersion,
            p0Digest = p0Digest,
            manifestDigest = record.text("manifestDigest") ?: "",
            createdAt = createdAt,
            planRef = planRef,
            renderer = renderer,
            tokenEstimate = tokenEstimateText,
            tokenEstimateValue = tokenEstimateValue,
            includedEvidenceCount = includedCount,
            omittedEntriesCount = omittedCount,
            summarySourcesCount = summarySourcesCount,
        )
    }

    private fun JsonObject.text(key: String): String? {
        val element = this[key] ?: return null
        if (element is JsonNull) return null
        val primitive = element as? JsonPrimitive ?: return null
        return primitive.content.trim().takeIf { it.isNotEmpty() }
    }

    private fun JsonObject.intValue(key: String): Int? {
        val element = this[key] ?: return null
        if (element is JsonNull) return null
        val primitive = element as? JsonPrimitive ?: return null
        return primitive.content.trim().toIntOrNull()
    }

    private fun JsonObject.objectValue(key: String): JsonObject? = this[key] as? JsonObject

    private fun JsonObject.arraySize(key: String): Int = (this[key] as? JsonArray)?.size ?: 0
}

/** One Q6 page in server order (oldest first). Use `ContextAudit.newestFirst` for display. */
@Serializable
data class ContextManifestPage(
    val items: List<ContextManifestSummary> = emptyList(),
    val nextCursor: String = "",
    val hasMore: Boolean = false,
)
