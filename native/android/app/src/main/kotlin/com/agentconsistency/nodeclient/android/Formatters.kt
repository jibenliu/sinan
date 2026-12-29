package com.agentconsistency.nodeclient.android

import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter

/** Pure formatting helpers shared by the Compose UI and JVM unit tests. */
object Formatters {
    private val clockFormatter: DateTimeFormatter = DateTimeFormatter.ofPattern("HH:mm:ss")

    /** Formats a controller `tasksUpdatedAt`/`detailUpdatedAt` millis value as local wall-clock time. */
    fun formatClockTime(epochMillis: Long?, zone: ZoneId = ZoneId.systemDefault()): String {
        if (epochMillis == null) return "not yet"
        return clockFormatter.format(Instant.ofEpochMilli(epochMillis).atZone(zone))
    }

    /** Parses an ISO-8601 timestamp from the coordinator; returns null when unparseable. */
    fun parseIsoOrNull(text: String?): Long? {
        val value = text?.trim().orEmpty()
        if (value.isEmpty()) return null
        return try {
            java.time.OffsetDateTime.parse(value).toInstant().toEpochMilli()
        } catch (_: Exception) {
            try {
                Instant.parse(value).toEpochMilli()
            } catch (_: Exception) {
                null
            }
        }
    }

    /** Formats an ISO-8601 timestamp as local wall-clock time (or "—" when absent). */
    fun formatIsoTime(text: String?, zone: ZoneId = ZoneId.systemDefault()): String {
        if (text.isNullOrBlank()) return "—"
        val millis = parseIsoOrNull(text)
        return if (millis == null) text else formatClockTime(millis, zone)
    }

    /** Truncates long digests for compact display while keeping the prefix readable. */
    fun shortDigest(value: String?, length: Int = 18): String {
        val trimmed = value?.trim().orEmpty()
        if (trimmed.isEmpty()) return "—"
        if (trimmed.length <= length) return trimmed
        return trimmed.take(length) + "…"
    }
}
