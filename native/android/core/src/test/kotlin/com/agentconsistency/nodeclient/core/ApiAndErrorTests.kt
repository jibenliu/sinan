package com.agentconsistency.nodeclient.core

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.api.HttpRequest
import com.agentconsistency.nodeclient.core.api.HttpResponse
import com.agentconsistency.nodeclient.core.api.HttpTransport
import com.agentconsistency.nodeclient.core.api.LiveHttpTransport
import com.agentconsistency.nodeclient.core.api.NodeClientApi
import com.agentconsistency.nodeclient.core.config.ClientConfiguration
import com.agentconsistency.nodeclient.core.config.ClientConfigurationResolver
import com.agentconsistency.nodeclient.core.config.IdentityMode
import com.agentconsistency.nodeclient.core.logic.TaskCreateDraft
import com.agentconsistency.nodeclient.core.logic.TaskCreatePlanner
import com.agentconsistency.nodeclient.core.models.ApprovalDecisionRequest
import com.agentconsistency.nodeclient.core.models.TaskCommandRequest
import com.agentconsistency.nodeclient.core.models.TaskCreateRequest
import com.agentconsistency.nodeclient.core.models.GoalText
import com.agentconsistency.nodeclient.core.session.ClientIdentity
import com.agentconsistency.nodeclient.core.session.TrustedWebSession
import com.agentconsistency.nodeclient.core.session.IdentityInfo
import com.sun.net.httpserver.HttpServer
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import java.io.IOException
import java.net.ConnectException
import java.net.InetSocketAddress
import java.net.SocketTimeoutException
import javax.net.ssl.SSLException
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

class ClientErrorTests {
    @Test
    fun mapsHttpStatusesAndServerErrorPayload() {
        fun map(status: Int, body: String = "", contentType: String? = "application/json"): ClientError =
            ClientError.mapHttp(status, body.toByteArray(), contentType, IdentityMode.DEV)

        assertEquals(ClientError.Kind.BAD_REQUEST, map(400, """{"code":"BAD","message":"bad"}""").kind)
        val unauth = map(401, """{"code":"UNAUTHENTICATED","message":"sign in"}""")
        assertEquals(ClientError.Kind.UNAUTHENTICATED, unauth.kind)
        assertTrue(unauth.isUnauthenticated)
        assertEquals("HTTP 401 UNAUTHENTICATED: sign in", unauth.userFacingMessage)
        assertEquals(ClientError.Kind.FORBIDDEN, map(403).kind)
        assertEquals(ClientError.Kind.NOT_FOUND, map(404).kind)
        val conflict = map(409, """{"code":"REV_CONFLICT","message":"task revision changed"}""")
        assertEquals(ClientError.Kind.CONFLICT, conflict.kind)
        assertTrue(conflict.isStaleConflict)
        assertEquals("REV_CONFLICT", conflict.code)
        assertTrue(conflict.recoverySuggestion!!.contains("Refresh"))
        assertEquals(ClientError.Kind.GONE, map(410).kind)
        assertEquals(ClientError.Kind.PRECONDITION_FAILED, map(412).kind)
        assertEquals(ClientError.Kind.UNSUPPORTED, map(422).kind)
        val server = map(503, "")
        assertEquals(ClientError.Kind.SERVER, server.kind)
        assertTrue(server.isRetryable)
        assertEquals("The server returned HTTP 503.", server.message)
    }

    @Test
    fun mapsTrustedRedirectAndHtmlSignInPagesAsUnauthenticated() {
        val trustedRedirect = ClientError.mapHttp(302, ByteArray(0), null, IdentityMode.TRUSTED)
        assertEquals(ClientError.Kind.UNAUTHENTICATED, trustedRedirect.kind)
        assertTrue(trustedRedirect.isUnauthenticated)

        val devRedirect = ClientError.mapHttp(302, ByteArray(0), null, IdentityMode.DEV)
        assertEquals(ClientError.Kind.UNEXPECTED_REDIRECT, devRedirect.kind)
        assertTrue(devRedirect.isUnauthenticated)

        val trustedHtml = ClientError.mapHttp(200, "<!DOCTYPE html><html>Sign in</html>".toByteArray(), "text/html", IdentityMode.TRUSTED)
        assertEquals(ClientError.Kind.UNAUTHENTICATED, trustedHtml.kind)

        val devHtml = ClientError.mapHttp(200, "<html>Sign in</html>".toByteArray(), null, IdentityMode.DEV)
        assertEquals(ClientError.Kind.INVALID_RESPONSE, devHtml.kind)
        assertFalse(devHtml.isUnauthenticated)
    }

