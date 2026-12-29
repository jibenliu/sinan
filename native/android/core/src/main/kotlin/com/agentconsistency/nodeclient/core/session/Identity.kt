package com.agentconsistency.nodeclient.core.session

import com.agentconsistency.nodeclient.core.api.JsonSupport
import com.agentconsistency.nodeclient.core.config.BaseUrl
import com.agentconsistency.nodeclient.core.config.IdentityMode
import kotlinx.serialization.Serializable

/**
 * `GET /identity` response from the web client. In trusted-header mode the web
 * client reports the subject injected by the edge and the project claims
 * parsed from the trusted header.
 */
@Serializable
data class IdentityInfo(
    val mode: String = "unknown",
    val actor: String? = null,
    val authenticated: Boolean? = null,
    val actorEditable: Boolean? = null,
    val projects: List<String> = emptyList(),
    val identityHeader: String? = null,
    val projectClaimsHeader: String? = null,
    val code: String? = null,
    val message: String? = null,
) {
    val isTrusted: Boolean
        get() = mode == "trusted-header" || mode == "trusted" || mode == "trusted_header"

    val isAuthenticated: Boolean
        get() = authenticated == true

    val trimmedActor: String?
        get() = actor?.trim()?.takeIf { it.isNotEmpty() }

    val trimmedProjects: List<String>
        get() = projects.map { it.trim() }.filter { it.isNotEmpty() }

    companion object {
        fun decode(json: String): IdentityInfo? = try {
            JsonSupport.json.decodeFromString(serializer(), json)
        } catch (_: Exception) {
            null
        }
    }
}

/**
 * A cookie snapshot extracted from the WebView's cookie store. Core matching
 * logic lives in [CookieHeaderBuilder] so only the edge's own cookies (never
 * IdP cookies) are handed to the API client.
 */
data class CookieRecord(
    val name: String,
    val value: String,
    val domain: String,
    val path: String = "/",
    val isSecure: Boolean = false,
    /** Epoch seconds; `null` means a session cookie with no expiry. */
    val expiresAtEpochSeconds: Long? = null,
) {
    /** Never includes the cookie value. */
    override fun toString(): String =
        "CookieRecord(name=$name, domain=$domain, path=$path, secure=$isSecure, value=<redacted>)"
}

object CookieHeaderBuilder {
    /**
     * Filter WebView cookies down to those RFC 6265 would send to the base
     * origin and build the `Cookie` header value. Cookies for other hosts (for
     * example the IdP's own domain) are excluded. Malformed names/values are
     * rejected defensively to prevent header injection.
     */
    fun header(
        baseUrl: BaseUrl,
        cookies: List<CookieRecord>,
        nowEpochSeconds: Long = System.currentTimeMillis() / 1000,
    ): String? {
        val eligible = eligibleCookies(
            scheme = baseUrl.scheme,
            host = baseUrl.host,
            requestPath = "/",
            cookies = cookies,
            nowEpochSeconds = nowEpochSeconds,
        )
        if (eligible.isEmpty()) return null
        return eligible.joinToString("; ") { "${it.name}=${it.value}" }
    }

    /** Parses an origin URL string and builds the cookie header for it. */
    fun headerForUrl(
        url: String,
        cookies: List<CookieRecord>,
        nowEpochSeconds: Long = System.currentTimeMillis() / 1000,
    ): String? {
        val base = try {
            BaseUrl.parse(url)
        } catch (_: Exception) {
            return null
        }
        return header(base, cookies, nowEpochSeconds)
    }

    /**
     * Parse a raw `Cookie` request header (for example from Android's
     * `CookieManager.getCookie(url)`, which already filters by URL) and rebuild
     * a validated header for [baseUrl]. The raw header is treated as belonging
     * to the base origin only: the WebView login flow must pass cookies read
     * for the edge origin, never IdP-origin cookies. Malformed pairs are
     * dropped; returns `null` when nothing valid remains.
     */
    fun fromRawHeader(
        rawHeader: String?,
        baseUrl: BaseUrl,
        nowEpochSeconds: Long = System.currentTimeMillis() / 1000,
    ): String? {
        if (rawHeader.isNullOrBlank()) return null
        val records = mutableListOf<CookieRecord>()
        for (part in rawHeader.split(';')) {
            val trimmed = part.trim()
            if (trimmed.isEmpty()) continue
            val separator = trimmed.indexOf('=')
            if (separator <= 0) continue
            val name = trimmed.substring(0, separator).trim()
            val value = trimmed.substring(separator + 1).trim()
            if (name.isEmpty()) continue
            records += CookieRecord(
                name = name,
                value = value,
                domain = baseUrl.host,
                path = "/",
                isSecure = baseUrl.isSecure,
                expiresAtEpochSeconds = null,
            )
        }
        return header(baseUrl, records, nowEpochSeconds)
    }

