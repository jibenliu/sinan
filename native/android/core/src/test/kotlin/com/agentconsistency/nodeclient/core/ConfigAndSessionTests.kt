package com.agentconsistency.nodeclient.core

import com.agentconsistency.nodeclient.core.config.BaseUrl
import com.agentconsistency.nodeclient.core.config.BaseUrlError
import com.agentconsistency.nodeclient.core.config.BaseUrlException
import com.agentconsistency.nodeclient.core.config.ClientConfiguration
import com.agentconsistency.nodeclient.core.config.ClientConfigurationCodec
import com.agentconsistency.nodeclient.core.config.ClientConfigurationField
import com.agentconsistency.nodeclient.core.config.ClientConfigurationResolver
import com.agentconsistency.nodeclient.core.config.ClientTaskId
import com.agentconsistency.nodeclient.core.config.IdentityMode
import com.agentconsistency.nodeclient.core.session.ClientIdentity
import com.agentconsistency.nodeclient.core.session.CookieHeaderBuilder
import com.agentconsistency.nodeclient.core.session.CookieRecord
import com.agentconsistency.nodeclient.core.session.IdentityInfo
import com.agentconsistency.nodeclient.core.session.TrustedWebSession
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

class BaseUrlTests {
    @Test
    fun parsesAndNormalizesOrigins() {
        assertEquals("http://127.0.0.1:8081", BaseUrl.parse("http://127.0.0.1:8081").origin)
        assertEquals("https://sinan.example.com", BaseUrl.parse("HTTPS://Sinan.Example.COM/").origin)
        assertEquals("http://localhost:8081", BaseUrl.parse("  http://localhost:8081  ").origin)
        assertEquals("http://[::1]:8081", BaseUrl.parse("http://[::1]:8081").origin)
        assertTrue(BaseUrl.parse("http://127.0.0.1:8081").isLoopback)
        assertTrue(BaseUrl.parse("http://localhost").isLoopback)
        assertTrue(BaseUrl.parse("http://[::1]").isLoopback)
        assertFalse(BaseUrl.parse("https://sinan.example.com").isLoopback)
        assertTrue(BaseUrl.parse("https://sinan.example.com").isSecure)
        assertFalse(BaseUrl.parse("http://127.0.0.1:8081").isSecure)
    }

    @Test
    fun buildsLoginAndApiUrls() {
        val base = BaseUrl.parse("https://sinan.example.com")
        assertEquals("https://sinan.example.com/identity", base.loginUrl())
        assertEquals("https://sinan.example.com/oauth2/sign_in", base.loginUrl("/oauth2/sign_in"))
        assertEquals("https://sinan.example.com/identity", base.loginUrl("identity"))
        assertEquals(
            "https://sinan.example.com/api/v1/tasks?projectId=P9&limit=50&creator=actor%3AU7",
            base.apiUrl(
                "/v1/tasks",
                listOf("projectId" to "P9", "limit" to "50", "creator" to "actor:U7"),
            ),
        )
        assertEquals(
            "https://sinan.example.com/api/v1/tasks/task%2F1",
            base.apiUrl("/v1/tasks/${BaseUrl.encodePathSegment("task/1")}"),
        )
        assertEquals("task%201", BaseUrl.encodePathSegment("task 1"))
        assertEquals("caf%C3%A9", BaseUrl.encodePathSegment("café"))
    }

    @Test
    fun rejectsInvalidBaseUrls() {
        fun fail(raw: String): BaseUrlError = assertFailsWith<BaseUrlException> { BaseUrl.parse(raw) }.error
        assertEquals(BaseUrlError.EMPTY, fail(""))
        assertEquals(BaseUrlError.EMPTY, fail("   "))
        assertEquals(BaseUrlError.CONTAINS_WHITESPACE, fail("https://host name"))
        assertEquals(BaseUrlError.UNSUPPORTED_SCHEME, fail("ftp://host"))
        assertEquals(BaseUrlError.UNSUPPORTED_SCHEME, fail("host:8081"))
        assertEquals(BaseUrlError.MISSING_HOST, fail("https:///path"))
        assertEquals(BaseUrlError.CREDENTIALS_NOT_ALLOWED, fail("https://user:pass@host"))
        assertEquals(BaseUrlError.QUERY_OR_FRAGMENT_NOT_ALLOWED, fail("https://host?x=1"))
        assertEquals(BaseUrlError.QUERY_OR_FRAGMENT_NOT_ALLOWED, fail("https://host#frag"))
        assertEquals(BaseUrlError.PATH_NOT_ALLOWED, fail("https://host/api"))
        assertEquals(BaseUrlError.INVALID_PORT, fail("https://host:99999"))
        assertEquals(BaseUrlError.INVALID_PORT, fail("https://host:0"))
    }
}

