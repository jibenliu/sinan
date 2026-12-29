package com.agentconsistency.nodeclient.core

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.api.HttpResponse
import com.agentconsistency.nodeclient.core.api.NodeClientApi
import com.agentconsistency.nodeclient.core.config.ClientConfiguration
import com.agentconsistency.nodeclient.core.config.IdentityMode
import com.agentconsistency.nodeclient.core.session.ClientIdentity
import com.agentconsistency.nodeclient.core.session.IdentityInfo
import com.agentconsistency.nodeclient.core.session.TrustedWebSession
import com.agentconsistency.nodeclient.core.state.ClientController
import com.agentconsistency.nodeclient.core.state.InMemoryClientSettingsStore
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonPrimitive
import java.net.ConnectException
import java.net.URI
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

private fun devDiscoveryConfig(
    baseUrl: String = "http://127.0.0.1:8081",
    projectId: String = "P9",
    refreshSeconds: Int = 0,
    actor: String = "actor:U7",
): ClientConfiguration = ClientConfiguration(
    baseUrl = baseUrl,
    identityMode = IdentityMode.DEV,
    devActor = actor,
    projectId = projectId,
    refreshSeconds = refreshSeconds,
)

private fun trustedDiscoveryConfig(
    baseUrl: String = "https://sinan.example.com",
    projectId: String = "P9",
    refreshSeconds: Int = 0,
): ClientConfiguration = ClientConfiguration(
    baseUrl = baseUrl,
    identityMode = IdentityMode.TRUSTED,
    projectId = projectId,
    refreshSeconds = refreshSeconds,
)

/** Regression tests for PR1 project discovery (`GET /api/v1/projects`). */
class ProjectDiscoveryApiTests {
    @Test
    fun fetchProjectsUsesGetPipelineAndDevHeaders() = runBlocking {
        val legacy = projectJson(
            projectId = "P8",
            displayName = "",
            kind = "unknown",
            registered = false,
            sourceLabel = "",
            hostId = "",
            hostLabel = "",
            workerNodeId = null,
            workerOnline = null,
            gitRemoteIdentity = null,
            profileSummary = null,
            nodeCount = 1,
            onlineNodeCount = 1,
            createdAt = null,
            updatedAt = null,
        )
        val transport = MockTransport { jsonResponse(projectsJson(listOf(projectJson(), legacy))) }
        val api = devApi(transport)

        val projects = api.fetchProjects()

        val request = transport.last()
        assertEquals("GET", request.method)
        assertEquals("http://127.0.0.1:8081/api/v1/projects", request.url)
        assertEquals("actor:U7", request.headers["X-Actor"])
        assertNull(request.headers["Cookie"])
        assertNull(request.headers["Idempotency-Key"])
        assertNull(request.headers["Content-Type"])
        assertNull(request.headers["X-Node-Id"])
        assertNull(request.headers["X-Node-Token"])
        assertEquals("application/json", request.headers["Accept"])
        assertEquals(NodeClientApi.USER_AGENT, request.headers["User-Agent"])
        assertEquals("no-store", request.headers["Cache-Control"])
        assertNull(request.body)

        assertEquals(listOf("P9", "P8"), projects.map { it.projectId })
        val registered = projects[0]
        assertEquals("Payments demo", registered.displayName)
        assertEquals("Payments demo", registered.displayLabel)
        assertEquals("git", registered.kind)
        assertEquals("git", registered.kindLabel)
        assertTrue(registered.registered)
        assertFalse(registered.isLegacy)
        assertEquals("payments-demo", registered.sourceLabel)
        assertEquals("host-1", registered.hostId)
        assertEquals("Host A", registered.hostDisplayLabel)
        assertEquals("N3", registered.workerNodeId)
        assertEquals(true, registered.workerOnline)
        assertEquals("github.com/example/payments-demo", registered.gitRemoteIdentity)
        assertEquals(
            listOf("isolated_copy", "git_worktree"),
            registered.profileSummary["allowedModes"]?.jsonArray?.map { it.jsonPrimitive.content },
        )
        assertEquals(2, registered.nodeCount)
        assertEquals(1, registered.onlineNodeCount)
        assertEquals("2026-12-22T08:00:00Z", registered.createdAt)
        assertEquals("2026-12-23T08:00:00Z", registered.updatedAt)

        val legacyProject = projects[1]
        assertEquals("", legacyProject.displayName)
        assertEquals("P8", legacyProject.displayLabel, "displayName fallback must use projectId")
        assertFalse(legacyProject.registered)
        assertTrue(legacyProject.isLegacy)
        assertEquals("unknown", legacyProject.kind)
        assertNull(legacyProject.workerNodeId)
        assertNull(legacyProject.workerOnline)
        assertNull(legacyProject.gitRemoteIdentity)
        assertNull(legacyProject.createdAt)
        assertNull(legacyProject.updatedAt)
        assertEquals(1, legacyProject.nodeCount)
        assertEquals(1, legacyProject.onlineNodeCount)
        assertTrue(legacyProject.profileSummary.isEmpty())
    }

