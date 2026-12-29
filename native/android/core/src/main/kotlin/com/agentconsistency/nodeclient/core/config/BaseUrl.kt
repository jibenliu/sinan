package com.agentconsistency.nodeclient.core.config

import java.net.URI
import java.net.URISyntaxException

/** Validation failures for [BaseUrl.parse]. Messages are user-facing. */
enum class BaseUrlError(val message: String) {
    EMPTY("URL must not be empty."),
    CONTAINS_WHITESPACE("URL must not contain whitespace or control characters."),
    INVALID_URL("URL is not a valid absolute URL."),
    UNSUPPORTED_SCHEME("URL scheme is not supported; use http:// or https://."),
    MISSING_HOST("URL must include a host."),
    CREDENTIALS_NOT_ALLOWED("URL must not embed credentials."),
    QUERY_OR_FRAGMENT_NOT_ALLOWED("URL must not include a query string or fragment."),
    PATH_NOT_ALLOWED("Base URL must be an origin with no path; the web client/edge serves /api and /identity at the root."),
    INVALID_PORT("URL port must be between 1 and 65535."),
}

class BaseUrlException(val error: BaseUrlError) : IllegalArgumentException(error.message)

/**
 * Validated origin for the web client (dev mode) or the Caddy/oauth2-proxy edge
 * (trusted web-login mode).
 *
 * The native client never talks directly to the coordinator: it uses the
 * browser-facing `/api/v1` route allowlist and `/identity` on this origin, so the
 * same identity boundary, route allowlist and trusted project-claim handling
 * apply as for the web client and the iOS client.
 */
class BaseUrl private constructor(
    val scheme: String,
    val host: String,
    val port: Int?,
) {
    /** Normalized origin, e.g. `https://sinan.example.com` or `http://127.0.0.1:8081`. */
    val origin: String =
        buildString {
            append(scheme)
            append("://")
            append(if (host.contains(":")) "[$host]" else host)
            if (port != null) {
                append(":")
                append(port)
            }
        }

    val isSecure: Boolean get() = scheme == "https"

    val isLoopback: Boolean
        get() {
            val value = host
            if (value == "localhost" || value == "::1" || value == "0:0:0:0:0:0:0:1") return true
            if (value.startsWith("127.")) {
                val parts = value.split(".")
                return parts.size == 4 && parts.all { part ->
                    val number = part.toIntOrNull() ?: return@all false
                    number in 0..255
                }
            }
            return false
        }

    /** Origin plus the given login path (default `/identity`). */
    fun loginUrl(path: String = "/identity"): String {
        val trimmed = path.trim()
        val normalized = when {
            trimmed.isEmpty() -> "/identity"
            trimmed.startsWith("/") -> trimmed
            else -> "/$trimmed"
        }
        return origin + normalized
    }

    /**
     * `/api` + path, with optional query parameters. `path` must start with `/`.
     * Query values are percent-encoded (spaces as `%20`).
     */
    fun apiUrl(path: String, query: List<Pair<String, String>> = emptyList()): String {
        val normalized = if (path.startsWith("/")) path else "/$path"
        return withQuery(origin + "/api" + normalized, query)
    }

    /**
     * Browser-facing URL at this origin (`path` defaults to the Web console
     * root), with optional query parameters. Query keys/values are
     * percent-encoded (spaces as `%20`) and never include credentials.
     */
    fun webUrl(path: String = "/", query: List<Pair<String, String>> = emptyList()): String {
        val normalized = if (path.startsWith("/")) path else "/$path"
        return withQuery(origin + normalized, query)
    }

    private fun withQuery(base: String, query: List<Pair<String, String>>): String {
        if (query.isEmpty()) return base
        val queryText = query.joinToString("&") { (key, value) ->
            "${encodeQueryComponent(key)}=${encodeQueryComponent(value)}"
        }
        return "$base?$queryText"
    }

    override fun equals(other: Any?): Boolean = other is BaseUrl && other.origin == origin

    override fun hashCode(): Int = origin.hashCode()

    override fun toString(): String = origin

    companion object {
        fun parse(raw: String): BaseUrl {
            val trimmed = raw.trim()
            if (trimmed.isEmpty()) throw BaseUrlException(BaseUrlError.EMPTY)
            if (trimmed.any { it.isWhitespace() || it.code < 0x20 || it.code == 0x7F }) {
                throw BaseUrlException(BaseUrlError.CONTAINS_WHITESPACE)
            }
            val uri: URI = try {
                URI(trimmed)
            } catch (_: URISyntaxException) {
                throw BaseUrlException(BaseUrlError.INVALID_URL)
            }
            val scheme = (uri.scheme ?: "").lowercase()
            if (scheme != "http" && scheme != "https") {
                throw BaseUrlException(BaseUrlError.UNSUPPORTED_SCHEME)
            }
            val rawHost = uri.host
            if (rawHost.isNullOrEmpty()) throw BaseUrlException(BaseUrlError.MISSING_HOST)
            if (uri.rawUserInfo != null) throw BaseUrlException(BaseUrlError.CREDENTIALS_NOT_ALLOWED)
            if (uri.rawQuery != null || uri.rawFragment != null) {
                throw BaseUrlException(BaseUrlError.QUERY_OR_FRAGMENT_NOT_ALLOWED)
            }
            val port = if (uri.port == -1) null else uri.port
            if (port != null && port !in 1..65535) {
                throw BaseUrlException(BaseUrlError.INVALID_PORT)
            }
            val path = uri.rawPath ?: ""
            if (path.isNotEmpty() && path != "/") {
                throw BaseUrlException(BaseUrlError.PATH_NOT_ALLOWED)
            }
            // Java URI keeps IPv6 literals bracketed (`[::1]`); store the bare
            // host and re-add brackets when rendering the origin.
            val host = rawHost.removePrefix("[").removeSuffix("]").lowercase()
            if (host.isEmpty()) throw BaseUrlException(BaseUrlError.MISSING_HOST)
            return BaseUrl(scheme = scheme, host = host, port = port)
        }

        /** Percent-encode one URL path segment (matches Python `quote(value, safe="")`). */
        fun encodePathSegment(value: String): String {
            val allowed = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
            val builder = StringBuilder()
            for (byte in value.toByteArray(Charsets.UTF_8)) {
                val char = (byte.toInt() and 0xFF).toChar()
                if (char in allowed) {
                    builder.append(char)
                } else {
                    builder.append('%')
                    builder.append("0123456789ABCDEF"[(byte.toInt() shr 4) and 0x0F])
                    builder.append("0123456789ABCDEF"[byte.toInt() and 0x0F])
                }
            }
            return builder.toString()
        }

        private fun encodeQueryComponent(value: String): String {
            val allowed = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
            val builder = StringBuilder()
            for (byte in value.toByteArray(Charsets.UTF_8)) {
                val char = (byte.toInt() and 0xFF).toChar()
                if (char in allowed) {
                    builder.append(char)
                } else {
                    builder.append('%')
                    builder.append("0123456789ABCDEF"[(byte.toInt() shr 4) and 0x0F])
                    builder.append("0123456789ABCDEF"[byte.toInt() and 0x0F])
                }
            }
            return builder.toString()
        }
    }
}
