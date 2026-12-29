package com.agentconsistency.nodeclient.core.logic

/**
 * Bounded, control-character-sanitized text for display in Compose.
 *
 * Compose `Text` renders its input literally (never as HTML), so escaping is
 * structural rather than markup-based: this helper only removes control
 * characters that could distort layout/logs and enforces a hard character
 * budget while retaining the original length for an explicit "display bounded"
 * note. It never interprets markup, URLs, scripts or escape sequences.
 */
data class BoundedText(
    /** Sanitized display copy, already ellipsized when cut (≤ the requested max length). */
    val text: String,
    val totalLength: Int,
    val truncated: Boolean,
) {
    /** Display copy (ellipsis included when truncated). */
    val display: String get() = text

    /** Short note for bounded display, empty when nothing was cut. */
    val note: String get() = if (truncated) "($totalLength characters total; display bounded)" else ""
}

object SafeText {
    /** Server-side/display cap for a steer instruction shown in the UI. */
    const val INSTRUCTION_DISPLAY_MAX = 1000

    /** Cap for a native receipt reason shown in status rows. */
    const val RECEIPT_REASON_DISPLAY_MAX = 512

    /** Cap for preview path/status/field text. */
    const val PREVIEW_FIELD_MAX = 512

    /** Cap for preview file status tokens. */
    const val PREVIEW_STATUS_MAX = 64

    /** Cap for preview schema version tokens. */
    const val PREVIEW_SCHEMA_MAX = 128

    /**
     * Remove C0/DEL control characters. Newlines and tabs are kept when
     * [keepNewlines] is true (diff excerpts and instructions may be multiline).
     */
    fun stripControlCharacters(value: String, keepNewlines: Boolean = true): String {
        if (value.none { it.code < 0x20 || it.code == 0x7F }) return value
        return buildString(value.length) {
            for (char in value) {
                val allowed = (keepNewlines && (char == '\n' || char == '\t')) ||
                    (char.code >= 0x20 && char.code != 0x7F)
                if (allowed) append(char)
            }
        }
    }

    /** Sanitize and bound text to at most [maxChars] characters, adding an ellipsis when cut. */
    fun bound(
        value: String,
        maxChars: Int,
        keepNewlines: Boolean = true,
    ): BoundedText {
        require(maxChars > 0) { "maxChars must be positive" }
        val sanitized = stripControlCharacters(value, keepNewlines = keepNewlines)
        val truncated = value.length > maxChars || sanitized.length > maxChars
        val text = if (sanitized.length <= maxChars) {
            sanitized
        } else {
            sanitized.take(maxChars - 1) + "…"
        }
        return BoundedText(text = text, totalLength = value.length, truncated = truncated)
    }

    /** Truncate a single-line preview field to [maxChars] (ellipsis included) after sanitizing. */
    fun field(value: String, maxChars: Int = PREVIEW_FIELD_MAX): String {
        val sanitized = stripControlCharacters(value, keepNewlines = false)
        return if (sanitized.length <= maxChars) sanitized else sanitized.take(maxChars - 1) + "…"
    }

    /** Bounded display for a server-provided steer instruction (1000 chars + total length note). */
    fun instruction(value: String?): BoundedText =
        bound(value.orEmpty(), INSTRUCTION_DISPLAY_MAX, keepNewlines = true)

    /** Bounded display for a native receipt reason. */
    fun receiptReason(value: String?): String =
        if (value.isNullOrEmpty()) "" else bound(value, RECEIPT_REASON_DISPLAY_MAX, keepNewlines = false).display
}