    @Test
    fun fetchProjectsTrustedUsesCookieAndNeverActor() = runBlocking {
        val transport = MockTransport { jsonResponse("""{"projects":[]}""") }
        val api = trustedApi(transport, cookie = "oauth2_proxy=abc; oauth2_proxy_csrf=def")
        val projects = api.fetchProjects()
        assertTrue(projects.isEmpty())
        val request = transport.last()
        assertEquals("GET", request.method)
        assertEquals("https://sinan.example.com/api/v1/projects", request.url)
        assertEquals("oauth2_proxy=abc; oauth2_proxy_csrf=def", request.headers["Cookie"])
        assertNull(request.headers["X-Actor"])
        assertNull(request.headers["Idempotency-Key"])
        assertNull(request.headers["X-Node-Id"])
        assertNull(request.headers["X-Node-Token"])
    }

    @Test
    fun fetchProjectsDecodesMinimalEntriesAndToleratesUnknownFields() = runBlocking {
        val transport = MockTransport {
            jsonResponse(
                """{"projects":[
                    {"projectId":"P7","unknownField":{"secret":"path:/tmp/x"},"profileSummary":{"schemaVersion":"1"}},
                    {"projectId":"P6","displayName":"   ","kind":"weird","workerOnline":false,"nodeCount":3,"onlineNodeCount":2,"extra":true}
                ],"unexpectedTopLevel":"ignored"}""",
            )
        }
        val projects = devApi(transport).fetchProjects()
        assertEquals(2, projects.size)
        val minimal = projects[0]
        assertEquals("P7", minimal.projectId)
        assertEquals("", minimal.displayName)
        assertEquals("P7", minimal.displayLabel)
        assertFalse(minimal.registered)
        assertEquals("unknown", minimal.kindLabel)
        assertNull(minimal.workerNodeId)
        assertNull(minimal.workerOnline)
        assertEquals(0, minimal.nodeCount)
        assertEquals(0, minimal.onlineNodeCount)
        assertEquals("1", minimal.profileSummary["schemaVersion"]?.toString()?.trim('"'))

        val sparse = projects[1]
        assertEquals("P6", sparse.displayLabel, "whitespace displayName falls back to projectId")
        assertEquals("unknown", sparse.kindLabel)
        assertEquals(false, sparse.workerOnline)
        assertEquals(3, sparse.nodeCount)
        assertEquals(2, sparse.onlineNodeCount)

        val empty = MockTransport { jsonResponse("{}") }
        assertTrue(devApi(empty).fetchProjects().isEmpty())
    }