class ConfigurationTests {
    private val resolver = ClientConfigurationResolver()

    @Test
    fun resolvesValidDevConfiguration() {
        val resolution = resolver.resolve(ClientConfiguration())
        assertTrue(resolution.isValid)
        val resolved = assertNotNull(resolution.configuration)
        assertEquals("http://127.0.0.1:8081", resolved.baseUrl.origin)
        assertEquals(IdentityMode.DEV, resolved.identityMode)
        assertEquals("actor:U7", resolved.devActor)
        assertEquals("P9", resolved.projectId)
        assertEquals(3, resolved.refreshSeconds)
        assertTrue(resolved.autoRefreshEnabled)
        assertEquals("http://127.0.0.1:8081/identity", resolved.identityUrl)
    }

    @Test
    fun resolvesValidTrustedConfiguration() {
        val resolution = resolver.resolve(
            ClientConfiguration(
                baseUrl = "https://sinan.example.com",
                identityMode = IdentityMode.TRUSTED,
                devActor = "ignored",
                refreshSeconds = 0,
            ),
        )
        assertTrue(resolution.isValid)
        val resolved = assertNotNull(resolution.configuration)
        assertNull(resolved.devActor)
        assertFalse(resolved.autoRefreshEnabled)
        assertEquals("https://sinan.example.com/identity", resolved.identityUrl)
    }

    @Test
    fun trustedModeRequiresHttpsExceptLoopback() {
        val insecure = resolver.resolve(
            ClientConfiguration(baseUrl = "http://sinan.example.com", identityMode = IdentityMode.TRUSTED),
        )
        assertFalse(insecure.isValid)
        assertTrue(insecure.issues.any { it.field == ClientConfigurationField.BASE_URL && it.message.contains("https") })

        val loopback = resolver.resolve(
            ClientConfiguration(baseUrl = "http://127.0.0.1:8081", identityMode = IdentityMode.TRUSTED),
        )
        assertTrue(loopback.isValid)
    }

    @Test
    fun collectsAllConfigurationIssues() {
        val resolution = resolver.resolve(
            ClientConfiguration(
                baseUrl = "ftp://bad",
                identityMode = IdentityMode.DEV,
                devActor = "  ",
                projectId = "",
                refreshSeconds = 61,
                loginPath = "identity",
            ),
        )
        assertFalse(resolution.isValid)
        val fields = resolution.issues.map { it.field }.toSet()
        assertEquals(
            setOf(
                ClientConfigurationField.BASE_URL,
                ClientConfigurationField.DEV_ACTOR,
                ClientConfigurationField.PROJECT_ID,
                ClientConfigurationField.REFRESH_SECONDS,
                ClientConfigurationField.LOGIN_PATH,
            ),
            fields,
        )
    }

    @Test
    fun rejectsControlCharactersAndInvalidLimits() {
        val resolution = resolver.resolve(
            ClientConfiguration(
                projectId = "P9\nX",
                loginPath = "/identity x",
                refreshSeconds = -1,
            ),
        )
        assertFalse(resolution.isValid)
        assertTrue(resolution.issues.any { it.field == ClientConfigurationField.PROJECT_ID })
        assertTrue(resolution.issues.any { it.field == ClientConfigurationField.LOGIN_PATH })
        assertTrue(resolution.issues.any { it.field == ClientConfigurationField.REFRESH_SECONDS })

        val emptyLogin = resolver.resolve(ClientConfiguration(loginPath = " "))
        assertTrue(emptyLogin.issues.any { it.field == ClientConfigurationField.LOGIN_PATH })
    }