    @Test
    fun mapsTransportExceptions() {
        assertEquals(ClientError.Kind.TIMEOUT, ClientError.fromException(SocketTimeoutException("timeout")).kind)
        val connect = ClientError.fromException(ConnectException("refused"))
        assertEquals(ClientError.Kind.TRANSPORT, connect.kind)
        assertTrue(connect.message.contains("Could not connect"))
        assertTrue(ClientError.fromException(java.net.UnknownHostException("h")).message.contains("resolved"))
        assertTrue(ClientError.fromException(SSLException("bad cert")).message.contains("TLS"))
        val io = ClientError.fromException(IOException("reset"))
        assertEquals(ClientError.Kind.TRANSPORT, io.kind)
        assertTrue(io.isRetryable)

        val original = ClientError(ClientError.Kind.CONFLICT, code = "REV_CONFLICT", message = "stale")
        assertEquals(original, ClientError.fromException(original))
    }

    @Test
    fun recoverySuggestionsCoverControlAndApprovalCodes() {
        fun suggestion(code: String): String? =
            ClientError(ClientError.Kind.CONFLICT, code = code, message = "m").recoverySuggestion

        assertTrue(suggestion("KEY_REUSED")!!.contains("fresh client task id"))
        assertTrue(suggestion("APPROVAL_STALE")!!.contains("Refresh"))
        assertTrue(suggestion("BOUND_DIGEST_MISMATCH")!!.contains("binding"))
        assertTrue(suggestion("EXPIRED")!!.contains("expired"))
        assertTrue(suggestion("INVALID_TASK_STATE")!!.contains("phase changed"))
        assertTrue(suggestion("CONTROL_IN_PROGRESS")!!.contains("already in flight"))
        assertTrue(suggestion("CONTROL_NOT_RETRYABLE")!!.contains("degraded"))
        assertTrue(suggestion("FORBIDDEN")!!.contains("not authorized"))
        assertTrue(suggestion("COORDINATOR_UNAVAILABLE")!!.contains("coordinator"))
    }
}

class NodeClientApiTests {
    @Test
    fun devRequestsCarryActorHeaderAndNeverCookie() = runBlocking {
        val transport = MockTransport { jsonResponse(identityJson()) }
        val api = devApi(transport)
        api.fetchIdentity()
        val request = transport.last()
        assertEquals("GET", request.method)
        assertEquals("http://127.0.0.1:8081/identity", request.url)
        assertEquals("actor:U7", request.headers["X-Actor"])
        assertNull(request.headers["Cookie"])
        assertNull(request.headers["Idempotency-Key"])
        assertEquals("application/json", request.headers["Accept"])
        assertEquals(NodeClientApi.USER_AGENT, request.headers["User-Agent"])
        assertEquals("no-store", request.headers["Cache-Control"])
    }

    @Test
    fun trustedRequestsCarryCookieHeaderAndNeverActor() = runBlocking {
        val transport = MockTransport { jsonResponse(trustedIdentityJson()) }
        val api = trustedApi(transport, cookie = "oauth2_proxy=abc; oauth2_proxy_csrf=def")
        api.fetchIdentity()
        val request = transport.last()
        assertEquals("oauth2_proxy=abc; oauth2_proxy_csrf=def", request.headers["Cookie"])
        assertNull(request.headers["X-Actor"])
    }

    @Test
    fun taskListQueryParametersAreEncoded() = runBlocking {
        val transport = MockTransport { jsonResponse("""{"items":[],"nextCursor":"","hasMore":false}""") }
        val api = devApi(transport)
        api.fetchTaskList(limit = 20, afterCursor = "7")
        val url = transport.last().url
        assertEquals(
            "http://127.0.0.1:8081/api/v1/tasks?projectId=P9&limit=20&creator=actor%3AU7&afterCursor=7",
            url,
        )

        api.fetchTaskList(projectID = "P 9", creator = "user:other", limit = 100)
        assertTrue(transport.last().url.contains("projectId=P%209"))
        assertTrue(transport.last().url.contains("creator=user%3Aother"))

        val error = assertFailsWith<ClientError> { api.fetchTaskList(limit = 0) }
        assertEquals(ClientError.Kind.INVALID_REQUEST, error.kind)
        assertEquals(2, transport.requests.size)
    }