    @Test
    fun fetchProjectsPropagatesServerDecodeAndTransportErrors() = runBlocking {
        var response = errorResponse(403, "FORBIDDEN", "project claims do not allow this project")
        val transport = MockTransport { response }
        val api = devApi(transport)

        val forbidden = assertFailsWith<ClientError> { api.fetchProjects() }
        assertEquals(ClientError.Kind.FORBIDDEN, forbidden.kind)
        assertEquals("FORBIDDEN", forbidden.code)
        assertTrue(forbidden.message.contains("project claims"))
        assertEquals(1, transport.requests.size)

        response = errorResponse(401, "UNAUTHENTICATED", "missing identity")
        val unauth = assertFailsWith<ClientError> { api.fetchProjects() }
        assertTrue(unauth.isUnauthenticated)
        assertEquals(2, transport.requests.size)

        response = jsonResponse("not-json")
        val malformed = assertFailsWith<ClientError> { api.fetchProjects() }
        assertEquals(ClientError.Kind.INVALID_RESPONSE, malformed.kind)
        assertTrue(malformed.message.contains("unexpected response"))

        response = jsonResponse("""{"projects":"not-an-array"}""")
        val wrongShape = assertFailsWith<ClientError> { api.fetchProjects() }
        assertEquals(ClientError.Kind.INVALID_RESPONSE, wrongShape.kind)

        response = htmlResponse()
        val html = assertFailsWith<ClientError> { api.fetchProjects() }
        assertEquals(ClientError.Kind.INVALID_RESPONSE, html.kind)
        assertTrue(html.message.contains("HTML page"))

        val trusted = trustedApi(MockTransport { htmlResponse() })
        val trustedHtml = assertFailsWith<ClientError> { trusted.fetchProjects() }
        assertEquals(ClientError.Kind.UNAUTHENTICATED, trustedHtml.kind)

        val timeout = assertFailsWith<ClientError> {
            devApi(MockTransport { throw ConnectException("connection refused") }).fetchProjects()
        }
        assertEquals(ClientError.Kind.TRANSPORT, timeout.kind)
    }

    @Test
    fun fetchProjectsValidatesIdentityBeforeNetwork() = runBlocking {
        val transport = MockTransport()
        val mismatch = NodeClientApi(
            configuration = resolvedDevConfig(),
            identity = ClientIdentity.Trusted(
                TrustedWebSession("oauth2_proxy=x", IdentityInfo(mode = "trusted-header", authenticated = true, actor = "u")),
            ),
            transport = transport,
        )
        val mismatchError = assertFailsWith<ClientError> { mismatch.fetchProjects() }
        assertEquals(ClientError.Kind.CONFIGURATION, mismatchError.kind)
        assertTrue(mismatchError.message.contains("Identity mode does not match"))

        val noCookie = NodeClientApi(
            configuration = resolvedTrustedConfig(),
            identity = ClientIdentity.Trusted(TrustedWebSession("   ", IdentityInfo(mode = "trusted-header", authenticated = true, actor = "u"))),
            transport = transport,
        )
        val cookieError = assertFailsWith<ClientError> { noCookie.fetchProjects() }
        assertEquals(ClientError.Kind.UNAUTHENTICATED, cookieError.kind)

        val blankActor = NodeClientApi(
            configuration = resolvedDevConfig(),
            identity = ClientIdentity.Dev("  "),
            transport = transport,
        )
        val actorError = assertFailsWith<ClientError> { blankActor.fetchProjects() }
        assertEquals(ClientError.Kind.CONFIGURATION, actorError.kind)
        assertEquals(0, transport.requests.size)
    }
}

class ProjectDiscoveryControllerTests {
    private class Backend {
        var projectsResponse: HttpResponse = jsonResponse(
            projectsJson(
                listOf(
                    projectJson(),
                    projectJson(
                        projectId = "P8",
                        displayName = "",
                        registered = false,
                        workerNodeId = null,
                        workerOnline = null,
                    ),
                ),
            ),
        )
        var tasksResponse: HttpResponse = jsonResponse("""{"items":[],"nextCursor":"","hasMore":false}""")
        var identityResponse: HttpResponse = jsonResponse(identityJson())
        var observedLoadingProjects: Boolean? = null
        var controller: ClientController? = null
        val transport = MockTransport { request ->
            when (URI(request.url).path) {
                "/identity" -> identityResponse
                "/api/v1/tasks" -> tasksResponse
                "/api/v1/projects" -> {
                    observedLoadingProjects = controller?.state?.value?.isLoadingProjects
                    projectsResponse
                }
                else -> errorResponse(404, "NOT_FOUND", "unscripted ${request.url}")
            }
        }
    }

