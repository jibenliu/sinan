package com.agentconsistency.nodeclient.android

import com.agentconsistency.nodeclient.android.platform.WebLoginHandoff
import com.agentconsistency.nodeclient.core.config.BaseUrl
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import java.time.ZoneId
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

class WebLoginHandoffTest {
    private fun jsString(value: String): String = Json.encodeToString(value)

    @Test
    fun detectsAuthenticatedTrustedIdentityFromJavascriptResult() {
        val identityJson = """{"mode":"trusted-header","actor":"user:u1","authenticated":true,"actorEditable":false,"projects":["P9","P10"]}"""
        val info = assertNotNull(WebLoginHandoff.identityFromJavascriptResult(jsString(identityJson)))
        assertEquals("trusted-header", info.mode)
        assertEquals("user:u1", info.trimmedActor)
        assertEquals(listOf("P9", "P10"), info.trimmedProjects)
        assertTrue(info.isTrusted && info.isAuthenticated)

        // The page text may carry surrounding whitespace/newlines.
        assertNotNull(WebLoginHandoff.identityFromJavascriptResult(jsString("\n  $identityJson  \n")))
    }

    @Test
    fun ignoresIntermediateAndUnauthenticatedPages() {
        assertNull(WebLoginHandoff.identityFromJavascriptResult(null))
        assertNull(WebLoginHandoff.identityFromJavascriptResult(""))
        assertNull(WebLoginHandoff.identityFromJavascriptResult("null"))
        assertNull(WebLoginHandoff.identityFromJavascriptResult("\"<html>Sign in</html>\""))
        assertNull(WebLoginHandoff.identityFromJavascriptResult("not-json"))
        // Dev-mode identity page must not be accepted as a trusted login.
        assertNull(
            WebLoginHandoff.identityFromJavascriptResult(
                jsString("""{"mode":"dev","actor":"actor:U7","actorEditable":true,"projects":[]}"""),
            ),
        )
        // Trusted mode but not yet authenticated (edge error document).
        assertNull(
            WebLoginHandoff.identityFromJavascriptResult(
                jsString("""{"mode":"trusted-header","authenticated":false,"code":"UNAUTHENTICATED"}"""),
            ),
        )
        // Authenticated but no subject.
        assertNull(
            WebLoginHandoff.identityFromJavascriptResult(
                jsString("""{"mode":"trusted-header","actor":"  ","authenticated":true,"projects":["P9"]}"""),
            ),
        )
        // Unescaped page text (not a JSON-encoded JS string) is rejected.
        assertNull(WebLoginHandoff.identityFromJavascriptResult("""{"mode":"trusted-header","actor":"user:u1","authenticated":true}"""))
    }

    @Test
    fun handoffRebuildsValidatedCookieHeaderForEdgeOrigin() {
        val edge = BaseUrl.parse("https://sinan.example.com")
        assertEquals(
            "oauth2_proxy=abc; oauth2_proxy_csrf=def",
            WebLoginHandoff.cookieHeader(edge, "oauth2_proxy=abc; oauth2_proxy_csrf=def", nowEpochSeconds = 1_800_000_000L),
        )
        assertEquals(
            "oauth2_proxy=abc",
            WebLoginHandoff.cookieHeader(edge, " oauth2_proxy=abc ; ; bogus ; =bad ; bad;name", nowEpochSeconds = 1_800_000_000L),
        )
        assertNull(WebLoginHandoff.cookieHeader(edge, null, nowEpochSeconds = 1_800_000_000L))
        assertNull(WebLoginHandoff.cookieHeader(edge, "   ", nowEpochSeconds = 1_800_000_000L))
        assertNull(WebLoginHandoff.cookieHeader(edge, "bogus; =bad; bad;name", nowEpochSeconds = 1_800_000_000L))
    }
}

class FormattersTest {
    private val utc = ZoneId.of("UTC")

    @Test
    fun formatsClockTimesInRequestedZone() {
        assertEquals("not yet", Formatters.formatClockTime(null, utc))
        assertEquals("08:05:09", Formatters.formatClockTime(1_798_013_109_000L, utc))
    }

    @Test
    fun parsesIsoTimestamps() {
        assertEquals(1_798_013_100_000L, Formatters.parseIsoOrNull("2026-12-23T08:05:00Z"))
        assertEquals(1_798_013_100_000L, Formatters.parseIsoOrNull("2026-12-23T16:05:00+08:00"))
        assertNull(Formatters.parseIsoOrNull(null))
        assertNull(Formatters.parseIsoOrNull(""))
        assertNull(Formatters.parseIsoOrNull("not-a-timestamp"))
    }

    @Test
    fun formatsIsoTimeForDisplay() {
        assertEquals("—", Formatters.formatIsoTime(null, utc))
        assertEquals("08:05:00", Formatters.formatIsoTime("2026-12-23T08:05:00Z", utc))
        assertEquals("not-a-timestamp", Formatters.formatIsoTime("not-a-timestamp", utc))
    }

    @Test
    fun truncatesDigestsForDisplay() {
        assertEquals("—", Formatters.shortDigest(null))
        assertEquals("—", Formatters.shortDigest("  "))
        assertEquals("sha256:abc", Formatters.shortDigest("sha256:abc"))
        assertTrue(Formatters.shortDigest("sha256:" + "a".repeat(64)).endsWith("…"))
        assertEquals(19, Formatters.shortDigest("sha256:" + "a".repeat(64)).length)
    }
}