    @Test
    fun pathsArePercentEncodedAndNodesUseProjectDirectory() = runBlocking {
        val transport = MockTransport { request ->
            when {
                request.url.contains("/nodes") -> jsonResponse("""{"nodes":[{"nodeId":"N3","capabilityRef":"K1","lastSeen":"t","availableActions":[]}]}""")
                request.url.contains("/approvals/") -> jsonResponse(approvalJson(approvalId = "appr-1"))
                else -> jsonResponse(taskDetailJson())
            }
        }
        val api = devApi(transport)
        api.fetchNodes(projectID = "P/9")
        assertEquals("http://127.0.0.1:8081/api/v1/projects/P%2F9/nodes", transport.last().url)
        api.fetchTask("task/1")
        assertEquals("http://127.0.0.1:8081/api/v1/tasks/task%2F1", transport.last().url)
        val approval = api.fetchApproval("appr 1")
        assertEquals("task-1", approval.taskId)
        assertEquals("http://127.0.0.1:8081/api/v1/approvals/appr%201", transport.last().url)
    }

    @Test
    fun createTaskSendsIdempotencyKeyAndSchemaCompatibleGoal() = runBlocking {
        val transport = MockTransport {
            jsonResponse("""{"taskId":"task-9","goalVersion":"1","taskRev":"1","phase":"QUEUED","commandId":"cmd-1"}""")
        }
        val api = devApi(transport)
        val draft = TaskCreateDraft.sample(harness = "codex")
        val prepared = TaskCreatePlanner.prepare(draft)
        val accepted = api.createTask(prepared.request, prepared.idempotencyKey)

        assertEquals("task-9", accepted.taskId)
        val request = transport.last()
        assertEquals("POST", request.method)
        assertEquals("http://127.0.0.1:8081/api/v1/tasks", request.url)
        assertEquals("androidclient-task:${draft.clientTaskId}", request.headers["Idempotency-Key"])
        assertEquals("application/json", request.headers["Content-Type"])
        val body = Json.parseToJsonElement(request.body!!.decodeToString()).jsonObject
        assertEquals("P9", body["projectId"]!!.jsonPrimitive.content)
        assertEquals("N3", body["nodeId"]!!.jsonPrimitive.content)
        assertEquals("codex", body["harness"]!!.jsonPrimitive.content)
        assertEquals("MANAGED_WRITE", body["mode"]!!.jsonPrimitive.content)
        assertEquals("K1", body["capabilityRef"]!!.jsonPrimitive.content)
        assertEquals("timeline-change@1", body["sopRef"]!!.jsonPrimitive.content)
        val goal = body["goal"]!!.jsonObject
        assertEquals("AC01", goal["acceptanceRefs"]!!.jsonArray[0].jsonPrimitive.content)
        val sourceRef = goal["sourceRefs"]!!.jsonArray[0].jsonObject
        assertEquals("user-message:demo:instruction", sourceRef["ref"]!!.jsonPrimitive.content)
        assertFalse(sourceRef.containsKey("locator"))
        assertFalse(goal.containsKey("digest"))
    }

    @Test
    fun createTaskRejectsInvalidRequestsBeforeNetwork() = runBlocking {
        val transport = MockTransport()
        val api = devApi(transport)
        val prepared = TaskCreatePlanner.prepare(TaskCreateDraft.sample(harness = "codex"))
        val badGoal = prepared.request.copy(goal = prepared.request.goal.copy(acceptanceRefs = emptyList()))
        val error = assertFailsWith<ClientError> { api.createTask(badGoal, "key-1") }
        assertEquals(ClientError.Kind.INVALID_REQUEST, error.kind)
        assertTrue(error.message.contains("acceptanceRefs"))
        assertEquals(0, transport.requests.size)
    }