    @Test
    fun controllerLoadsProjectsLazilyAndKeepsLastListOnRefreshError() = runBlocking {
        val backend = Backend()
        var now = 1_700_000_000_000L
        val controller = ClientController(
            settingsStore = InMemoryClientSettingsStore(devDiscoveryConfig()),
            transportFactory = { backend.transport },
            clock = { now },
        )
        backend.controller = controller
        controller.start()
        var state = controller.state.value
        assertTrue(state.projects.isEmpty())
        assertNull(state.projectsError)
        assertFalse(state.isLoadingProjects)
        assertNull(state.projectsUpdatedAt)
        assertTrue(backend.transport.requests.none { URI(it.url).path == "/api/v1/projects" }, "start must not eagerly load projects")

        controller.loadProjects()
        state = controller.state.value
        assertEquals(true, backend.observedLoadingProjects, "isLoadingProjects must be set while the request runs")
        assertEquals(listOf("P9", "P8"), state.projects.map { it.projectId })
        assertEquals("Payments demo", state.projects[0].displayLabel)
        assertEquals("P8", state.projects[1].displayLabel)
        assertNull(state.projectsError)
        assertFalse(state.isLoadingProjects)
        assertEquals(now, state.projectsUpdatedAt)
        val projectsRequest = backend.transport.requests.single { URI(it.url).path == "/api/v1/projects" }
        assertEquals("GET", projectsRequest.method)
        assertEquals("actor:U7", projectsRequest.headers["X-Actor"])
        assertEquals("http://127.0.0.1:8081/api/v1/projects", projectsRequest.url)

        // A refresh error keeps the last successful list and records the error.
        now = 1_700_000_005_000L
        backend.projectsResponse = errorResponse(503, "UNAVAILABLE", "project registry down")
        controller.loadProjects()
        state = controller.state.value
        assertEquals(listOf("P9", "P8"), state.projects.map { it.projectId })
        assertTrue(state.projectsError!!.contains("503"))
        assertTrue(state.projectsError!!.contains("project registry down"))
        assertFalse(state.isLoadingProjects)
        assertEquals(1_700_000_000_000L, state.projectsUpdatedAt, "failed refresh must not advance projectsUpdatedAt")

        // Malformed payloads map to a decode error without wiping the list.
        backend.projectsResponse = jsonResponse("not-json")
        controller.loadProjects()
        state = controller.state.value
        assertEquals(listOf("P9", "P8"), state.projects.map { it.projectId })
        assertTrue(state.projectsError!!.contains("unexpected response"))
        assertFalse(state.isLoadingProjects)

        // A later success replaces the list and clears the error.
        now = 1_700_000_010_000L
        backend.projectsResponse = jsonResponse(projectsJson(listOf(projectJson(projectId = "P7", displayName = "Seventh"))))
        controller.loadProjects()
        state = controller.state.value
        assertEquals(listOf("P7"), state.projects.map { it.projectId })
        assertEquals("Seventh", state.projects.single().displayLabel)
        assertNull(state.projectsError)
        assertEquals(now, state.projectsUpdatedAt)
    }

