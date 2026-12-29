package com.agentconsistency.nodeclient.android.platform

import com.agentconsistency.nodeclient.core.config.BaseUrl
import com.agentconsistency.nodeclient.core.session.CookieHeaderBuilder
import com.agentconsistency.nodeclient.core.session.IdentityInfo
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonPrimitive

/**
 * Pure logic for the trusted-mode WebView login handoff. Kept free of Android
 * imports so it is covered by ordinary JVM unit tests in the app module; the
 * WebView controller only supplies the evaluated page text and raw cookies.
 */
object WebLoginHandoff {
    /**
     * `WebView.evaluateJavascript` returns a JSON-encoded string
     * (`"{\"mode\":\"trusted-header\",...}"`). Decode it, parse the identity
     * document and return it only when it represents an authenticated trusted
     * subject with a non-empty actor. Intermediate IdP/redirect pages return
     * `null` so the login WebView keeps waiting.
     */
    fun identityFromJavascriptResult(raw: String?): IdentityInfo? {
        if (raw.isNullOrBlank()) return null
        val element = try {
            Json.parseToJsonElement(raw)
        } catch (_: Exception) {
            return null
        }
        val text = try {
            element.jsonPrimitive.content
        } catch (_: Exception) {
            return null
        }
        val trimmed = text.trim()
        if (trimmed.isEmpty()) return null
        val info = IdentityInfo.decode(trimmed) ?: return null
        return info.takeIf { it.isTrusted && it.isAuthenticated && !it.trimmedActor.isNullOrEmpty() }
    }

    /**
     * Handoff from `CookieManager.getCookie(loginUrl)` to the API client:
     * rebuild a validated `Cookie` header for the edge origin. Malformed pairs
     * are dropped; returns `null` when no usable cookie remains.
     */
    fun cookieHeader(
        baseUrl: BaseUrl,
        rawCookieHeader: String?,
        nowEpochSeconds: Long = System.currentTimeMillis() / 1000,
    ): String? = CookieHeaderBuilder.fromRawHeader(rawCookieHeader, baseUrl, nowEpochSeconds)
}