    @Test
    fun decideApprovalSendsSnapshotAndOmitsEmptyReason() = runBlocking {
        val transport = MockTransport {
            jsonResponse("""{"decisionId":"dec-1","taskRev":"6","taskPhase":"CORRECTING","choice":"CORRECT","commandId":"cmd-2"}""")
        }
        val api = devApi(transport)
        val request = ApprovalDecisionRequest(
            choice = "CORRECT",
            expectedTaskRev = "5",
            expectedApprovalRev = "2",
            boundDigest = "sha256:bound-digest",
            reason = null,
        )
        val response = api.decideApproval("appr/1", request, "androidclient-decision:appr-1:CORRECT:2:5")
        assertEquals("dec-1", response.decisionId)
        val sent = transport.last()
        assertEquals("POST", sent.method)
        assertEquals("http://127.0.0.1:8081/api/v1/approvals/appr%2F1/decisions", sent.url)
        assertEquals("androidclient-decision:appr-1:CORRECT:2:5", sent.headers["Idempotency-Key"])
        val body = Json.parseToJsonElement(sent.body!!.decodeToString()).jsonObject
        assertEquals("CORRECT", body["choice"]!!.jsonPrimitive.content)
        assertEquals("5", body["expectedTaskRev"]!!.jsonPrimitive.content)
        assertEquals("2", body["expectedApprovalRev"]!!.jsonPrimitive.content)
        assertEquals("sha256:bound-digest", body["boundDigest"]!!.jsonPrimitive.content)
        assertFalse(body.containsKey("reason"))
    }

    @Test
    fun requestCommandSendsControlPayloadAndValidatesInput() = runBlocking {
        val transport = MockTransport {
            jsonResponse("""{"taskId":"task-1","commandId":"cmd-ctrl-2","kind":"REQUEST_STOP","status":"PENDING","phase":"STOPPING","taskRev":"7"}""")
        }
        val api = devApi(transport)
        val request = TaskCommandRequest(
            expectedTaskRev = "6",
            runId = "run-1",
            epoch = "1",
            kind = "REQUEST_STOP",
            reason = "android client: request stop",
        )
        val response = api.requestCommand("task/1", request, "androidclient-control:task-1:REQUEST_STOP:6:run-1:1")
        assertEquals("cmd-ctrl-2", response.commandId)
        assertEquals("PENDING", response.status)
        val sent = transport.last()
        assertEquals("POST", sent.method)
        assertEquals("http://127.0.0.1:8081/api/v1/tasks/task%2F1/commands", sent.url)
        assertEquals("androidclient-control:task-1:REQUEST_STOP:6:run-1:1", sent.headers["Idempotency-Key"])
        val body = Json.parseToJsonElement(sent.body!!.decodeToString()).jsonObject
        assertEquals("6", body["expectedTaskRev"]!!.jsonPrimitive.content)
        assertEquals("run-1", body["runId"]!!.jsonPrimitive.content)
        assertEquals("1", body["epoch"]!!.jsonPrimitive.content)
        assertEquals("REQUEST_STOP", body["kind"]!!.jsonPrimitive.content)
        assertEquals("android client: request stop", body["reason"]!!.jsonPrimitive.content)

        val before = transport.requests.size
        val badKind = assertFailsWith<ClientError> {
            api.requestCommand("task-1", request.copy(kind = "HOLD_WORKFLOW"), "k1")
        }
        assertEquals(ClientError.Kind.INVALID_REQUEST, badKind.kind)
        assertTrue(badKind.message.contains("REQUEST_STOP"))
        val badRev = assertFailsWith<ClientError> { api.requestCommand("task-1", request.copy(expectedTaskRev = "abc"), "k2") }
        assertTrue(badRev.message.contains("expectedTaskRev"))
        val badEpoch = assertFailsWith<ClientError> { api.requestCommand("task-1", request.copy(epoch = "-1"), "k3") }
        assertTrue(badEpoch.message.contains("epoch"))
        val emptyReason = assertFailsWith<ClientError> { api.requestCommand("task-1", request.copy(reason = "  "), "k4") }
        assertTrue(emptyReason.message.contains("reason"))
        assertEquals(before, transport.requests.size)
    }