    @Test
    fun controllerClearsProjectsOnForgetAndOriginChange() = runBlocking {
        val backend = Backend()
        val controller = ClientController(
            settingsStore = InMemoryClientSettingsStore(devDiscoveryConfig()),
            transportFactory = { backend.transport },
            clock = { 1_700_000_000_000L },
        )
        backend.controller = controller
        controller.start()
        controller.loadProjects()
        assertEquals(2, controller.state.value.projects.size)

        controller.forgetSession()
        var state = controller.state.value
        assertTrue(state.projects.isEmpty())
        assertNull(state.projectsError)
        assertFalse(state.isLoadingProjects)
        assertNull(state.projectsUpdatedAt)

        // Same origin/mode with a different project id keeps the project list.
        controller.loadProjects()
        assertEquals(2, controller.state.value.projects.size)
        controller.applyConfiguration(devDiscoveryConfig(projectId = "P8"))
        assertEquals(2, controller.state.value.projects.size, "project change alone must not clear project discovery")

        // Changing the dev actor changes the discovery identity: clear cached projects.
        backend.identityResponse = jsonResponse(identityJson(actor = "actor:U8"))
        controller.applyConfiguration(devDiscoveryConfig(actor = "actor:U8"))
        state = controller.state.value
        assertTrue(state.projects.isEmpty())
        assertNull(state.projectsError)
        assertNull(state.projectsUpdatedAt)
        assertEquals("actor:U8", state.identityInfo?.trimmedActor)

        // Reload under the new identity before checking origin changes.
        controller.loadProjects()
        assertEquals(2, controller.state.value.projects.size)

        // A different origin invalidates discovery state.
        controller.applyConfiguration(devDiscoveryConfig(baseUrl = "http://127.0.0.1:8082"))
        state = controller.state.value
        assertTrue(state.projects.isEmpty())
        assertNull(state.projectsError)
        assertFalse(state.isLoadingProjects)
        assertNull(state.projectsUpdatedAt)
        assertEquals("http://127.0.0.1:8082/identity", backend.transport.requests.last { URI(it.url).path == "/identity" }.url)
        assertTrue(backend.transport.requests.any { URI(it.url).host == "127.0.0.1" && URI(it.url).port == 8082 && URI(it.url).path == "/api/v1/tasks" })
    }

    @Test
    fun trustedLoadProjectsUsesCookieAndClearsOnSessionExpiry() = runBlocking {
        val backend = Backend()
        backend.identityResponse = jsonResponse(trustedIdentityJson(actor = "user:u1", projects = listOf("P9")))
        val controller = ClientController(
            settingsStore = InMemoryClientSettingsStore(trustedDiscoveryConfig()),
            transportFactory = { backend.transport },
            clock = { 1_700_000_000_000L },
        )
        backend.controller = controller
        controller.start()
        assertTrue(controller.state.value.needsSignIn)
        assertTrue(backend.transport.requests.isEmpty(), "trusted mode without a session must not load projects")

        controller.completeLogin("oauth2_proxy=session")
        controller.loadProjects()
        assertEquals(listOf("P9", "P8"), controller.state.value.projects.map { it.projectId })
        val projectsRequests = backend.transport.requests.filter { URI(it.url).path == "/api/v1/projects" }
        assertEquals(1, projectsRequests.size)
        assertEquals("oauth2_proxy=session", projectsRequests.single().headers["Cookie"])
        assertNull(projectsRequests.single().headers["X-Actor"])
        assertEquals("https://sinan.example.com/api/v1/projects", projectsRequests.single().url)

        backend.projectsResponse = HttpResponse(302, mapOf("location" to "/oauth2/sign_in"), ByteArray(0))
        controller.loadProjects()
        val state = controller.state.value
        assertFalse(state.isSignedIn)
        assertTrue(state.needsSignIn)
        assertTrue(state.projects.isEmpty())
        assertNull(state.projectsError)
        assertFalse(state.isLoadingProjects)
        assertNull(state.projectsUpdatedAt)
        assertNotNull(state.identityError)
        assertTrue(state.identityError!!.contains("sign in"))
    }

    @Test
    fun loadProjectsWithoutIdentityIsANoOp() = runBlocking {
        val transport = MockTransport { errorResponse(500, "UNEXPECTED", "should not be called") }
        val controller = ClientController(
            settingsStore = InMemoryClientSettingsStore(trustedDiscoveryConfig()),
            transportFactory = { transport },
        )
        controller.start()
        assertTrue(controller.state.value.canSignIn)
        assertFalse(controller.state.value.canUseApi)
        controller.loadProjects()
        val state = controller.state.value
        assertTrue(state.projects.isEmpty())
        assertNull(state.projectsError)
        assertFalse(state.isLoadingProjects)
        assertNull(state.projectsUpdatedAt)
        assertEquals(0, transport.requests.size)
    }
}
