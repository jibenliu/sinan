package com.agentconsistency.nodeclient.core.logic

import com.agentconsistency.nodeclient.core.api.JsonSupport
import com.agentconsistency.nodeclient.core.models.Goal
import com.agentconsistency.nodeclient.core.models.GoalRevisionRequest
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.encodeToJsonElement
import kotlinx.serialization.json.put

/**
 * User-facing failure for a task mutation (P3 goal revision, Q6 audit read).
 * `shouldRefresh` tells the caller to re-fetch task detail/list (and report
 * the refreshed snapshot) without fabricating success.
 */
data class MutationFailure(
    val title: String,
    val message: String,
    val hint: String? = null,
    val code: String? = null,
    val shouldRefresh: Boolean = false,
) {
    /** Single-line form used in banners and tests. */
    val combinedText: String
        get() = listOfNotNull(
            title.takeIf { it.isNotEmpty() },
            message.takeIf { it.isNotEmpty() },
            hint?.takeIf { it.isNotEmpty() },
        ).joinToString(" — ")
}

/** Shared pure helpers for P3/Q6 mutation planning and idempotency keys. */
object MutationSupport {
    fun trimmed(value: String): String = value.trim()

    fun containsControlCharacters(value: String, allowNewlines: Boolean = false): Boolean =
        value.any { char ->
            if (allowNewlines && (char == '\n' || char == '\t')) {
                false
            } else {
                char.code < 0x20 || char.code == 0x7F
            }
        }

    fun isNonNegativeInteger(value: String): Boolean {
        val text = trimmed(value)
        return text.isNotEmpty() && text.all { it in '0'..'9' }
    }

    /**
     * Stable 64-bit FNV-1a hex digest used only to keep goal-revision
     * idempotency keys compact and deterministic for an identical payload.
     */
    fun fnv1a64Hex(text: String): String {
        var hash = 0xcbf29ce484222325uL
        for (byte in text.toByteArray(Charsets.UTF_8)) {
            hash = hash xor byte.toUByte().toULong()
            hash *= 0x100000001b3uL
        }
        return hash.toString(16).padStart(16, '0')
    }

    /**
     * Compact canonical JSON (object keys sorted recursively) for client-side
     * idempotency keys; never sent or logged. Array order is preserved.
     */
    fun canonicalJson(element: JsonElement): String = when (element) {
        is JsonObject -> element.keys.sorted().joinToString(prefix = "{", postfix = "}", separator = ",") { key ->
            JsonPrimitive(key).toString() + ":" + canonicalJson(element.getValue(key))
        }

        is JsonArray -> element.joinToString(prefix = "[", postfix = "]", separator = ",") { canonicalJson(it) }

        is JsonNull -> "null"
        is JsonPrimitive -> element.toString()
    }

    /** Canonical JSON of the exact P3 payload that feeds the idempotency key. */
    fun canonicalGoalRevisionPayload(request: GoalRevisionRequest): String = canonicalJson(
        buildJsonObject {
            put("expectedTaskRev", request.expectedTaskRev)
            put("parentGoalVersion", request.parentGoalVersion)
            put("reason", request.reason)
            put(
                "goal",
                JsonSupport.json.encodeToJsonElement(Goal.serializer(), request.goal),
            )
        },
    )
}