    @Test
    fun mapsServerErrorsIntoClientErrors() = runBlocking {
        var response: HttpResponse = errorResponse(409, "KEY_REUSED", "idempotency key reused with different payload")
        val transport = MockTransport { response }
        val api = devApi(transport)
        val prepared = TaskCreatePlanner.prepare(TaskCreateDraft.sample(harness = "codex"))
        val reused = assertFailsWith<ClientError> { api.createTask(prepared.request, prepared.idempotencyKey) }
        assertEquals(ClientError.Kind.CONFLICT, reused.kind)
        assertEquals("KEY_REUSED", reused.code)
        assertEquals(409, reused.status)
        assertTrue(reused.recoverySuggestion!!.contains("client task id"))

        response = htmlResponse()
        val htmlError = assertFailsWith<ClientError> { api.fetchTask("task-1") }
        assertEquals(ClientError.Kind.INVALID_RESPONSE, htmlError.kind)

        response = jsonResponse("not-json")
        val malformed = assertFailsWith<ClientError> { api.fetchTask("task-1") }
        assertEquals(ClientError.Kind.INVALID_RESPONSE, malformed.kind)
        assertTrue(malformed.message.contains("unexpected response"))

        response = HttpResponse(302, mapOf("location" to "/oauth2/sign_in"), ByteArray(0))
        val redirect = assertFailsWith<ClientError> { api.fetchTask("task-1") }
        assertEquals(ClientError.Kind.UNEXPECTED_REDIRECT, redirect.kind)
    }

    @Test
    fun trustedModeMapsRedirectAndHtmlSignInPageToUnauthenticated() = runBlocking {
        var response = HttpResponse(302, mapOf("location" to "/oauth2/sign_in"), ByteArray(0))
        val transport = MockTransport { response }
        val api = trustedApi(transport)
        val redirect = assertFailsWith<ClientError> { api.fetchTaskList() }
        assertEquals(ClientError.Kind.UNAUTHENTICATED, redirect.kind)
        assertTrue(redirect.isUnauthenticated)

        response = htmlResponse()
        val html = assertFailsWith<ClientError> { api.fetchTask("task-1") }
        assertEquals(ClientError.Kind.UNAUTHENTICATED, html.kind)
        assertTrue(html.message.contains("sign-in page"))

        response = HttpResponse(401, mapOf("content-type" to "application/json"), """{"code":"UNAUTHENTICATED","message":"missing identity header"}""".toByteArray())
        val unauth = assertFailsWith<ClientError> { api.fetchTask("task-1") }
        assertEquals(ClientError.Kind.UNAUTHENTICATED, unauth.kind)
        assertEquals("UNAUTHENTICATED", unauth.code)
    }

    @Test
    fun identityValidationFailsBeforeNetwork() = runBlocking {
        val transport = MockTransport()
        val devConfig = resolvedDevConfig()
        val mismatched = NodeClientApi(
            configuration = devConfig,
            identity = ClientIdentity.Trusted(
                TrustedWebSession("oauth2_proxy=x", IdentityInfo(mode = "trusted-header", authenticated = true, actor = "u")),
            ),
            transport = transport,
        )
        val mismatch = assertFailsWith<ClientError> { mismatched.fetchTaskList() }
        assertEquals(ClientError.Kind.CONFIGURATION, mismatch.kind)
        assertTrue(mismatch.message.contains("Identity mode does not match"))

        val trustedConfig = resolvedTrustedConfig()
        val noCookie = NodeClientApi(
            configuration = trustedConfig,
            identity = ClientIdentity.Trusted(TrustedWebSession("   ", IdentityInfo(mode = "trusted-header", authenticated = true, actor = "u"))),
            transport = transport,
        )
        val unauth = assertFailsWith<ClientError> { noCookie.fetchTaskList() }
        assertEquals(ClientError.Kind.UNAUTHENTICATED, unauth.kind)

        val blankActor = NodeClientApi(
            configuration = devConfig,
            identity = ClientIdentity.Dev("  "),
            transport = transport,
        )
        val configError = assertFailsWith<ClientError> { blankActor.fetchTask("task-1") }
        assertEquals(ClientError.Kind.CONFIGURATION, configError.kind)
        assertEquals(0, transport.requests.size)
    }

    @Test
    fun transportExceptionsBecomeClientErrors() = runBlocking {
        val timeoutTransport = MockTransport { throw SocketTimeoutException("slow") }
        val timeout = assertFailsWith<ClientError> { devApi(timeoutTransport).fetchTaskList() }
        assertEquals(ClientError.Kind.TIMEOUT, timeout.kind)

        val connectTransport = MockTransport { throw ConnectException("refused") }
        val connect = assertFailsWith<ClientError> { devApi(connectTransport).fetchTaskList() }
        assertEquals(ClientError.Kind.TRANSPORT, connect.kind)
    }
}