    @Test
    fun clientTaskIdIsUniqueAndPrefixed() {
        val first = ClientTaskId.make()
        val second = ClientTaskId.make()
        assertTrue(first.startsWith("android-task-"))
        assertTrue(Regex("^android-task-[0-9a-f]{8}-[0-9a-f]{8}$").matches(first))
        assertTrue(first != second)
        assertEquals(
            "android-task-12345678-ef012345",
            ClientTaskId.make(uuidProvider = { "12345678-aaaa-bbbb-cccc-abcdef012345" }),
        )
    }

    @Test
    fun settingsCodecRoundTripsWithoutSecrets() {
        val configuration = ClientConfiguration(
            baseUrl = "https://sinan.example.com",
            identityMode = IdentityMode.TRUSTED,
            devActor = "actor:U7",
            projectId = "P10",
            refreshSeconds = 10,
            loginPath = "/identity",
        )
        val encoded = ClientConfigurationCodec.encode(configuration)
        assertEquals(configuration, ClientConfigurationCodec.decode(encoded))
        assertFalse(encoded.lowercase().contains("cookie"))
        assertFalse(encoded.lowercase().contains("token"))
        assertFalse(encoded.lowercase().contains("secret"))
    }

    @Test
    fun settingsCodecFallsBackForCorruptOrFutureSchema() {
        assertNull(ClientConfigurationCodec.decode(null))
        assertNull(ClientConfigurationCodec.decode(""))
        assertNull(ClientConfigurationCodec.decode("{not json"))
        assertNull(ClientConfigurationCodec.decode("""{"schemaVersion":99,"baseUrl":"https://x.example"}"""))
        assertNull(ClientConfigurationCodec.decode("""{"schemaVersion":1,"identityMode":"bogus"}"""))
        assertNotNull(ClientConfigurationCodec.decode("""{"schemaVersion":1}"""))
    }
}

class IdentityCookieTests {
    @Test
    fun decodesIdentityInfoTolerantly() {
        val trusted = assertNotNull(
            IdentityInfo.decode(
                """{"mode":"trusted-header","actor":" user:u1 ","authenticated":true,"projects":["P9"," P10 "],"identityHeader":"X-Authenticated-Subject","unknownField":1}""",
            ),
        )
        assertTrue(trusted.isTrusted)
        assertTrue(trusted.isAuthenticated)
        assertEquals("user:u1", trusted.trimmedActor)
        assertEquals(listOf("P9", "P10"), trusted.trimmedProjects)

        val dev = assertNotNull(IdentityInfo.decode(identityJson(mode = "dev", actor = "actor:U7")))
        assertFalse(dev.isTrusted)
        assertFalse(dev.isAuthenticated)
        assertEquals("actor:U7", dev.trimmedActor)

        val unknownMode = assertNotNull(IdentityInfo.decode("""{"mode":"trusted_header","projects":null,"actor":null}"""))
        assertTrue(unknownMode.isTrusted)
        assertNull(unknownMode.trimmedActor)
        assertEquals(emptyList(), unknownMode.trimmedProjects)
    }

    @Test
    fun trustedSessionAndIdentityRedactCookieValue() {
        val info = IdentityInfo(mode = "trusted-header", actor = "user:u1", authenticated = true, projects = listOf("P9"))
        val session = TrustedWebSession("oauth2_proxy=super-secret-value", info)
        val identity = ClientIdentity.Trusted(session)
        assertFalse(session.toString().contains("super-secret-value"))
        assertFalse(identity.toString().contains("super-secret-value"))
        assertTrue(session.toString().contains("<redacted>"))
        assertEquals("user:u1", identity.actor)
        assertEquals(listOf("P9"), identity.projects)

        val dev = ClientIdentity.Dev("actor:U7")
        assertEquals(IdentityMode.DEV, dev.mode)
        assertEquals("actor:U7", dev.actor)
        assertEquals(emptyList(), dev.projects)
    }

