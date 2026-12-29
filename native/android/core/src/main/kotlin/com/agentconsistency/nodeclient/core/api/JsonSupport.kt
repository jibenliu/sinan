@file:OptIn(kotlinx.serialization.ExperimentalSerializationApi::class)

package com.agentconsistency.nodeclient.core.api

import kotlinx.serialization.KSerializer
import kotlinx.serialization.SerializationException
import kotlinx.serialization.descriptors.PrimitiveKind
import kotlinx.serialization.descriptors.PrimitiveSerialDescriptor
import kotlinx.serialization.descriptors.SerialDescriptor
import kotlinx.serialization.encoding.Decoder
import kotlinx.serialization.encoding.Encoder
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonDecoder
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.longOrNull

/** Shared JSON configuration for wire payloads and persisted non-secret settings. */
object JsonSupport {
    val json: Json = Json {
        ignoreUnknownKeys = true
        // Tolerate missing/null optional fields and older/newer coordinator payloads.
        explicitNulls = false
        coerceInputValues = true
        encodeDefaults = true
    }

    /** Pretty printer used by the goal editor preview and tests. */
    val prettyJson: Json = Json {
        ignoreUnknownKeys = true
        explicitNulls = false
        coerceInputValues = true
        encodeDefaults = true
        prettyPrint = true
        prettyPrintIndent = "  "
    }
}

/**
 * String serializer that tolerates a numeric or boolean JSON scalar where the
 * coordinator/contract historically used a string (for example `rev` or
 * `taskRev`). Encoding always writes a JSON string.
 */
object FlexibleStringSerializer : KSerializer<String> {
    override val descriptor: SerialDescriptor =
        PrimitiveSerialDescriptor("com.agentconsistency.FlexibleString", PrimitiveKind.STRING)

    override fun serialize(encoder: Encoder, value: String) {
        encoder.encodeString(value)
    }

    override fun deserialize(decoder: Decoder): String {
        val jsonDecoder = decoder as? JsonDecoder ?: return decoder.decodeString()
        return scalarText(jsonDecoder.decodeJsonElement())
            ?: throw SerializationException("expected a string or number value")
    }
}

/** Nullable variant of [FlexibleStringSerializer]. */
object FlexibleNullableStringSerializer : KSerializer<String?> {
    override val descriptor: SerialDescriptor =
        PrimitiveSerialDescriptor("com.agentconsistency.FlexibleNullableString", PrimitiveKind.STRING)

    override fun serialize(encoder: Encoder, value: String?) {
        if (value == null) encoder.encodeNull() else encoder.encodeString(value)
    }

    override fun deserialize(decoder: Decoder): String? {
        val jsonDecoder = decoder as? JsonDecoder ?: return decoder.decodeString()
        return scalarText(jsonDecoder.decodeJsonElement())
    }
}

private fun scalarText(element: JsonElement): String? {
    if (element is JsonNull) return null
    if (element !is JsonPrimitive) return null
    if (element.isString) return element.content
    return element.content
}

/**
 * Formats a JSON value for display in approval bound facts, goal details and
 * control receipts without exposing raw JSON syntax for simple scalars.
 */
fun JsonElement.displayText(): String {
    if (this is JsonNull) return "null"
    if (this is JsonPrimitive) {
        return when {
            isString -> content
            booleanOrNull != null -> booleanOrNull.toString()
            longOrNull != null -> longOrNull.toString()
            else -> contentOrNull ?: content
        }
    }
    if (this is kotlinx.serialization.json.JsonArray) {
        return joinToString(", ") { it.displayText() }
    }
    return toString()
}