class LiveHttpTransportTests {
    @Test
    fun liveTransportRoundTripsHeadersBodiesAndDoesNotFollowRedirects() = runBlocking {
        data class Captured(
            var method: String = "",
            var path: String = "",
            var headers: Map<String, String> = emptyMap(),
            var body: String = "",
        )
        val captured = Captured()
        val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        server.createContext("/") { exchange ->
            captured.method = exchange.requestMethod
            captured.path = exchange.requestURI.path
            captured.headers = exchange.requestHeaders.entries.associate { (k, v) -> k.lowercase() to v.joinToString(",") }
            captured.body = exchange.requestBody.readBytes().decodeToString()
            val (status, body, contentType) = when (exchange.requestURI.path) {
                "/api/v1/health" -> Triple(200, """{"status":"ok"}""", "application/json")
                "/api/v1/tasks" -> Triple(201, """{"taskId":"task-42","goalVersion":"1","taskRev":"1","phase":"QUEUED","commandId":"cmd-42"}""", "application/json")
                "/identity" -> Triple(302, "", "text/plain")
                "/conflict" -> Triple(409, """{"code":"REV_CONFLICT","message":"stale rev"}""", "application/json")
                else -> Triple(404, """{"code":"NOT_FOUND","message":"nope"}""", "application/json")
            }
            if (exchange.requestURI.path == "/identity") {
                exchange.responseHeaders.add("Location", "/oauth2/sign_in")
            }
            val bytes = body.toByteArray()
            exchange.responseHeaders.add("Content-Type", contentType)
            exchange.sendResponseHeaders(status, if (bytes.isEmpty()) -1 else bytes.size.toLong())
            exchange.responseBody.use { if (bytes.isNotEmpty()) it.write(bytes) }
        }
        server.start()
        val port = server.address.port
        val baseUrl = "http://127.0.0.1:$port"
        try {
            val transport = LiveHttpTransport(connectTimeoutMs = 3_000, readTimeoutMs = 5_000)
            val dev = devApi(transport, resolvedDevConfig(baseUrl = baseUrl))
            val health = dev.fetchHealth()
            assertTrue(health.isHealthy)
            assertEquals("GET", captured.method)
            assertEquals("/api/v1/health", captured.path)
            assertEquals("actor:U7", captured.headers["x-actor"])
            assertEquals("application/json", captured.headers["accept"])
            assertEquals(NodeClientApi.USER_AGENT, captured.headers["user-agent"])

            val accepted = dev.createTask(
                TaskCreatePlanner.prepare(TaskCreateDraft.sample(harness = "codex")).request,
                "androidclient-task:live",
            )
            assertEquals("task-42", accepted.taskId)
            assertEquals("POST", captured.method)
            assertEquals("/api/v1/tasks", captured.path)
            assertEquals("androidclient-task:live", captured.headers["idempotency-key"])
            assertEquals("application/json", captured.headers["content-type"])
            assertTrue(captured.body.contains("\"instructionRef\""))

            // Trusted-mode cookie travels on the wire and an edge 302 redirect is
            // surfaced as "sign in required" instead of being followed.
            val trusted = trustedApi(transport, cookie = "oauth2_proxy=live-session", config = resolvedTrustedConfig(baseUrl = baseUrl))
            val redirectError = assertFailsWith<ClientError> { trusted.fetchIdentity() }
            assertEquals(ClientError.Kind.UNAUTHENTICATED, redirectError.kind)
            assertEquals("GET", captured.method)
            assertEquals("/identity", captured.path)
            assertEquals("oauth2_proxy=live-session", captured.headers["cookie"])
            assertNull(captured.headers["x-actor"])

            // Error-stream bodies on non-2xx are read and mapped.
            val raw = transport.send(
                HttpRequest(
                    method = "GET",
                    url = "$baseUrl/conflict",
                    headers = mapOf("Cookie" to "oauth2_proxy=live-session"),
                ),
            )
            assertEquals(409, raw.statusCode)
            val conflict = ClientError.mapHttp(raw.statusCode, raw.data, raw.contentType, IdentityMode.TRUSTED)
            assertEquals(ClientError.Kind.CONFLICT, conflict.kind)
            assertEquals("REV_CONFLICT", conflict.code)
            assertEquals("stale rev", conflict.message)
            assertEquals("oauth2_proxy=live-session", captured.headers["cookie"])
            assertNull(captured.headers["x-actor"])
        } finally {
            server.stop(0)
        }
    }
}