    fun eligibleCookies(
        scheme: String,
        host: String,
        requestPath: String,
        cookies: List<CookieRecord>,
        nowEpochSeconds: Long = System.currentTimeMillis() / 1000,
    ): List<CookieRecord> {
        val normalizedScheme = scheme.lowercase()
        val normalizedHost = host.lowercase()
        if (normalizedHost.isEmpty()) return emptyList()
        val path = requestPath.ifEmpty { "/" }
        val selected = mutableListOf<CookieRecord>()
        for (cookie in cookies) {
            if (!isValidName(cookie.name) || !isValidValue(cookie.value)) continue
            if (cookie.isSecure && normalizedScheme != "https") continue
            val expiresAt = cookie.expiresAtEpochSeconds
            if (expiresAt != null && expiresAt <= nowEpochSeconds) continue
            if (!domainMatches(cookie.domain, normalizedHost)) continue
            if (!pathMatches(cookie.path, path)) continue
            selected += cookie
        }
        // Longest path first, then name, for deterministic headers.
        return selected.sortedWith(
            compareByDescending<CookieRecord> { it.path.ifEmpty { "/" }.length }
                .thenBy { it.name },
        )
    }

    private fun domainMatches(cookieDomain: String, host: String): Boolean {
        var domain = cookieDomain.trim().lowercase()
        if (domain.isEmpty()) return false
        val isDomainCookie = domain.startsWith(".")
        if (isDomainCookie) domain = domain.drop(1)
        if (domain.isEmpty()) return false
        // IP addresses only match host-only cookies exactly; a Domain cookie
        // (leading dot) or suffix match is never valid for an IP literal.
        if (isIpAddress(host)) {
            return !isDomainCookie && host == domain
        }
        if (host == domain) return true
        return isDomainCookie && host.endsWith(".$domain")
    }

    private fun pathMatches(cookiePath: String, requestPath: String): Boolean {
        val path = cookiePath.ifEmpty { "/" }
        if (!path.startsWith("/")) return false
        if (path == "/") return true
        if (requestPath == path) return true
        if (path.endsWith("/")) return requestPath.startsWith(path)
        return requestPath.startsWith("$path/")
    }

    private fun isIpAddress(host: String): Boolean {
        if (host.contains(":")) return true
        val parts = host.split(".")
        return parts.size == 4 && parts.all { it.toIntOrNull() != null }
    }

    private fun isValidName(name: String): Boolean {
        if (name.isEmpty()) return false
        val separators = "()<>@,;:\\\"/[]?={} \t"
        for (char in name) {
            if (char.code <= 0x20 || char.code >= 0x7F) return false
            if (separators.contains(char)) return false
        }
        return true
    }

    private fun isValidValue(value: String): Boolean {
        for (char in value) {
            if (char.code < 0x20 || char.code == 0x7F || char == ';') return false
        }
        return true
    }
}

/**
 * Trusted-mode web session handed from the WebView login flow to the API
 * client. The cookie value is hidden from `toString`, never logged and never
 * persisted by the core.
 */
class TrustedWebSession(
    val cookieHeader: String,
    val identity: IdentityInfo,
) {
    val actor: String? get() = identity.trimmedActor
    val projects: List<String> get() = identity.trimmedProjects

    /**
     * Return a copy with a refreshed identity document while keeping the same
     * captured cookie header (used after verifying `/identity`).
     */
    fun replacingIdentity(identity: IdentityInfo): TrustedWebSession =
        TrustedWebSession(cookieHeader, identity)

    override fun equals(other: Any?): Boolean =
        other is TrustedWebSession && other.cookieHeader == cookieHeader && other.identity == identity

    override fun hashCode(): Int = 31 * cookieHeader.hashCode() + identity.hashCode()

    override fun toString(): String =
        "TrustedWebSession(actor=${actor ?: "none"}, projects=${projects.joinToString(",")}, cookie=<redacted>)"
}

/**
 * Resolved request identity. Dev mode sends `X-Actor`; trusted mode sends the
 * oauth2-proxy session cookie and never sends `X-Actor`.
 */
sealed interface ClientIdentity {
    val mode: IdentityMode
    val actor: String?
    val projects: List<String>

    data class Dev(override val actor: String) : ClientIdentity {
        override val mode: IdentityMode get() = IdentityMode.DEV
        override val projects: List<String> get() = emptyList()
        override fun toString(): String = "ClientIdentity.dev(actor=$actor)"
    }

    data class Trusted(val session: TrustedWebSession) : ClientIdentity {
        override val mode: IdentityMode get() = IdentityMode.TRUSTED
        override val actor: String? get() = session.actor
        override val projects: List<String> get() = session.projects
        override fun toString(): String = "ClientIdentity.trusted(${session})"
    }
}