    @Test
    fun cookieHeaderMatchesOnlyEdgeCookies() {
        val now = 1_800_000_000L
        val cookies = listOf(
            CookieRecord("oauth2_proxy", "edge-session", "sinan.example.com", "/", true, now + 3600),
            CookieRecord("oauth2_proxy_csrf", "csrf", ".sinan.example.com", "/", true, now + 3600),
            CookieRecord("idp_session", "idp-secret", "idp.example.org", "/", true, now + 3600),
            CookieRecord("old", "expired", "sinan.example.com", "/", true, now - 10),
            CookieRecord("plain", "not-for-https", "sinan.example.com", "/", false, null),
            CookieRecord("deep", "path", "sinan.example.com", "/oauth2", true, now + 3600),
        )
        val header = CookieHeaderBuilder.headerForUrl("https://sinan.example.com", cookies, now)
        assertEquals("oauth2_proxy=edge-session; oauth2_proxy_csrf=csrf; plain=not-for-https", header)
        assertFalse(header!!.contains("idp-secret"))
        assertFalse(header.contains("expired"))
        assertFalse(header.contains("deep=path"))
    }

    @Test
    fun cookieHeaderHonorsSchemeIpAndInjectionRules() {
        val now = 1_800_000_000L
        val secure = CookieRecord("s", "v", "127.0.0.1", "/", true, null)
        assertNull(CookieHeaderBuilder.headerForUrl("http://127.0.0.1:8081", listOf(secure), now))
        assertEquals("s=v", CookieHeaderBuilder.headerForUrl("https://127.0.0.1", listOf(secure), now))

        val domainCookieForIp = CookieRecord("s", "v", ".127.0.0.1", "/", false, null)
        assertNull(CookieHeaderBuilder.headerForUrl("http://127.0.0.1:8081", listOf(domainCookieForIp), now))

        val dotted = listOf(CookieRecord("d", "v", ".sinan.example.com", "/", false, null))
        assertEquals("d=v", CookieHeaderBuilder.headerForUrl("http://sinan.example.com", dotted, now))
        assertEquals("d=v", CookieHeaderBuilder.headerForUrl("http://app.sinan.example.com", dotted, now))
        assertNull(CookieHeaderBuilder.headerForUrl("http://other.example.com", dotted, now))
        assertNull(CookieHeaderBuilder.headerForUrl("http://sinan.example.com.evil.test", dotted, now))

        val injected = listOf(
            CookieRecord("bad;name", "v", "sinan.example.com", "/", false, null),
            CookieRecord("name", "bad;value", "sinan.example.com", "/", false, null),
            CookieRecord("name", "bad\nvalue", "sinan.example.com", "/", false, null),
            CookieRecord("ok", "value", "sinan.example.com", "/", false, null),
        )
        assertEquals("ok=value", CookieHeaderBuilder.headerForUrl("http://sinan.example.com", injected, now))
        assertNull(CookieHeaderBuilder.headerForUrl("not a url", listOf(CookieRecord("ok", "v", "h", "/")), now))
    }

    @Test
    fun fromRawHeaderRebuildsValidatedCookieHeader() {
        val base = BaseUrl.parse("https://sinan.example.com")
        assertEquals(
            "oauth2_proxy=abc; oauth2_proxy_csrf=def",
            CookieHeaderBuilder.fromRawHeader("oauth2_proxy=abc; oauth2_proxy_csrf=def", base),
        )
        assertEquals(
            "name=x; oauth2_proxy=a=b",
            CookieHeaderBuilder.fromRawHeader(" oauth2_proxy=a=b ; ; bogus ; =nope ; bad;name=x", base),
        )
        assertNull(CookieHeaderBuilder.fromRawHeader(null, base))
        assertNull(CookieHeaderBuilder.fromRawHeader("   ", base))
        assertNull(CookieHeaderBuilder.fromRawHeader("bogus; =nope; bad;name", base))
    }

    @Test
    fun cookieHeaderOrdersLongestPathThenName() {
        val now = 1_800_000_000L
        val cookies = listOf(
            CookieRecord("b", "2", "host.example", "/", false, null),
            CookieRecord("a", "1", "host.example", "/", false, null),
            CookieRecord("z", "3", "host.example", "/a/b", false, null),
        )
        val eligible = CookieHeaderBuilder.eligibleCookies(
            scheme = "http",
            host = "host.example",
            requestPath = "/a/b",
            cookies = cookies,
            nowEpochSeconds = now,
        )
        assertEquals(listOf("z", "a", "b"), eligible.map { it.name })
        assertEquals("z=3; a=1; b=2", eligible.joinToString("; ") { "${it.name}=${it.value}" })
    }
}
