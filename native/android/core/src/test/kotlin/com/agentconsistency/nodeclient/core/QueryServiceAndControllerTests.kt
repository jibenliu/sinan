package com.agentconsistency.nodeclient.core

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.api.HttpRequest
import com.agentconsistency.nodeclient.core.api.HttpResponse
import com.agentconsistency.nodeclient.core.api.HttpTransport
import com.agentconsistency.nodeclient.core.api.JsonSupport
import com.agentconsistency.nodeclient.core.config.ClientConfiguration
import com.agentconsistency.nodeclient.core.config.ClientConfigurationCodec
import com.agentconsistency.nodeclient.core.config.IdentityMode
import com.agentconsistency.nodeclient.core.logic.ApprovalPlanner
import com.agentconsistency.nodeclient.core.logic.ControlKind
import com.agentconsistency.nodeclient.core.logic.ControlPlanner
import com.agentconsistency.nodeclient.core.logic.ContextAudit
import com.agentconsistency.nodeclient.core.logic.CreateResult
import com.agentconsistency.nodeclient.core.logic.GoalRevisionDraft
import com.agentconsistency.nodeclient.core.logic.GoalRevisionPlanner
import com.agentconsistency.nodeclient.core.logic.GoalRevisionResult
import com.agentconsistency.nodeclient.core.logic.PresentationTone
import com.agentconsistency.nodeclient.core.logic.SteerPlanner
import com.agentconsistency.nodeclient.core.logic.SteerResult
import com.agentconsistency.nodeclient.core.logic.TakeoverPlanner
import com.agentconsistency.nodeclient.core.logic.TakeoverRecordParser
import com.agentconsistency.nodeclient.core.logic.TakeoverTargetPicker
import com.agentconsistency.nodeclient.core.logic.TaskCreateDraft
import com.agentconsistency.nodeclient.core.logic.TaskPresentation
import com.agentconsistency.nodeclient.core.logic.WorkspacePreviewParser
import com.agentconsistency.nodeclient.core.logic.HandoffParser
import com.agentconsistency.nodeclient.core.logic.TaskQueryService
import com.agentconsistency.nodeclient.core.models.ApprovalPreview
import com.agentconsistency.nodeclient.core.models.Goal
import com.agentconsistency.nodeclient.core.models.HandoffState
import com.agentconsistency.nodeclient.core.models.GoalParseException
import com.agentconsistency.nodeclient.core.models.TakeoverRecordState
import com.agentconsistency.nodeclient.core.models.TakeoverResult
import com.agentconsistency.nodeclient.core.models.GoalText
import com.agentconsistency.nodeclient.core.models.TaskDetail
import com.agentconsistency.nodeclient.core.state.ClientController
import com.agentconsistency.nodeclient.core.state.InMemoryClientSettingsStore
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import java.net.URI
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

private class Routes {
    var identity: (HttpRequest) -> HttpResponse = { jsonResponse(identityJson()) }
    var taskList: (HttpRequest) -> HttpResponse = { jsonResponse("""{"items":[],"nextCursor":"","hasMore":false}""") }
    var taskDetail: (String) -> HttpResponse = { id -> jsonResponse(taskDetailJson(taskId = id)) }
    var createTask: (HttpRequest) -> HttpResponse = {
        jsonResponse("""{"taskId":"task-9","goalVersion":"1","taskRev":"1","phase":"QUEUED","commandId":"cmd-1"}""")
    }
    var decision: (HttpRequest) -> HttpResponse = { errorResponse(500, "UNEXPECTED", "decision not scripted") }
    var command: (HttpRequest) -> HttpResponse = { errorResponse(500, "UNEXPECTED", "command not scripted") }
    var takeover: (HttpRequest) -> HttpResponse = { errorResponse(500, "UNEXPECTED", "takeover not scripted") }
    var goals: (HttpRequest) -> HttpResponse = { errorResponse(500, "UNEXPECTED", "goal revision not scripted") }
    var contextManifests: (HttpRequest) -> HttpResponse = {
        jsonResponse("""{"items":[],"nextCursor":"0","hasMore":false}""")
    }
    var nodes: (HttpRequest) -> HttpResponse = { jsonResponse("""{"nodes":[]}""") }

    val transport = MockTransport { request ->
        val path = URI(request.url).path
        when {
            path == "/identity" -> identity(request)
            path == "/api/v1/tasks" && request.method == "GET" -> taskList(request)
            path == "/api/v1/tasks" && request.method == "POST" -> createTask(request)
            path.startsWith("/api/v1/tasks/") && path.endsWith("/commands") -> command(request)
            path.startsWith("/api/v1/tasks/") && path.endsWith("/takeover") -> takeover(request)
            path.startsWith("/api/v1/tasks/") && path.endsWith("/goals") -> goals(request)
            path.startsWith("/api/v1/tasks/") && path.endsWith("/context-manifests") -> contextManifests(request)
            path.startsWith("/api/v1/tasks/") && request.method == "GET" ->
                taskDetail(path.removePrefix("/api/v1/tasks/"))
            path.startsWith("/api/v1/approvals/") && path.endsWith("/decisions") -> decision(request)
            path.startsWith("/api/v1/projects/") && path.endsWith("/nodes") -> nodes(request)
            else -> errorResponse(404, "NOT_FOUND", "unscripted $path")
        }
    }

    fun requestsTo(path: String): List<HttpRequest> = transport.requests.filter { URI(it.url).path == path }
}

private fun devConfiguration(actor: String = "actor:U7", refreshSeconds: Int = 3) = ClientConfiguration(
    baseUrl = "http://127.0.0.1:8081",
    identityMode = IdentityMode.DEV,
    devActor = actor,
    projectId = "P9",
    refreshSeconds = refreshSeconds,
)

private fun trustedConfiguration(refreshSeconds: Int = 3) = ClientConfiguration(
    baseUrl = "https://sinan.example.com",
    identityMode = IdentityMode.TRUSTED,
    projectId = "P9",
    refreshSeconds = refreshSeconds,
)

private fun controllerFor(
    routes: Routes,
    configuration: ClientConfiguration? = null,
): Pair<ClientController, InMemoryClientSettingsStore> {
    val store = InMemoryClientSettingsStore(configuration)
    val controller = ClientController(
        settingsStore = store,
        transportFactory = { routes.transport },
        clock = { 1_700_000_000_000L },
    )
    return controller to store
}

class TaskQueryServiceTests {
    @Test
    fun loadTaskListEnrichesOnlyApprovalPhaseRows() = runBlocking {
        val routes = Routes()
        routes.taskList = {
            jsonResponse(
                """{"items":[
                    ${taskSummaryJson(taskId = "task-1", phase = "RUNNING")},
                    ${taskSummaryJson(taskId = "task-2", phase = "WAITING_DECISION", rev = "5")},
                    ${taskSummaryJson(taskId = "task-3", phase = "AWAITING_ACCEPTANCE", rev = "6")}
                ],"nextCursor":"","hasMore":false}""",
            )
        }
        routes.taskDetail = { id ->
            when (id) {
                "task-2" -> jsonResponse(
                    taskDetailJson(
                        taskId = id,
                        phase = "WAITING_DECISION",
                        rev = "5",
                        approvals = listOf(approvalJson(approvalId = "appr-c", kind = "CORRECTION", taskRev = "5")),
                    ),
                )

                "task-3" -> jsonResponse(
                    taskDetailJson(
                        taskId = id,
                        phase = "AWAITING_ACCEPTANCE",
                        rev = "6",
                        approvals = listOf(approvalJson(approvalId = "appr-f", kind = "FINAL", taskRev = "6", executable = false)),
                    ),
                )

                else -> errorResponse(404, "NOT_FOUND", "unexpected detail fetch for $id")
            }
        }
        val service = TaskQueryService(devApi(routes.transport))
        val items = service.loadTaskList()

        assertEquals(3, items.size)
        assertEquals(listOf("task-1", "task-2", "task-3"), items.map { it.taskId })
        assertEquals(emptyList(), items[0].pendingApprovals)
        assertEquals(1, items[1].pendingApprovalCount)
        assertTrue(items[1].hasActionableApproval)
        assertEquals("Action needed: 1 pending CORRECTION", TaskPresentation.taskListPendingText(items[1]))
        assertEquals(1, items[2].pendingApprovalCount)
        assertFalse(items[2].hasActionableApproval)
        assertEquals(listOf("task-2", "task-3"), routes.transport.requests.filter { URI(it.url).path.startsWith("/api/v1/tasks/") }.map { it.url.substringAfterLast("/") })
        assertEquals("actor:U7", routes.transport.last().headers["X-Actor"])
    }

    @Test
    fun loadTaskListMarksDetailFailureUnavailableButRaisesAuthErrors() = runBlocking {
        val routes = Routes()
        routes.taskList = {
            jsonResponse("""{"items":[${taskSummaryJson(taskId = "task-1", phase = "WAITING_DECISION")}],"nextCursor":"","hasMore":false}""")
        }
        routes.taskDetail = { errorResponse(500, "INTERNAL", "boom") }
        val service = TaskQueryService(devApi(routes.transport))
        val items = service.loadTaskList()
        assertEquals(1, items.size)
        assertNull(items[0].pendingApprovals)
        assertTrue(items[0].approvalsUnavailableReason!!.contains("HTTP 500"))
        assertEquals("Approvals unavailable", TaskPresentation.taskListPendingText(items[0]))

        routes.taskDetail = { errorResponse(401, "UNAUTHENTICATED", "sign in again") }
        val error = assertFailsWith<ClientError> { service.loadTaskList() }
        assertTrue(error.isUnauthenticated)
    }

    @Test
    fun createTaskUsesPlannerAndSendsIdempotencyKey() = runBlocking {
        val routes = Routes()
        val service = TaskQueryService(devApi(routes.transport))
        val draft = TaskCreateDraft.sample(harness = "codex")
        val created = service.createTask(draft)
        assertEquals("task-9", created.accepted.taskId)
        assertEquals(draft.clientTaskId, created.clientTaskId)
        assertEquals("androidclient-task:${draft.clientTaskId}", created.idempotencyKey)
        val request = routes.transport.last()
        assertEquals("androidclient-task:${draft.clientTaskId}", request.headers["Idempotency-Key"])
        assertTrue(request.body!!.decodeToString().contains("\"clientTaskId\":\"${draft.clientTaskId}\""))

        val invalid = draft.copy(goalText = "{broken")
        val error = assertFailsWith<GoalParseException> { service.createTask(invalid) }
        assertTrue(error is GoalParseException.InvalidJson)
        assertEquals(1, routes.transport.requests.size)
    }

    @Test
    fun decideAndControlUseSnapshotPreconditionsAndKeys() = runBlocking {
        val routes = Routes()
        routes.decision = {
            jsonResponse("""{"decisionId":"dec-1","taskRev":"6","taskPhase":"CORRECTING","choice":"CORRECT","commandId":"cmd-2"}""")
        }
        routes.command = {
            jsonResponse("""{"taskId":"task-1","commandId":"cmd-ctrl-1","kind":"REQUEST_STOP","status":"PENDING","phase":"STOPPING","taskRev":"7"}""")
        }
        val service = TaskQueryService(devApi(routes.transport))

        val outcome = service.decide(approval(), "CORRECT", "ok")
        assertEquals("Correction approved", outcome.title)
        assertEquals("androidclient-decision:appr-1:CORRECT:2:5", routes.transport.last().headers["Idempotency-Key"])
        val decisionBody = Json.parseToJsonElement(routes.transport.last().body!!.decodeToString()).jsonObject
        assertEquals("5", decisionBody["expectedTaskRev"]!!.jsonPrimitive.content)
        assertEquals("ok", decisionBody["reason"]!!.jsonPrimitive.content)

        val task = taskDetail(phase = "RUNNING", rev = "6")
        val control = service.requestControl(task, ControlKind.REQUEST_STOP)
        assertEquals("Stop requested", control.title)
        assertEquals("androidclient-control:task-1:REQUEST_STOP:6:run-1:1", routes.transport.last().headers["Idempotency-Key"])
        val commandBody = Json.parseToJsonElement(routes.transport.last().body!!.decodeToString()).jsonObject
        assertEquals("REQUEST_STOP", commandBody["kind"]!!.jsonPrimitive.content)
        assertEquals("1", commandBody["epoch"]!!.jsonPrimitive.content)

        val retryTask = taskDetail(
            phase = "STOPPING",
            rev = "7",
            latest = controlCommand(commandId = "cmd-ctrl-x", status = "UNSUPPORTED"),
        )
        service.requestControl(retryTask, ControlKind.CANCEL_RUN, retry = true)
        assertEquals(
            "androidclient-control-retry:task-1:CANCEL_RUN:7:run-1:1:cmd-ctrl-x",
            routes.transport.last().headers["Idempotency-Key"],
        )
    }

    @Test
    fun requestControlRejectsLocallyBeforeNetwork() = runBlocking {
        val routes = Routes()
        val service = TaskQueryService(devApi(routes.transport))
        val pending = taskDetail(
            phase = "STOPPING",
            rev = "7",
            latest = controlCommand(status = "PENDING"),
        )
        val error = assertFailsWith<ClientError> { service.requestControl(pending, ControlKind.REQUEST_STOP, retry = true) }
        assertEquals("CONTROL_IN_PROGRESS", error.code)
        assertEquals(0, routes.transport.requests.size)
    }
}

class ClientControllerTests {
    @Test
    fun initialisesFromDefaultsOrStoredConfiguration() {
        val (defaultController, _) = controllerFor(Routes(), configuration = null)
        val initial = defaultController.state.value
        assertEquals(ClientConfiguration.default, initial.configuration)
        assertEquals("http://127.0.0.1:8081", initial.activeConfiguration?.baseUrl?.origin)
        assertEquals(IdentityMode.DEV, initial.identityMode)
        assertFalse(initial.needsSignIn)
        assertTrue(initial.canUseApi)
        assertEquals("Dev actor: actor:U7", initial.identitySummary)

        val (trustedController, _) = controllerFor(Routes(), configuration = trustedConfiguration())
        val trusted = trustedController.state.value
        assertEquals(IdentityMode.TRUSTED, trusted.identityMode)
        assertNull(trusted.activeConfiguration?.devActor)
        assertTrue(trusted.canSignIn)
        assertFalse(trusted.canUseApi)
        assertEquals("https://sinan.example.com/identity", trusted.loginUrl)
        assertEquals("Not signed in — use Sign in", trusted.identitySummary)
        assertTrue(trusted.signInPrompt != null)

        val (brokenController, _) = controllerFor(
            Routes(),
            configuration = ClientConfiguration(baseUrl = "http://sinan.example.com", identityMode = IdentityMode.TRUSTED),
        )
        assertEquals(null, brokenController.state.value.activeConfiguration)
        assertTrue(brokenController.state.value.configurationIssues.isNotEmpty())
    }

    @Test
    fun applyConfigurationRejectsInvalidDraftWithoutChangingActiveConfig() = runBlocking {
        val routes = Routes()
        val (controller, store) = controllerFor(routes, devConfiguration())
        controller.start()
        val before = controller.state.value.activeConfiguration

        val issues = controller.applyConfiguration(ClientConfiguration(baseUrl = "ftp://bad", projectId = "", refreshSeconds = 99))
        assertTrue(issues.isNotEmpty())
        assertEquals(issues, controller.state.value.configurationIssues)
        assertEquals(before, controller.state.value.activeConfiguration)
        assertFalse(store.stored!!.baseUrl.startsWith("ftp"))
    }

    @Test
    fun devModeLoadsIdentityTasksAndApprovalEnrichment() = runBlocking {
        val routes = Routes()
        routes.taskList = {
            jsonResponse(
                """{"items":[
                    ${taskSummaryJson(taskId = "task-1", phase = "RUNNING")},
                    ${taskSummaryJson(taskId = "task-2", phase = "WAITING_DECISION", rev = "5")}
                ],"nextCursor":"","hasMore":false}""",
            )
        }
        routes.taskDetail = { id ->
            jsonResponse(
                taskDetailJson(
                    taskId = id,
                    phase = "WAITING_DECISION",
                    rev = "5",
                    approvals = listOf(approvalJson(approvalId = "appr-1", taskRev = "5")),
                ),
            )
        }
        val (controller, _) = controllerFor(routes, devConfiguration())
        controller.start()

        val state = controller.state.value
        assertEquals("actor:U7", state.identityInfo?.trimmedActor)
        assertEquals(2, state.tasks.size)
        assertEquals(1, state.tasks[1].pendingApprovalCount)
        assertTrue(state.tasks[1].hasActionableApproval)
        assertTrue(state.tasksError == null)
        assertEquals(1_700_000_000_000L, state.tasksUpdatedAt)
        val listRequest = routes.requestsTo("/api/v1/tasks").first()
        assertEquals("actor:U7", listRequest.headers["X-Actor"])
        assertEquals("projectId=P9&limit=50&creator=actor%3AU7", URI(listRequest.url).rawQuery)
    }

    @Test
    fun devModeRejectsTrustedHeaderIdentityResponse() = runBlocking {
        val routes = Routes()
        routes.identity = { jsonResponse(trustedIdentityJson()) }
        val (controller, _) = controllerFor(routes, devConfiguration())
        controller.start()
        val state = controller.state.value
        assertTrue(state.identityError!!.contains("configured for dev mode"))
        assertEquals(state.identityError, state.tasksError)
        assertTrue(state.tasks.isEmpty())
        assertEquals(1, routes.transport.requests.size)
    }

    @Test
    fun trustedModeWithoutSessionPromptsSignInWithoutNetwork() = runBlocking {
        val routes = Routes()
        val (controller, _) = controllerFor(routes, trustedConfiguration())
        controller.start()
        assertTrue(controller.state.value.needsSignIn)
        assertTrue(controller.state.value.tasks.isEmpty())
        assertEquals(0, routes.transport.requests.size)
        assertFalse(controller.autoRefreshTick())
    }

    @Test
    fun trustedCompleteLoginVerifiesCookieAndNeverPersistsIt() = runBlocking {
        val routes = Routes()
        routes.identity = { request ->
            if (request.headers["Cookie"] == "oauth2_proxy=secret-cookie-value") {
                jsonResponse(trustedIdentityJson(actor = "user:u1", projects = listOf("P9")))
            } else {
                errorResponse(401, "UNAUTHENTICATED", "missing edge session")
            }
        }
        routes.taskList = {
            jsonResponse("""{"items":[${taskSummaryJson(creator = "user:u1")}],"nextCursor":"","hasMore":false}""")
        }
        val (controller, store) = controllerFor(routes, trustedConfiguration())

        controller.start()
        assertTrue(controller.state.value.needsSignIn)

        controller.completeLogin("oauth2_proxy=secret-cookie-value")
        val state = controller.state.value
        assertFalse(state.needsSignIn)
        assertNull(state.identityError)
        assertEquals("user:u1", state.trustedSession?.actor)
        assertEquals(listOf("P9"), state.trustedSession?.projects)
        assertEquals("Signed in as user:u1 · projects: P9", state.identitySummary)
        assertTrue(state.canUseApi)
        assertEquals(1, state.tasks.size)

        // The cookie travels only as the Cookie header; X-Actor is never sent
        // in trusted mode, and nothing secret is persisted in settings.
        assertTrue(routes.transport.requests.isNotEmpty())
        assertTrue(routes.transport.requests.all { it.headers["Cookie"] == "oauth2_proxy=secret-cookie-value" })
        assertTrue(routes.transport.requests.all { it.headers["X-Actor"] == null })
        val persisted = ClientConfigurationCodec.encode(store.stored!!)
        assertFalse(persisted.contains("secret-cookie-value"))
        assertFalse(persisted.contains("oauth2_proxy"))
    }

    @Test
    fun trustedCompleteLoginRejectsEmptyCookieAndNonAuthenticatedIdentity() = runBlocking {
        val routes = Routes()
        val (controller, _) = controllerFor(routes, trustedConfiguration())
        controller.start()

        controller.completeLogin("   ")
        assertTrue(controller.state.value.loginVerificationError!!.contains("No usable edge session cookie"))
        assertFalse(controller.state.value.isCompletingLogin)
        assertEquals(0, routes.transport.requests.size)

        routes.identity = { jsonResponse(identityJson(mode = "dev", actor = "actor:U7")) }
        controller.completeLogin("oauth2_proxy=some-cookie")
        assertTrue(controller.state.value.loginVerificationError!!.contains("did not produce an authenticated trusted subject"))
        assertNull(controller.state.value.trustedSession)

        routes.identity = { errorResponse(401, "UNAUTHENTICATED", "edge rejected session") }
        controller.completeLogin("oauth2_proxy=some-cookie")
        assertTrue(controller.state.value.loginVerificationError!!.contains("UNAUTHENTICATED"))
        assertNull(controller.state.value.trustedSession)
        assertFalse(controller.state.value.isCompletingLogin)
        assertTrue(controller.state.value.needsSignIn)
    }

    @Test
    fun trustedSessionExpiryClearsSessionAndTasks() = runBlocking {
        val routes = Routes()
        routes.identity = { jsonResponse(trustedIdentityJson()) }
        routes.taskList = {
            jsonResponse("""{"items":[${taskSummaryJson(creator = "user:u1")}],"nextCursor":"","hasMore":false}""")
        }
        val (controller, _) = controllerFor(routes, trustedConfiguration())
        controller.start()
        controller.completeLogin("oauth2_proxy=session")
        assertTrue(controller.state.value.isSignedIn)

        routes.taskList = { HttpResponse(302, mapOf("location" to "/oauth2/sign_in"), ByteArray(0)) }
        controller.refreshTasks()
        val state = controller.state.value
        assertFalse(state.isSignedIn)
        assertTrue(state.needsSignIn)
        assertTrue(state.tasks.isEmpty())
        assertTrue(state.identityError!!.contains("redirected the request to sign in"))
    }

    @Test
    fun createTaskSelectsNewTaskAndRefreshesBothScreens() = runBlocking {
        val routes = Routes()
        routes.createTask = {
            jsonResponse("""{"taskId":"task-9","goalVersion":"1","taskRev":"1","phase":"QUEUED","commandId":"cmd-1"}""")
        }
        routes.taskList = {
            jsonResponse("""{"items":[${taskSummaryJson(taskId = "task-9", phase = "QUEUED", rev = "1", currentRunId = null)}],"nextCursor":"","hasMore":false}""")
        }
        routes.taskDetail = { id -> jsonResponse(taskDetailJson(taskId = id, phase = "QUEUED", rev = "1", currentRunId = null, currentRunEpoch = null)) }
        val (controller, _) = controllerFor(routes, devConfiguration())
        controller.start()

        val draft = TaskCreateDraft.sample(harness = "codex")
        val result = controller.createTask(draft)
        assertTrue(result is CreateResult.Success)
        assertEquals("task-9", (result as CreateResult.Success).created.accepted.taskId)
        val state = controller.state.value
        assertEquals("task-9", state.selectedTaskId)
        assertEquals("QUEUED", state.taskDetail?.phase)
        assertEquals(1, state.tasks.size)
        assertEquals("Task created", state.notice?.title)
        assertFalse(state.isCreating)
        assertTrue(routes.requestsTo("/api/v1/tasks").any { it.method == "POST" })
    }

    @Test
    fun createTaskFailuresDoNotFlipState() = runBlocking {
        val routes = Routes()
        val (controller, _) = controllerFor(routes, devConfiguration())
        controller.start()

        val before = routes.transport.requests.size
        val invalidGoal = controller.createTask(TaskCreateDraft.sample(harness = "codex").copy(goalText = "{}"))
        assertTrue(invalidGoal is CreateResult.Failure)
        assertTrue((invalidGoal as CreateResult.Failure).goalIssues.isNotEmpty())
        assertEquals(before, routes.transport.requests.size)
        assertFalse(controller.state.value.isCreating)

        routes.createTask = { errorResponse(409, "KEY_REUSED", "idempotency key reused with different payload") }
        val reused = controller.createTask(TaskCreateDraft.sample(harness = "codex"))
        assertTrue(reused is CreateResult.Failure)
        assertEquals("KEY_REUSED", (reused as CreateResult.Failure).code)
        assertTrue(reused.message.contains("fresh client task id"))
        assertNull(controller.state.value.selectedTaskId)
        assertTrue(controller.state.value.tasks.isEmpty())
    }

    @Test
    fun decideRefreshesAuthoritativeStateAndNeverOptimisticallyCancels() = runBlocking {
        val routes = Routes()
        val pendingCancel = approval(approvalId = "appr-c", kind = "CORRECTION", taskRev = "5", choices = listOf("CORRECT", "CANCEL"))
        routes.taskDetail = { id ->
            jsonResponse(
                taskDetailJson(
                    taskId = id,
                    phase = "WAITING_DECISION",
                    rev = "5",
                    approvals = listOf(approvalJson(approvalId = "appr-c", kind = "CORRECTION", taskRev = "5", choices = listOf("CORRECT", "CANCEL"))),
                ),
            )
        }
        routes.decision = {
            jsonResponse("""{"decisionId":"dec-1","taskRev":"6","taskPhase":"STOPPING","choice":"CANCEL","commandId":"cmd-ctrl-1"}""")
        }
        val (controller, _) = controllerFor(routes, devConfiguration())
        controller.start()
        controller.selectTask("task-1")
        assertEquals("WAITING_DECISION", controller.state.value.taskDetail?.phase)

        // Server-side state after the decision: STOPPING with a pending control, not CANCELLED.
        routes.taskDetail = { id ->
            jsonResponse(
                taskDetailJson(
                    taskId = id,
                    phase = "STOPPING",
                    rev = "6",
                    latestControlCommand = controlCommandJson(
                        commandId = "cmd-ctrl-1",
                        kind = "CANCEL_RUN",
                        status = "PENDING",
                        expectedPhase = "STOPPING",
                    ),
                    approvals = listOf(approvalJson(approvalId = "appr-c", kind = "CORRECTION", state = "DECIDED", executable = false, taskRev = "6")),
                ),
            )
        }
        controller.decide(pendingCancel, "CANCEL", "operator cancelled")

        val state = controller.state.value
        assertEquals("STOPPING", state.taskDetail?.phase)
        assertEquals("PENDING", state.taskDetail?.latestControlCommand?.status)
        assertEquals("Cancel requested", state.decisionBanner?.title)
        assertFalse(state.decisionBanner!!.title.contains("cancelled"))
        assertNull(state.decisionInFlight)
        assertEquals("androidclient-decision:appr-c:CANCEL:2:5", routes.requestsTo("/api/v1/approvals/appr-c/decisions").single().headers["Idempotency-Key"])
    }

    @Test
    fun staleDecisionShowsErrorAndRefreshesWithoutBanner() = runBlocking {
        val routes = Routes()
        routes.taskDetail = { id ->
            jsonResponse(
                taskDetailJson(
                    taskId = id,
                    phase = "WAITING_DECISION",
                    rev = "5",
                    approvals = listOf(approvalJson(approvalId = "appr-c", taskRev = "5")),
                ),
            )
        }
        routes.decision = { errorResponse(409, "REV_CONFLICT", "task revision changed") }
        val (controller, _) = controllerFor(routes, devConfiguration())
        controller.start()
        controller.selectTask("task-1")
        val detailFetchesBefore = routes.requestsTo("/api/v1/tasks/task-1").size

        controller.decide(approval(approvalId = "appr-c", taskRev = "5"), "CORRECT", null)
        val state = controller.state.value
        assertNull(state.decisionBanner)
        assertEquals("Decision not recorded", state.actionError?.title)
        assertTrue(state.actionError!!.message.contains("REV_CONFLICT"))
        assertTrue(state.actionError!!.hint!!.contains("Refresh"))
        assertTrue(routes.requestsTo("/api/v1/tasks/task-1").size > detailFetchesBefore)
        assertNull(state.decisionInFlight)
    }

    @Test
    fun requestControlQueuesRefreshesAndRetryUsesFreshKey() = runBlocking {
        val routes = Routes()
        var currentDetail: TaskDetail = taskDetail(phase = "RUNNING", rev = "6")
        routes.taskDetail = { id ->
            val control = currentDetail.latestControlCommand
            jsonResponse(
                taskDetailJson(
                    taskId = id,
                    phase = currentDetail.phase,
                    rev = currentDetail.rev,
                    latestControlCommand = control?.let {
                        controlCommandJson(
                            commandId = it.commandId,
                            kind = it.kind,
                            status = it.status,
                            expectedPhase = it.expectedPhase ?: "STOPPING",
                        )
                    },
                ),
            )
        }
        routes.command = { request ->
            val body = Json.parseToJsonElement(request.body!!.decodeToString()).jsonObject
            val kind = body["kind"]!!.jsonPrimitive.content
            when (kind) {
                "REQUEST_STOP" -> {
                    currentDetail = taskDetail(
                        phase = "STOPPING",
                        rev = "7",
                        latest = controlCommand(commandId = "cmd-ctrl-1", kind = "REQUEST_STOP", status = "PENDING"),
                    )
                    jsonResponse("""{"taskId":"task-1","commandId":"cmd-ctrl-1","kind":"REQUEST_STOP","status":"PENDING","phase":"STOPPING","taskRev":"7"}""")
                }

                "CANCEL_RUN" -> {
                    currentDetail = taskDetail(
                        phase = "STOPPING",
                        rev = "8",
                        latest = controlCommand(commandId = "cmd-ctrl-2", kind = "CANCEL_RUN", status = "PENDING"),
                    )
                    jsonResponse("""{"taskId":"task-1","commandId":"cmd-ctrl-2","kind":"CANCEL_RUN","status":"PENDING","phase":"STOPPING","taskRev":"8"}""")
                }

                else -> errorResponse(500, "UNEXPECTED", "unexpected kind $kind")
            }
        }
        val (controller, _) = controllerFor(routes, devConfiguration())
        controller.start()
        controller.selectTask("task-1")
        val running = controller.state.value.taskDetail!!

        controller.requestControl(running, ControlKind.REQUEST_STOP)
        var state = controller.state.value
        assertEquals("STOPPING", state.taskDetail?.phase)
        assertEquals("PENDING", state.taskDetail?.latestControlCommand?.status)
        assertEquals("Stop requested", state.controlBanner?.title)
        assertTrue(state.controlBanner!!.message.contains("NOT cancelled yet"))
        assertNull(state.controlInFlight)
        val firstPost = routes.requestsTo("/api/v1/tasks/task-1/commands").single()
        assertEquals("androidclient-control:task-1:REQUEST_STOP:6:run-1:1", firstPost.headers["Idempotency-Key"])

        // Node reports the stop as UNSUPPORTED (degraded); task stays STOPPING.
        currentDetail = taskDetail(
            phase = "STOPPING",
            rev = "7",
            latest = controlCommand(commandId = "cmd-ctrl-1", kind = "REQUEST_STOP", status = "UNSUPPORTED"),
        )
        controller.refreshDetail("task-1")
        val stopping = controller.state.value.taskDetail!!
        assertEquals("UNSUPPORTED", stopping.latestControlCommand?.status)
        assertNotNull(ControlPlanner.retryableStoppingContext(stopping))

        controller.requestControl(stopping, ControlKind.CANCEL_RUN, retry = true)
        state = controller.state.value
        assertEquals("STOPPING", state.taskDetail?.phase)
        assertEquals("cmd-ctrl-2", state.taskDetail?.latestControlCommand?.commandId)
        assertTrue(ControlPlanner.inFlightStatuses.contains(state.taskDetail?.latestControlCommand?.status))
        val posts = routes.requestsTo("/api/v1/tasks/task-1/commands")
        assertEquals(2, posts.size)
        assertEquals(
            "androidclient-control-retry:task-1:CANCEL_RUN:7:run-1:1:cmd-ctrl-1",
            posts[1].headers["Idempotency-Key"],
        )
        assertTrue(posts[0].headers["Idempotency-Key"] != posts[1].headers["Idempotency-Key"])
    }

    @Test
    fun controlConflictShowsActionErrorAndRefreshes() = runBlocking {
        val routes = Routes()
        routes.taskDetail = { id ->
            jsonResponse(
                taskDetailJson(
                    taskId = id,
                    phase = "STOPPING",
                    rev = "7",
                    latestControlCommand = controlCommandJson(status = "PENDING"),
                ),
            )
        }
        routes.command = { errorResponse(409, "CONTROL_IN_PROGRESS", "control command cmd-ctrl-1 is already PENDING") }
        val (controller, _) = controllerFor(routes, devConfiguration())
        controller.start()
        controller.selectTask("task-1")
        val task = controller.state.value.taskDetail!!

        controller.requestControl(task, ControlKind.REQUEST_STOP, retry = true)
        val state = controller.state.value
        assertEquals("Control not queued", state.actionError?.title)
        assertTrue(state.actionError!!.message.contains("CONTROL_IN_PROGRESS"))
        assertTrue(state.actionError!!.hint!!.contains("already in flight"))
        assertNull(state.controlBanner)
        assertNull(state.controlInFlight)
    }

    @Test
    fun trustedDecisionOnExpiredSessionPromptsSignIn() = runBlocking {
        val routes = Routes()
        routes.identity = { jsonResponse(trustedIdentityJson()) }
        routes.taskDetail = { id ->
            jsonResponse(
                taskDetailJson(
                    taskId = id,
                    phase = "WAITING_DECISION",
                    rev = "5",
                    approvals = listOf(approvalJson(approvalId = "appr-c", taskRev = "5")),
                ),
            )
        }
        routes.decision = { HttpResponse(302, mapOf("location" to "/oauth2/sign_in"), ByteArray(0)) }
        val (controller, _) = controllerFor(routes, trustedConfiguration())
        controller.start()
        controller.completeLogin("oauth2_proxy=session")
        controller.selectTask("task-1")

        controller.decide(approval(approvalId = "appr-c", taskRev = "5"), "CORRECT", null)
        val state = controller.state.value
        assertFalse(state.isSignedIn)
        assertTrue(state.needsSignIn)
        assertTrue(state.tasks.isEmpty())
        assertNull(state.taskDetail)
        assertNull(state.decisionInFlight)
        assertNull(state.decisionBanner)
    }

    @Test
    fun autoRefreshTickGatesOnConfigurationAndSession() = runBlocking {
        val routes = Routes()
        val (disabled, _) = controllerFor(routes, devConfiguration(refreshSeconds = 0))
        disabled.start()
        val requestsAfterStart = routes.transport.requests.size
        assertFalse(disabled.autoRefreshTick())
        assertEquals(requestsAfterStart, routes.transport.requests.size)

        val (enabled, _) = controllerFor(routes, devConfiguration(refreshSeconds = 2))
        enabled.start()
        val before = routes.transport.requests.size
        assertTrue(enabled.autoRefreshTick())
        assertTrue(routes.transport.requests.size > before)
        assertNull(enabled.state.value.tasksError)
    }

    @Test
    fun loadNodesAndForgetSession() = runBlocking {
        val routes = Routes()
        routes.identity = { jsonResponse(trustedIdentityJson()) }
        routes.nodes = {
            jsonResponse("""{"nodes":[{"nodeId":"N3","capabilityRef":"K1","lastSeen":"t","availableActions":["START_RUN"],"environment":{"harness":"codex"}}]}""")
        }
        routes.taskList = {
            jsonResponse("""{"items":[${taskSummaryJson(creator = "user:u1")}],"nextCursor":"","hasMore":false}""")
        }
        val (controller, _) = controllerFor(routes, trustedConfiguration())
        controller.start()
        controller.completeLogin("oauth2_proxy=session")
        assertTrue(controller.state.value.isSignedIn)

        controller.loadNodes()
        assertEquals(1, controller.state.value.nodes.size)
        assertEquals("codex", controller.state.value.nodes[0].reportedHarness)
        controller.clearNodes()
        assertTrue(controller.state.value.nodes.isEmpty())

        controller.forgetSession()
        val state = controller.state.value
        assertFalse(state.isSignedIn)
        assertTrue(state.needsSignIn)
        assertTrue(state.tasks.isEmpty())
        assertEquals("Signed out locally", state.notice?.title)
        assertNull(state.trustedSession)
    }
}

private fun queryParam(request: HttpRequest, name: String): String? {
    val raw = URI(request.url).rawQuery ?: return null
    for (part in raw.split("&")) {
        val index = part.indexOf('=')
        if (index <= 0) continue
        if (part.substring(0, index) == name) return part.substring(index + 1)
    }
    return null
}

private fun taskDetailFixtureJson(
    taskId: String = "task-1",
    phase: String = "HOLDING",
    rev: String = "5",
    goalVersion: String = "1",
    goal: Goal = GoalText.sample(),
    runId: String? = "run-1",
    epoch: String? = "1",
): String = taskDetailJson(
    taskId = taskId,
    phase = phase,
    rev = rev,
    goalVersion = goalVersion,
    currentRunId = runId,
    currentRunEpoch = epoch,
    goal = GoalText.prettyJson(goal),
)

class ClientControllerP3Q6Tests {
    @Test
    fun p3SuccessQueuesNewRunWithoutClaimingItStartedAndRefreshesAudit() = runBlocking {
        val routes = Routes()
        val initialGoal = GoalText.sample()
        val revisedGoal = initialGoal.copy(instructionRef = "Revised instruction from Android")
        var phase = "HOLDING"
        var rev = "5"
        var goalVersion = "1"
        var goal = initialGoal
        var manifestIds = listOf("m-1")

        routes.taskList = {
            jsonResponse(
                """{"items":[${taskSummaryJson(taskId = "task-1", phase = phase, rev = rev, goalVersion = goalVersion, currentRunId = if (phase == "QUEUED") null else "run-1")}],"nextCursor":"","hasMore":false}""",
            )
        }
        routes.taskDetail = { id ->
            jsonResponse(
                taskDetailFixtureJson(
                    taskId = id,
                    phase = phase,
                    rev = rev,
                    goalVersion = goalVersion,
                    goal = goal,
                    runId = if (phase == "QUEUED") null else "run-1",
                    epoch = if (phase == "QUEUED") null else "1",
                ),
            )
        }
        routes.contextManifests = { request ->
            val items = manifestIds.map { manifestId ->
                manifestRecordJson(manifestId = manifestId, goalVersion = goalVersion, taskId = "task-1")
            }
            jsonResponse(manifestPageJson(items, nextCursor = items.size.toString(), hasMore = false))
        }
        routes.goals = { request ->
            val body = JsonSupport.json.decodeFromString(
                com.agentconsistency.nodeclient.core.models.GoalRevisionRequest.serializer(),
                request.body!!.decodeToString(),
            )
            goal = body.goal
            goalVersion = "2"
            phase = "QUEUED"
            rev = "6"
            manifestIds = listOf("m-1", "m-2")
            jsonResponse(
                goalRevisionAcceptedJson(
                    taskId = "task-1",
                    goalVersion = "2",
                    previousGoalVersion = "1",
                    phase = "QUEUED",
                    taskRev = "6",
                    commandId = "cmd-start-2",
                ),
                status = 202,
            )
        }

        val (controller, _) = controllerFor(routes, devConfiguration())
        controller.start()
        controller.selectTask("task-1")
        assertEquals("HOLDING", controller.state.value.taskDetail?.phase)
        assertEquals(listOf("m-1"), controller.state.value.contextManifests.map { it.manifestId })

        val task = assertNotNull(controller.state.value.taskDetail)
        val draft = GoalRevisionDraft(
            taskId = task.taskId,
            expectedTaskRev = task.rev,
            parentGoalVersion = task.goalVersion,
            reason = "  narrow scope  ",
            goalText = GoalText.prettyJson(revisedGoal),
        )
        val result = controller.reviseGoal(draft)
        assertTrue(result is GoalRevisionResult.Success, "expected P3 success, got $result")
        val outcome = (result as GoalRevisionResult.Success).outcome
        assertEquals("Goal revised to v2", outcome.title)
        assertEquals("1", outcome.previousGoalVersion)
        assertTrue(outcome.message.contains("phase QUEUED"))
        assertTrue(outcome.message.contains("START_RUN command cmd-start-2 queued"))
        assertTrue(outcome.message.contains("only after the node claims START_RUN"))
        assertFalse(outcome.message.lowercase().contains("run started"))

        val state = controller.state.value
        assertEquals("Goal revised to v2", state.goalBanner?.title)
        assertEquals("QUEUED", state.taskDetail?.phase)
        assertEquals("2", state.taskDetail?.goalVersion)
        assertEquals("6", state.taskDetail?.rev)
        assertNull(state.taskDetail?.currentRunId, "P3 must not create a run/epoch until the node claims START_RUN")
        assertNull(state.taskDetail?.currentRunEpoch)
        assertEquals("QUEUED", state.tasks.single().phase)
        assertFalse(state.goalRevisionInFlight)
        assertNull(state.actionError)

        // Q6 audit refreshed after P3 (newest first; m-2 is the newer record).
        assertEquals(listOf("m-2", "m-1"), state.contextManifests.map { it.manifestId })

        val posts = routes.requestsTo("/api/v1/tasks/task-1/goals")
        assertEquals(1, posts.size)
        val post = posts.single()
        assertEquals("actor:U7", post.headers["X-Actor"])
        assertNull(post.headers["Cookie"])
        assertNull(post.headers["X-Node-Id"], "P3 is a user endpoint")
        assertNull(post.headers["X-Node-Token"], "P3 is a user endpoint")
        assertEquals(GoalRevisionPlanner.prepare(task, draft).idempotencyKey, post.headers["Idempotency-Key"])
        val body = JsonSupport.json.decodeFromString(
            com.agentconsistency.nodeclient.core.models.GoalRevisionRequest.serializer(),
            post.body!!.decodeToString(),
        )
        assertEquals("5", body.expectedTaskRev)
        assertEquals("1", body.parentGoalVersion)
        assertEquals("narrow scope", body.reason)
        assertEquals(revisedGoal, body.goal)

        // Initial select + P3 success refresh (explicit refreshAudit=true).
        assertEquals(2, routes.requestsTo("/api/v1/tasks/task-1/context-manifests").size)
    }

    @Test
    fun p3ConflictsRefreshAndReturnSnapshotWhileForbiddenDoesNot() = runBlocking {
        val cases = listOf(
            Triple(409, "REV_CONFLICT", true),
            Triple(409, "GOAL_VERSION_CONFLICT", true),
            Triple(409, "INVALID_TASK_STATE", true),
            Triple(409, "KEY_REUSED", true),
            Triple(403, "FORBIDDEN", false),
        )
        for ((status, code, shouldRefresh) in cases) {
            val routes = Routes()
            var rev = "5"
            var goalVersion = "1"
            val refreshedGoal = GoalText.sample().copy(instructionRef = "refreshed server goal")
            routes.taskList = {
                jsonResponse("""{"items":[${taskSummaryJson(taskId = "task-1", phase = "HOLDING", rev = rev, goalVersion = goalVersion)}],"nextCursor":"","hasMore":false}""")
            }
            routes.taskDetail = { id ->
                jsonResponse(
                    taskDetailFixtureJson(
                        taskId = id,
                        phase = "HOLDING",
                        rev = rev,
                        goalVersion = goalVersion,
                        goal = if (rev == "6") refreshedGoal else GoalText.sample(),
                    ),
                )
            }
            routes.goals = {
                if (shouldRefresh) {
                    rev = "6"
                    goalVersion = "2"
                }
                errorResponse(status, code, "server detail for $code")
            }
            val (controller, _) = controllerFor(routes, devConfiguration())
            controller.start()
            controller.selectTask("task-1")
            val detailCallsBefore = routes.requestsTo("/api/v1/tasks/task-1").size
            val contextCallsBefore = routes.requestsTo("/api/v1/tasks/task-1/context-manifests").size
            val draft = GoalRevisionDraft(
                taskId = "task-1",
                expectedTaskRev = "5",
                parentGoalVersion = "1",
                reason = "my careful reason",
                goalText = GoalText.prettyJson(GoalText.sample().copy(instructionRef = "my edited goal")),
            )

            val result = controller.reviseGoal(draft)
            assertTrue(result is GoalRevisionResult.Failure, "$code should fail")
            val failure = (result as GoalRevisionResult.Failure)
            assertEquals(code, failure.failure.code, code)
            assertEquals(shouldRefresh, failure.failure.shouldRefresh, code)
            assertTrue(failure.failure.message.contains(code), "$code message: ${failure.failure.message}")

            val state = controller.state.value
            assertNull(state.goalBanner, "$code must not show a success banner")
            assertNull(state.actionError, "$code is surfaced by the editor, not as a global action error")
            assertFalse(state.goalRevisionInFlight, code)

            if (shouldRefresh) {
                // Snapshot guards come from the refreshed task; the draft's goal/reason are not overwritten.
                val refreshed = assertNotNull(failure.refreshedTask, code)
                assertEquals("6", refreshed.rev, code)
                assertEquals("2", refreshed.goalVersion, code)
                assertEquals("6", state.taskDetail?.rev, code)
                assertEquals("2", state.taskDetail?.goalVersion, code)
                assertTrue(routes.requestsTo("/api/v1/tasks/task-1").size > detailCallsBefore, code)
                assertEquals(contextCallsBefore, routes.requestsTo("/api/v1/tasks/task-1/context-manifests").size, "$code conflict refresh need not reload audit")
                val synced = GoalRevisionPlanner.syncSnapshotAfterConflict(draft, refreshed)
                assertEquals("6", synced.expectedTaskRev, code)
                assertEquals("2", synced.parentGoalVersion, code)
                assertEquals("my careful reason", synced.reason, code)
                assertEquals("my edited goal", GoalText.parse(synced.goalText).instructionRef, code)
            } else {
                assertNull(failure.refreshedTask, code)
                assertEquals(detailCallsBefore, routes.requestsTo("/api/v1/tasks/task-1").size, "$code must not refresh")
                assertEquals("5", state.taskDetail?.rev, code)
            }
        }
    }

    @Test
    fun p3LocalValidationAndPhaseGateStopBeforeNetwork() = runBlocking {
        val routes = Routes()
        routes.taskList = {
            jsonResponse("""{"items":[${taskSummaryJson(taskId = "task-1", phase = "RUNNING", rev = "4")}],"nextCursor":"","hasMore":false}""")
        }
        routes.taskDetail = { id -> jsonResponse(taskDetailFixtureJson(taskId = id, phase = "RUNNING", rev = "4")) }
        val (controller, _) = controllerFor(routes, devConfiguration())
        controller.start()
        controller.selectTask("task-1")
        val detailCallsBefore = routes.requestsTo("/api/v1/tasks/task-1").size
        val draft = GoalRevisionDraft(
            taskId = "task-1",
            expectedTaskRev = "4",
            parentGoalVersion = "1",
            reason = "reason",
            goalText = GoalText.prettyJson(GoalText.sample()),
        )
        val phaseFailure = controller.reviseGoal(draft)
        assertTrue(phaseFailure is GoalRevisionResult.Failure)
        assertEquals("Goal not revised", (phaseFailure as GoalRevisionResult.Failure).failure.title)
        assertTrue(phaseFailure.failure.message.contains("HOLDING or WAITING_DECISION"))
        assertFalse(phaseFailure.failure.shouldRefresh)
        assertTrue(routes.requestsTo("/api/v1/tasks/task-1/goals").isEmpty())
        assertEquals(detailCallsBefore, routes.requestsTo("/api/v1/tasks/task-1").size, "local validation must not trigger a server refresh")

        // Empty reason on an eligible task is also rejected locally.
        val holdingRoutes = Routes()
        holdingRoutes.taskDetail = { id -> jsonResponse(taskDetailFixtureJson(taskId = id, phase = "HOLDING", rev = "5")) }
        val (holdingController, _) = controllerFor(holdingRoutes, devConfiguration())
        holdingController.start()
        holdingController.selectTask("task-1")
        val emptyReason = holdingController.reviseGoal(draft.copy(taskId = "task-1", expectedTaskRev = "5", reason = "   "))
        assertTrue(emptyReason is GoalRevisionResult.Failure)
        assertTrue((emptyReason as GoalRevisionResult.Failure).failure.message.contains("A reason is required"))
        assertTrue(holdingRoutes.requestsTo("/api/v1/tasks/task-1/goals").isEmpty())

        // Stale snapshot values are allowed locally so the server can report REV_CONFLICT.
        val stale = holdingController.reviseGoal(draft.copy(taskId = "task-1", expectedTaskRev = "4", parentGoalVersion = "0"))
        assertTrue(stale is GoalRevisionResult.Failure)
        assertEquals("UNEXPECTED", (stale as GoalRevisionResult.Failure).failure.code)
        assertEquals(1, holdingRoutes.requestsTo("/api/v1/tasks/task-1/goals").size, "stale guards are sent so the server can reject them")
    }

    @Test
    fun q6AuditPaginatesInBoundedBatchesAndLoadMoreAppendsNewerPages() = runBlocking {
        val routes = Routes()
        routes.taskDetail = { id -> jsonResponse(taskDetailFixtureJson(taskId = id, phase = "RUNNING", rev = "3")) }
        // Six oldest-first records served one per page; cursors are opaque position strings.
        routes.contextManifests = { request ->
            val cursor = queryParam(request, "afterCursor")?.toIntOrNull() ?: 0
            val next = cursor + 1
            val item = manifestRecordJson(
                manifestId = "m-$next",
                goalVersion = if (next <= 3) "1" else "2",
                runId = if (next <= 3) "run-1" else "run-2",
            )
            jsonResponse(manifestPageJson(listOf(item), nextCursor = next.toString(), hasMore = next < 6))
        }
        val (controller, _) = controllerFor(routes, devConfiguration())
        controller.start()
        controller.selectTask("task-1")

        // Initial load is bounded to MAX_PAGES_PER_BATCH (5) pages: m-1..m-5 are
        // fetched, hasMore=true with an advancing cursor, and display is newest-first.
        var state = controller.state.value
        assertEquals(listOf("m-5", "m-4", "m-3", "m-2", "m-1"), state.contextManifests.map { it.manifestId })
        assertEquals("task-1", state.contextManifestsTaskID)
        assertTrue(state.contextManifestsHasMore)
        assertTrue(state.contextManifestsCanLoadMore)
        assertEquals("5", state.contextManifestsNextCursor)
        assertEquals(5, state.contextManifestsPagesLoaded)
        assertNull(state.contextManifestsError)
        val initialQ6 = routes.requestsTo("/api/v1/tasks/task-1/context-manifests")
        assertEquals(5, initialQ6.size)
        assertEquals(listOf(null, "1", "2", "3", "4"), initialQ6.map { queryParam(it, "afterCursor") })
        assertTrue(initialQ6.all { queryParam(it, "limit") == "100" })
        assertEquals("actor:U7", initialQ6.first().headers["X-Actor"])
        assertNull(initialQ6.first().headers["Idempotency-Key"], "Q6 is a read")

        // Load more fetches the next batch (the remaining page m-6) and prepends it newest-first.
        controller.loadMoreContextManifests()
        state = controller.state.value
        assertEquals(listOf("m-6", "m-5", "m-4", "m-3", "m-2", "m-1"), state.contextManifests.map { it.manifestId })
        assertFalse(state.contextManifestsHasMore)
        assertFalse(state.contextManifestsCanLoadMore)
        assertEquals(6, state.contextManifestsPagesLoaded)
        assertEquals(6, routes.requestsTo("/api/v1/tasks/task-1/context-manifests").size)
        val loadMoreRequest = routes.requestsTo("/api/v1/tasks/task-1/context-manifests").last()
        assertEquals("5", queryParam(loadMoreRequest, "afterCursor"))

        // Exhausted cursor: Load more is a local no-op.
        controller.loadMoreContextManifests()
        assertEquals(6, routes.requestsTo("/api/v1/tasks/task-1/context-manifests").size)
        assertNull(state.contextManifestsError)
    }

    @Test
    fun q6StuckCursorBoundsPaginationAndDisablesLoadMore() = runBlocking {
        val routes = Routes()
        routes.taskDetail = { id -> jsonResponse(taskDetailFixtureJson(taskId = id, phase = "RUNNING", rev = "3")) }
        routes.contextManifests = {
            jsonResponse(manifestPageJson(listOf(manifestRecordJson(manifestId = "m-1")), nextCursor = "1", hasMore = true))
        }
        val (controller, _) = controllerFor(routes, devConfiguration())
        controller.start()
        controller.selectTask("task-1")
        val state = controller.state.value
        assertEquals(listOf("m-1"), state.contextManifests.map { it.manifestId })
        assertTrue(state.contextManifestsHasMore)
        assertFalse(state.contextManifestsCanLoadMore, "a non-advancing cursor must disable Load more")
        assertEquals("1", state.contextManifestsNextCursor)
        assertEquals(1, state.contextManifestsPagesLoaded)
        assertEquals(2, routes.requestsTo("/api/v1/tasks/task-1/context-manifests").size)

        controller.loadMoreContextManifests()
        assertEquals(2, routes.requestsTo("/api/v1/tasks/task-1/context-manifests").size, "Load more must be a no-op when cursor is stuck")

        val notice = assertNotNull(
            ContextAudit.boundedNotice(
                loadedCount = state.contextManifests.size,
                pagesLoaded = state.contextManifestsPagesLoaded,
                hasMore = state.contextManifestsHasMore,
                canLoadMore = state.contextManifestsCanLoadMore,
            ),
        )
        assertTrue(notice.contains("did not return an advancing cursor"))
        assertTrue(notice.contains("Load more is unavailable"))
    }

    @Test
    fun q6ForbiddenAndNotFoundProduceNoticesWithoutBreakingTaskDetail() = runBlocking {
        for ((status, code, expectedHint) in listOf(
            Triple(403, "FORBIDDEN", "allowlist"),
            Triple(404, "NOT_FOUND", "context-manifests"),
        )) {
            val routes = Routes()
            routes.taskDetail = { id -> jsonResponse(taskDetailFixtureJson(taskId = id, phase = "RUNNING", rev = "3")) }
            routes.contextManifests = { errorResponse(status, code, "q6 $code detail") }
            val (controller, _) = controllerFor(routes, devConfiguration())
            controller.start()
            controller.selectTask("task-1")
            var state = controller.state.value
            assertEquals("RUNNING", state.taskDetail?.phase, "$code must not break the task detail")
            assertTrue(state.contextManifests.isEmpty())
            val error = assertNotNull(state.contextManifestsError, code)
            assertTrue(error.contains(code), error)
            assertTrue(error.contains(expectedHint), error)
            assertFalse(state.isLoadingContextManifests)

            // Retry calls Q6 again.
            controller.refreshContextManifests()
            state = controller.state.value
            assertEquals(2, routes.requestsTo("/api/v1/tasks/task-1/context-manifests").size)
        }
    }

    @Test
    fun q6LoadMoreFailureKeepsExistingSummariesAndRemainsRetryable() = runBlocking {
        val routes = Routes()
        routes.taskDetail = { id -> jsonResponse(taskDetailFixtureJson(taskId = id, phase = "RUNNING", rev = "3")) }
        var failOnCursorFive = true
        routes.contextManifests = { request ->
            val cursor = queryParam(request, "afterCursor")?.toIntOrNull() ?: 0
            if (cursor == 5 && failOnCursorFive) {
                errorResponse(500, "INTERNAL", "audit backend exploded")
            } else {
                val next = cursor + 1
                jsonResponse(
                    manifestPageJson(
                        listOf(manifestRecordJson(manifestId = "m-$next")),
                        nextCursor = next.toString(),
                        hasMore = next < 6,
                    ),
                )
            }
        }
        val (controller, _) = controllerFor(routes, devConfiguration())
        controller.start()
        controller.selectTask("task-1")
        // The initial bounded batch of 5 pages succeeded; Load more hits the failing page.
        assertEquals(5, controller.state.value.contextManifests.size)

        controller.loadMoreContextManifests()
        val state = controller.state.value
        assertEquals(listOf("m-5", "m-4", "m-3", "m-2", "m-1"), state.contextManifests.map { it.manifestId }, "existing summaries must be kept")
        val error = assertNotNull(state.contextManifestsError)
        assertTrue(error.contains("HTTP 500 INTERNAL"))
        assertTrue(state.contextManifestsHasMore)
        assertTrue(state.contextManifestsCanLoadMore, "a failed load-more stays retryable")
        assertEquals("5", state.contextManifestsNextCursor)
        assertEquals(5, state.contextManifestsPagesLoaded)
        assertFalse(state.isLoadingContextManifests)

        // Retrying Load more succeeds once the backend recovers.
        failOnCursorFive = false
        controller.loadMoreContextManifests()
        val recovered = controller.state.value
        assertEquals(listOf("m-6", "m-5", "m-4", "m-3", "m-2", "m-1"), recovered.contextManifests.map { it.manifestId })
        assertNull(recovered.contextManifestsError)
        assertFalse(recovered.contextManifestsHasMore)
        assertEquals(6, recovered.contextManifestsPagesLoaded)
    }

    @Test
    fun q6AutoRefreshKeepsAuditAndExplicitRefreshReloadsIt() = runBlocking {
        val routes = Routes()
        routes.taskDetail = { id -> jsonResponse(taskDetailFixtureJson(taskId = id, phase = "RUNNING", rev = "3")) }
        routes.contextManifests = {
            jsonResponse(manifestPageJson(listOf(manifestRecordJson(manifestId = "m-1")), nextCursor = "1", hasMore = false))
        }
        val (controller, _) = controllerFor(routes, devConfiguration(refreshSeconds = 2))
        controller.start()
        controller.selectTask("task-1")
        assertEquals(1, routes.requestsTo("/api/v1/tasks/task-1/context-manifests").size)

        assertTrue(controller.autoRefreshTick())
        assertEquals(1, routes.requestsTo("/api/v1/tasks/task-1/context-manifests").size, "silent auto-refresh keeps loaded audit summaries")

        controller.refreshAll(silent = false)
        assertEquals(2, routes.requestsTo("/api/v1/tasks/task-1/context-manifests").size, "manual refresh reloads audit summaries")

        controller.refreshDetail("task-1")
        assertEquals(3, routes.requestsTo("/api/v1/tasks/task-1/context-manifests").size)

        controller.refreshContextManifests()
        assertEquals(4, routes.requestsTo("/api/v1/tasks/task-1/context-manifests").size)
        assertEquals(listOf("m-1"), controller.state.value.contextManifests.map { it.manifestId })
    }

    @Test
    fun q6TaskSwitchResetsAuditAndTrustedRequestsSendCookieOnly() = runBlocking {
        val routes = Routes()
        routes.identity = { request ->
            if (request.headers["Cookie"] == "oauth2_proxy=session-cookie-value") {
                jsonResponse(trustedIdentityJson())
            } else {
                errorResponse(401, "UNAUTHENTICATED", "missing edge session")
            }
        }
        routes.taskDetail = { id -> jsonResponse(taskDetailFixtureJson(taskId = id, phase = "RUNNING", rev = "3")) }
        routes.contextManifests = { request ->
            val taskId = URI(request.url).path.removePrefix("/api/v1/tasks/").removeSuffix("/context-manifests")
            val manifestId = if (taskId == "task-2") "m-task-2" else "m-task-1"
            jsonResponse(manifestPageJson(listOf(manifestRecordJson(manifestId = manifestId, taskId = taskId)), nextCursor = "1", hasMore = false))
        }
        val (controller, _) = controllerFor(routes, trustedConfiguration())
        controller.start()
        controller.completeLogin("oauth2_proxy=session-cookie-value")
        assertTrue(controller.state.value.isSignedIn)

        val requestsBeforeTask = routes.transport.requests.size
        controller.selectTask("task-1")
        assertEquals(listOf("m-task-1"), controller.state.value.contextManifests.map { it.manifestId })
        controller.selectTask("task-2")
        assertEquals(listOf("m-task-2"), controller.state.value.contextManifests.map { it.manifestId })
        assertEquals("task-2", controller.state.value.contextManifestsTaskID)

        val selectedRequests = routes.transport.requests.drop(requestsBeforeTask)
        assertTrue(selectedRequests.any { URI(it.url).path.endsWith("/context-manifests") })
        for (request in selectedRequests) {
            assertEquals("oauth2_proxy=session-cookie-value", request.headers["Cookie"])
            assertNull(request.headers["X-Actor"], "trusted mode never sends X-Actor")
            assertNull(request.headers["X-Node-Id"])
            assertNull(request.headers["X-Node-Token"])
            if (URI(request.url).path.endsWith("/context-manifests")) {
                assertNull(request.headers["Idempotency-Key"])
            }
        }
    }
}


/**
 * Controller-level P4 STEER_RUN and approval-preview tests: queued-only
 * semantics, refresh/error mapping, local gating, trusted headers,
 * stop/cancel independence while a steer is pending, auto-refresh suppression
 * while a steer request is in flight, and unchanged A3 decision payloads with
 * previews (valid, absent or malformed).
 */
class ClientControllerSteerTests {
    private data class LocalSteerCase(
        val label: String,
        val phase: String = "RUNNING",
        val runId: String? = "run-1",
        val epoch: String? = "1",
        val latest: String? = null,
        val instruction: String = "focus",
        val snapshotTaskId: String? = null,
        val expectedCode: String?,
        val expectedMessage: String,
    )

    private fun bodyJson(request: HttpRequest) = Json.parseToJsonElement(request.body!!.decodeToString()).jsonObject

    private fun runningRoutes(
        phase: String = "RUNNING",
        rev: String = "7",
        latest: String? = null,
        runId: String? = "run-1",
        epoch: String? = "1",
        approvals: List<String> = emptyList(),
    ): Routes {
        val routes = Routes()
        routes.taskList = {
            jsonResponse("""{"items":[${taskSummaryJson(taskId = "task-1", phase = phase, rev = rev)}],"nextCursor":"","hasMore":false}""")
        }
        routes.taskDetail = { id ->
            jsonResponse(
                taskDetailJson(
                    taskId = id,
                    phase = phase,
                    rev = rev,
                    currentRunId = runId,
                    currentRunEpoch = epoch,
                    latestControlCommand = latest,
                    approvals = approvals,
                ),
            )
        }
        return routes
    }

    @Test
    fun steerSuccessIsQueuedOnlyAndRefreshedProjectionIsAuthoritative() = runBlocking {
        val routes = Routes()
        var latest: String? = null
        routes.taskList = {
            jsonResponse("""{"items":[${taskSummaryJson(taskId = "task-1", phase = "RUNNING", rev = "7")}],"nextCursor":"","hasMore":false}""")
        }
        routes.taskDetail = { id ->
            jsonResponse(
                taskDetailJson(
                    taskId = id,
                    phase = "RUNNING",
                    rev = "7",
                    currentRunId = "run-1",
                    currentRunEpoch = "1",
                    latestControlCommand = latest,
                ),
            )
        }
        routes.command = { request ->
            assertEquals("POST", request.method)
            assertEquals("STEER_RUN", bodyJson(request)["kind"]!!.jsonPrimitive.content)
            latest = steerCommandJson(
                commandId = "cmd-steer-1",
                status = "PENDING",
                instruction = "focus on the failing test",
                expectedPhase = "RUNNING",
            )
            jsonResponse(
                steerAcceptedJson(taskId = "task-1", commandId = "cmd-steer-1", phase = "RUNNING", taskRev = "7"),
                status = 202,
            )
        }
        val (controller, _) = controllerFor(routes, devConfiguration())
        controller.start()
        controller.selectTask("task-1")
        val task = assertNotNull(controller.state.value.taskDetail)
        val requestsBefore = routes.transport.requests.size
        val detailGetsBefore = routes.requestsTo("/api/v1/tasks/task-1").count { it.method == "GET" }
        val listGetsBefore = routes.requestsTo("/api/v1/tasks").count { it.method == "GET" }

        val result = controller.requestSteer(task, "  focus on the failing test  ")
        assertTrue(result is SteerResult.Success, "steer should be accepted: $result")
        val outcome = (result as SteerResult.Success).outcome
        assertEquals("Steer queued", outcome.title)
        assertEquals("PENDING", outcome.status)
        assertEquals("RUNNING", outcome.taskPhase)
        assertEquals("7", outcome.taskRev)
        assertTrue(outcome.message.contains("NOT delivered yet"))
        assertFalse(outcome.message.contains("Steer delivered"))
        assertFalse(outcome.message.contains("was delivered"))
        assertFalse(outcome.message.contains("APPROVED"))

        val state = controller.state.value
        assertEquals(outcome, state.steerBanner)
        assertNull(state.actionError)
        assertFalse(state.steerInFlight)
        assertFalse(state.isWriteInFlight)
        val refreshed = assertNotNull(state.taskDetail)
        assertEquals("RUNNING", refreshed.phase)
        assertEquals("7", refreshed.rev)
        val latestCommand = assertNotNull(refreshed.latestControlCommand)
        assertEquals("STEER_RUN", latestCommand.kind)
        assertEquals("PENDING", latestCommand.status)
        assertEquals("focus on the failing test", latestCommand.instruction)
        assertEquals("task-1", state.tasks.single().taskId)
        assertEquals("RUNNING", state.tasks.single().phase)

        // The command POST is a user endpoint: dev X-Actor, no node headers, deterministic key/body.
        val commandGets = routes.requestsTo("/api/v1/tasks/task-1/commands")
        assertEquals(1, commandGets.size)
        val post = commandGets.single()
        assertEquals("actor:U7", post.headers["X-Actor"])
        assertNull(post.headers["Cookie"])
        assertNull(post.headers["X-Node-Id"])
        assertNull(post.headers["X-Node-Token"])
        assertEquals(
            SteerPlanner.idempotencyKey(task, "focus on the failing test", "android client: steer active turn"),
            post.headers["Idempotency-Key"],
        )
        val body = bodyJson(post)
        assertEquals("7", body["expectedTaskRev"]!!.jsonPrimitive.content)
        assertEquals("run-1", body["runId"]!!.jsonPrimitive.content)
        assertEquals("1", body["epoch"]!!.jsonPrimitive.content)
        assertEquals("STEER_RUN", body["kind"]!!.jsonPrimitive.content)
        assertEquals("focus on the failing test", body["instruction"]!!.jsonPrimitive.content)
        assertEquals("android client: steer active turn", body["reason"]!!.jsonPrimitive.content)

        // Detail, list and audit were refreshed after the 202 (Q6 is task-scoped and may reload).
        assertTrue(routes.transport.requests.size > requestsBefore)
        assertTrue(routes.requestsTo("/api/v1/tasks/task-1").count { it.method == "GET" } > detailGetsBefore)
        assertTrue(routes.requestsTo("/api/v1/tasks").count { it.method == "GET" } > listGetsBefore)

        // The refreshed PENDING steer keeps the editor disabled; stop/cancel remain offered.
        val eval = SteerPlanner.evaluate(refreshed)
        assertTrue(eval.steerInFlight)
        assertFalse(eval.inputAvailable)
        assertEquals("PENDING", eval.status!!.command.status)
        assertTrue(eval.stopCancelAvailableWhileSteerPending)
        assertEquals(PresentationTone.PENDING, TaskPresentation.controlSummary(refreshed)!!.tone)

        // Node APPLIED receipt: delivery now shown from the refreshed projection, never from the 202 banner.
        latest = steerCommandJson(
            commandId = "cmd-steer-1",
            status = "APPLIED",
            instruction = "focus on the failing test",
            receipt = receiptJson("APPLIED", "delivered to active turn"),
            expectedPhase = "RUNNING",
        )
        controller.refreshDetail("task-1")
        val deliveredState = controller.state.value
        assertEquals(outcome, deliveredState.steerBanner, "queued banner is not rewritten into a delivery claim")
        val deliveredTask = assertNotNull(deliveredState.taskDetail)
        val delivered = assertNotNull(SteerPlanner.evaluate(deliveredTask).status)
        assertTrue(delivered.delivered)
        assertEquals(PresentationTone.SUCCESS, delivered.tone)
        assertTrue(delivered.detail.contains("Steer delivered"))
        assertTrue(delivered.detail.contains("delivered to active turn"))
        assertEquals(PresentationTone.SUCCESS, TaskPresentation.controlSummary(deliveredTask)!!.tone)
        assertTrue(SteerPlanner.evaluate(deliveredTask).inputAvailable, "terminal steer allows the next steer")
        controller.dismissSteerBanner()
        assertNull(controller.state.value.steerBanner)
    }

    @Test
    fun serverConflictsMapToFailuresAndRefreshOnlyForConflictCodes() = runBlocking {
        val cases = listOf(
            Triple(409, "STEER_IN_PROGRESS", true),
            Triple(409, "CONTROL_IN_PROGRESS", true),
            Triple(409, "INVALID_TASK_STATE", true),
            Triple(409, "REV_CONFLICT", true),
            Triple(409, "RUN_CONFLICT", true),
            Triple(412, "EPOCH_STALE", true),
            Triple(409, "KEY_REUSED", true),
            Triple(409, "NO_ACTIVE_RUN", true),
            Triple(403, "FORBIDDEN", false),
            Triple(500, "INTERNAL", false),
        )
        for ((status, code, expectRefresh) in cases) {
            val routes = Routes()
            var detailCalls = 0
            var listCalls = 0
            routes.taskList = {
                listCalls += 1
                jsonResponse("""{"items":[${taskSummaryJson(taskId = "task-1", phase = "RUNNING", rev = "7")}],"nextCursor":"","hasMore":false}""")
            }
            routes.taskDetail = { id ->
                detailCalls += 1
                jsonResponse(taskDetailJson(taskId = id, phase = "RUNNING", rev = "7", currentRunId = "run-1", currentRunEpoch = "1"))
            }
            routes.command = { errorResponse(status, code, "server says $code") }
            val (controller, _) = controllerFor(routes, devConfiguration())
            controller.start()
            controller.selectTask("task-1")
            val task = assertNotNull(controller.state.value.taskDetail)
            val detailBefore = detailCalls
            val listBefore = listCalls

            val result = controller.requestSteer(task, "focus on the failing test")
            assertTrue(result is SteerResult.Failure, "$code should fail: $result")
            val failure = (result as SteerResult.Failure).failure
            assertEquals("Steer not sent", failure.title, code)
            assertEquals(code, failure.code, code)
            assertTrue(failure.message.contains(code), "$code message: ${failure.message}")
            assertEquals(expectRefresh, failure.shouldRefresh, code)
            val state = controller.state.value
            assertNull(state.steerBanner, code)
            assertFalse(state.steerInFlight, code)
            assertNull(state.steerBanner, code)
            assertEquals("Steer not sent", state.actionError?.title, code)
            assertTrue(state.actionError!!.message.contains(code), code)
            if (expectRefresh) {
                assertTrue(detailCalls > detailBefore, "$code should refresh detail ($detailBefore -> $detailCalls)")
                assertTrue(listCalls > listBefore, "$code should refresh list ($listBefore -> $listCalls)")
            } else {
                assertEquals(detailBefore, detailCalls, "$code must not refresh detail")
                assertEquals(listBefore, listCalls, "$code must not refresh list")
            }
        }
    }

    @Test
    fun localValidationAndGatingRejectBeforeNetwork() = runBlocking {
        val cases = listOf(
            LocalSteerCase("empty", instruction = "   ", expectedCode = null, expectedMessage = "non-empty"),
            LocalSteerCase("nul", instruction = "focus\u0000now", expectedCode = null, expectedMessage = "NUL"),
            LocalSteerCase("too-long", instruction = "x".repeat(4001), expectedCode = null, expectedMessage = "4000"),
            LocalSteerCase("holding", phase = "HOLDING", expectedCode = "INVALID_TASK_STATE", expectedMessage = "HOLDING"),
            LocalSteerCase("no-run", runId = null, expectedCode = "NO_ACTIVE_RUN", expectedMessage = "no active run"),
            LocalSteerCase(
                "hard-pending",
                latest = controlCommandJson(commandId = "cmd-stop-1", kind = "REQUEST_STOP", status = "PENDING", expectedPhase = "RUNNING"),
                expectedCode = "CONTROL_IN_PROGRESS",
                expectedMessage = "Steer is disabled while",
            ),
            LocalSteerCase(
                "steer-pending",
                latest = steerCommandJson(commandId = "cmd-steer-1", status = "PENDING", instruction = "first"),
                expectedCode = "STEER_IN_PROGRESS",
                expectedMessage = "cmd-steer-1",
            ),
            LocalSteerCase("wrong-snapshot", snapshotTaskId = "task-other", expectedCode = null, expectedMessage = "Load the task"),
        )
        for (case in cases) {
            val routes = runningRoutes(
                phase = case.phase,
                rev = "7",
                latest = case.latest,
                runId = case.runId,
                epoch = case.epoch,
            )
            val (controller, _) = controllerFor(routes, devConfiguration())
            controller.start()
            controller.selectTask("task-1")
            val task = assertNotNull(controller.state.value.taskDetail)
            val before = routes.transport.requests.size

            val snapshot = if (case.snapshotTaskId != null) task.copy(taskId = case.snapshotTaskId) else task
            val result = controller.requestSteer(snapshot, case.instruction)
            assertTrue(result is SteerResult.Failure, "${case.label} should fail locally: $result")
            val failure = (result as SteerResult.Failure).failure
            assertEquals(case.expectedCode, failure.code, case.label)
            assertFalse(failure.shouldRefresh, "${case.label} local failures must not request a refresh")
            assertTrue(failure.message.contains(case.expectedMessage), "${case.label}: ${failure.message}")
            val state = controller.state.value
            assertNull(state.steerBanner, case.label)
            assertNull(state.actionError, "${case.label}: local failures stay in the Steer card")
            assertFalse(state.steerInFlight, case.label)
            assertEquals(before, routes.transport.requests.size, "${case.label} must not touch the network")
            assertTrue(routes.requestsTo("/api/v1/tasks/task-1/commands").isEmpty(), case.label)
        }
    }

    @Test
    fun trustedModeSteerSendsCookieOnly() = runBlocking {
        val routes = Routes()
        routes.identity = { jsonResponse(trustedIdentityJson()) }
        routes.taskList = {
            jsonResponse("""{"items":[${taskSummaryJson(creator = "user:u1", taskId = "task-1", phase = "RUNNING", rev = "7")}],"nextCursor":"","hasMore":false}""")
        }
        routes.taskDetail = { id ->
            jsonResponse(taskDetailJson(taskId = id, phase = "RUNNING", rev = "7", currentRunId = "run-1", currentRunEpoch = "1"))
        }
        routes.command = { jsonResponse(steerAcceptedJson(taskId = "task-1", commandId = "cmd-steer-1", phase = "RUNNING", taskRev = "7"), status = 202) }
        val (controller, _) = controllerFor(routes, trustedConfiguration())
        controller.start()
        controller.completeLogin("__Host-sinan_sso=session-cookie-value")
        controller.selectTask("task-1")
        val task = assertNotNull(controller.state.value.taskDetail)
        val before = routes.transport.requests.size

        val result = controller.requestSteer(task, "focus on the failing test")
        assertTrue(result is SteerResult.Success, "trusted steer should succeed: $result")
        val added = routes.transport.requests.drop(before)
        assertTrue(added.isNotEmpty())
        for (request in added) {
            assertEquals("__Host-sinan_sso=session-cookie-value", request.headers["Cookie"])
            assertNull(request.headers["X-Actor"], "trusted mode never sends X-Actor")
            assertNull(request.headers["X-Node-Id"])
            assertNull(request.headers["X-Node-Token"])
        }
        val post = added.single { URI(it.url).path.endsWith("/commands") && it.method == "POST" }
        assertTrue(post.headers["Idempotency-Key"]!!.startsWith("androidclient-steer:task-1:7:run-1:1:none:"))
        val raw = post.body!!.decodeToString()
        assertTrue(raw.contains("focus on the failing test"))
        assertEquals("actor:U7", task.creator, "task creator metadata is unrelated to the trusted request identity")
    }

    @Test
    fun stopCancelRemainAvailableWhileSteerPendingAndSteerIsDisabledForHardControls() = runBlocking {
        val routes = Routes()
        var phase = "RUNNING"
        var rev = "7"
        var latest: String? = steerCommandJson(status = "PENDING", instruction = "focus on the failing test")
        routes.taskList = {
            jsonResponse("""{"items":[${taskSummaryJson(taskId = "task-1", phase = phase, rev = rev)}],"nextCursor":"","hasMore":false}""")
        }
        routes.taskDetail = { id ->
            jsonResponse(
                taskDetailJson(
                    taskId = id,
                    phase = phase,
                    rev = rev,
                    currentRunId = "run-1",
                    currentRunEpoch = "1",
                    latestControlCommand = latest,
                ),
            )
        }
        routes.command = { request ->
            val kind = bodyJson(request)["kind"]!!.jsonPrimitive.content
            assertEquals("REQUEST_STOP", kind)
            phase = "STOPPING"
            rev = "8"
            latest = controlCommandJson(commandId = "cmd-stop-1", kind = "REQUEST_STOP", status = "PENDING", expectedPhase = "STOPPING")
            jsonResponse(
                """{"taskId":"task-1","commandId":"cmd-stop-1","kind":"REQUEST_STOP","status":"PENDING","phase":"STOPPING","taskRev":"8","commandUrl":"/v1/commands/cmd-stop-1"}""",
                status = 202,
            )
        }
        val (controller, _) = controllerFor(routes, devConfiguration())
        controller.start()
        controller.selectTask("task-1")
        val running = assertNotNull(controller.state.value.taskDetail)
        assertTrue(ControlPlanner.options(running).map { it.kind } == listOf(ControlKind.REQUEST_STOP, ControlKind.CANCEL_RUN))
        val pendingEval = SteerPlanner.evaluate(running)
        assertFalse(pendingEval.inputAvailable)
        assertTrue(pendingEval.stopCancelAvailableWhileSteerPending)

        controller.requestControl(running, ControlKind.REQUEST_STOP)
        val state = controller.state.value
        assertEquals("Stop requested", state.controlBanner?.title)
        assertTrue(state.controlBanner!!.message.contains("NOT cancelled yet"))
        assertNull(state.controlInFlight)
        val stopped = assertNotNull(state.taskDetail)
        assertEquals("STOPPING", stopped.phase)
        assertEquals("8", stopped.rev)
        val latestCommand = assertNotNull(stopped.latestControlCommand)
        assertEquals("REQUEST_STOP", latestCommand.kind)
        assertEquals("PENDING", latestCommand.status)

        val post = routes.requestsTo("/api/v1/tasks/task-1/commands").single { it.method == "POST" }
        val rawBody = post.body!!.decodeToString()
        assertFalse(rawBody.contains("instruction"), "stop request must not carry a steer instruction: $rawBody")
        assertEquals("REQUEST_STOP", bodyJson(post)["kind"]!!.jsonPrimitive.content)
        assertEquals("androidclient-control:task-1:REQUEST_STOP:7:run-1:1", post.headers["Idempotency-Key"])
        assertTrue(routes.requestsTo("/api/v1/tasks/task-1/commands").none { bodyJson(it)["kind"]?.jsonPrimitive?.content == "STEER_RUN" })

        // Once STOPPING, the steer card hides input and stop retry stays unavailable while PENDING.
        val stoppedEval = SteerPlanner.evaluate(stopped)
        assertFalse(stoppedEval.visible)
        assertFalse(stoppedEval.inputAvailable)
        assertTrue(ControlPlanner.options(stopped).isEmpty())
        assertEquals(PresentationTone.PENDING, TaskPresentation.controlSummary(stopped)!!.tone)
    }

    @Test
    fun autoRefreshIsSuppressedWhileSteerRequestIsInFlight() = runBlocking {
        val routes = Routes()
        var latest: String? = null
        routes.taskList = {
            jsonResponse("""{"items":[${taskSummaryJson(taskId = "task-1", phase = "RUNNING", rev = "7")}],"nextCursor":"","hasMore":false}""")
        }
        routes.taskDetail = { id ->
            jsonResponse(taskDetailJson(taskId = id, phase = "RUNNING", rev = "7", currentRunId = "run-1", currentRunEpoch = "1", latestControlCommand = latest))
        }
        routes.command = {
            latest = steerCommandJson(status = "PENDING", instruction = "focus")
            jsonResponse(steerAcceptedJson(taskId = "task-1", commandId = "cmd-steer-1", phase = "RUNNING", taskRev = "7"), status = 202)
        }
        val gate = CompletableDeferred<Unit>()
        val entered = CompletableDeferred<Unit>()
        val delegate = routes.transport
        val transport = object : HttpTransport {
            override suspend fun send(request: HttpRequest): HttpResponse {
                if (request.method == "POST" && URI(request.url).path.endsWith("/commands")) {
                    entered.complete(Unit)
                    gate.await()
                }
                return delegate.send(request)
            }
        }
        val controller = ClientController(
            settingsStore = InMemoryClientSettingsStore(devConfiguration()),
            transportFactory = { transport },
            clock = { 1_700_000_000_000L },
        )
        controller.start()
        controller.selectTask("task-1")
        val task = assertNotNull(controller.state.value.taskDetail)

        var result: SteerResult? = null
        val job = launch { result = controller.requestSteer(task, "  focus  ") }
        entered.await()
        assertTrue(controller.state.value.steerInFlight)
        assertTrue(controller.state.value.isWriteInFlight)
        assertFalse(controller.autoRefreshTick(), "auto-refresh must be suppressed while a steer POST is in flight")
        gate.complete(Unit)
        job.join()

        val finished = controller.state.value
        assertFalse(finished.steerInFlight)
        assertTrue(result is SteerResult.Success, "steer should complete after the gate: $result")
        assertEquals("Steer queued", (result as SteerResult.Success).outcome.title)
        assertEquals("PENDING", assertNotNull(finished.taskDetail?.latestControlCommand).status)
    }

    @Test
    fun previewApprovalsStillDecideWithUnchangedPayloadAndMalformedPreviewDoesNotBlock() = runBlocking {
        for (preview in listOf(
            workspacePreviewJson(previewDigest = "sha256:" + "b".repeat(64)),
            "\"not-an-object\"",
            null,
        )) {
            val routes = Routes()
            var decided = false
            routes.taskList = {
                jsonResponse("""{"items":[${taskSummaryJson(taskId = "task-1", phase = "WAITING_DECISION", rev = "5")}],"nextCursor":"","hasMore":false}""")
            }
            routes.taskDetail = { id ->
                if (!decided) {
                    jsonResponse(
                        taskDetailJson(
                            taskId = id,
                            phase = "WAITING_DECISION",
                            rev = "5",
                            currentRunId = "run-1",
                            currentRunEpoch = "1",
                            approvals = listOf(
                                approvalJson(
                                    approvalId = "appr-p",
                                    taskRev = "5",
                                    preview = preview,
                                ),
                            ),
                        ),
                    )
                } else {
                    jsonResponse(
                        taskDetailJson(
                            taskId = id,
                            phase = "CORRECTING",
                            rev = "6",
                            currentRunId = "run-1",
                            currentRunEpoch = "1",
                        ),
                    )
                }
            }
            routes.decision = {
                decided = true
                jsonResponse("""{"decisionId":"dec-1","taskRev":"6","taskPhase":"CORRECTING","approvalId":"appr-p","choice":"CORRECT","commandId":"cmd-2"}""")
            }
            val (controller, _) = controllerFor(routes, devConfiguration())
            controller.start()
            controller.selectTask("task-1")
            val approval = assertNotNull(controller.state.value.taskDetail).approvals.single()
            val decoded = WorkspacePreviewParser.decode(approval)
            when {
                preview == null -> assertEquals(ApprovalPreview.Absent, decoded)
                preview.startsWith("\"") -> assertTrue(decoded is ApprovalPreview.Malformed)
                else -> assertTrue(decoded is ApprovalPreview.Available)
            }
            assertTrue(ApprovalPlanner.options(approval).map { it.choice } == listOf("CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"))
            val before = routes.transport.requests.size

            controller.decide(approval, "CORRECT", "android decision note")
            val state = controller.state.value
            assertEquals("Correction approved", state.decisionBanner?.title)
            assertNull(state.actionError)
            assertEquals("CORRECTING", assertNotNull(state.taskDetail).phase)

            val decisionPost = routes.requestsTo("/api/v1/approvals/appr-p/decisions").single { it.method == "POST" }
            val raw = decisionPost.body!!.decodeToString()
            assertFalse(raw.contains("preview"), "A3 decision payload must not include preview fields: $raw")
            assertFalse(raw.contains("boundFacts"), "A3 decision payload must not include boundFacts: $raw")
            val body = bodyJson(decisionPost)
            assertEquals(setOf("choice", "expectedTaskRev", "expectedApprovalRev", "boundDigest", "reason"), body.keys)
            assertEquals("CORRECT", body["choice"]!!.jsonPrimitive.content)
            assertEquals("5", body["expectedTaskRev"]!!.jsonPrimitive.content)
            assertEquals("2", body["expectedApprovalRev"]!!.jsonPrimitive.content)
            assertEquals("sha256:bound-digest", body["boundDigest"]!!.jsonPrimitive.content)
            assertEquals("android decision note", body["reason"]!!.jsonPrimitive.content)
            assertTrue(routes.transport.requests.size > before)
        }
    }
}

// MARK: - P6 takeover controller + handoff display

private class TakeoverHarness(
    var phase: String = "HOLDING",
    var rev: String = "5",
    var runId: String? = "run-1",
    var epoch: String? = "1",
    var goalVersion: String = "1",
    var approvals: List<String> = emptyList(),
    var latest: String? = null,
    var latestHandoff: String? = null,
    var latestTakeover: String? = null,
    var creator: String = "actor:U7",
    var nodes: String = """{"nodes":[]}""",
    var currentNodeId: String? = "N3",
) {
    val routes = Routes()
    var lastRequest: HttpRequest? = null
    var onTakeover: (HttpRequest) -> HttpResponse = { errorResponse(500, "UNSCRIPTED", "takeover not scripted") }

    init {
        routes.nodes = { jsonResponse(nodes) }
        routes.taskList = {
            jsonResponse(
                """{"items":[${taskSummaryJson(taskId = "task-1", creator = creator, phase = phase, rev = rev, goalVersion = goalVersion, currentRunId = runId)}],"nextCursor":"","hasMore":false}""",
            )
        }
        routes.taskDetail = { id ->
            jsonResponse(
                taskDetailJson(
                    taskId = id,
                    phase = phase,
                    rev = rev,
                    goalVersion = goalVersion,
                    currentRunId = runId,
                    currentRunEpoch = epoch,
                    currentRunNodeId = currentNodeId,
                    latestControlCommand = latest,
                    latestHandoff = latestHandoff,
                    latestTakeover = latestTakeover,
                    approvals = approvals,
                ),
            )
        }
        routes.takeover = { request ->
            lastRequest = request
            onTakeover(request)
        }
    }

    val takeoverPosts: List<HttpRequest> get() = routes.requestsTo("/api/v1/tasks/task-1/takeover")
    fun detailGets(): Int = routes.requestsTo("/api/v1/tasks/task-1").count { it.method == "GET" }
    fun listGets(): Int = routes.requestsTo("/api/v1/tasks").count { it.method == "GET" }

    fun scriptQueuedSuccess(
        acceptedJson: String = takeoverAcceptedJson(
            taskId = "task-1",
            fromRunId = "run-1",
            targetNodeId = "N3",
            commandId = "cmd-start-2",
            phase = "QUEUED",
            taskRev = "6",
            goalVersion = "1",
            reason = "operator takeover",
        ),
        newRev: String = "6",
        supersededApprovals: List<String> = emptyList(),
        queuedLatestTakeover: String? = null,
    ) {
        onTakeover = {
            phase = "QUEUED"
            rev = newRev
            runId = null
            epoch = null
            currentNodeId = null
            approvals = supersededApprovals
            latestHandoff = null
            latestTakeover = queuedLatestTakeover
            jsonResponse(acceptedJson, status = 202)
        }
    }
}

private fun takeoverBodyJson(request: HttpRequest) =
    Json.parseToJsonElement(request.body!!.decodeToString()).jsonObject

private fun supersededCorrectionApproval(taskRev: String = "6"): String = approvalJson(
    approvalId = "appr-1",
    taskId = "task-1",
    kind = "CORRECTION",
    state = "SUPERSEDED",
    approvalRev = "3",
    taskRev = taskRev,
    executable = false,
)

class TakeoverControllerTests {
    @Test
    fun takeoverSuccessQueuesNewRunRefreshesAndNeverClaimsCompletion() = runBlocking {
        val superseded = listOf(supersededCorrectionApproval())
        val harness = TakeoverHarness(
            phase = "HOLDING",
            rev = "5",
            goalVersion = "1",
            approvals = listOf(approvalJson(approvalId = "appr-1", taskId = "task-1", kind = "CORRECTION", taskRev = "5", executable = true)),
        )
        harness.scriptQueuedSuccess(supersededApprovals = superseded)
        val (controller, _) = controllerFor(harness.routes, devConfiguration())
        controller.start()
        controller.selectTask("task-1")
        val task = assertNotNull(controller.state.value.taskDetail)
        assertEquals("HOLDING", task.phase)
        assertTrue(TakeoverPlanner.evaluate(task).available)
        assertTrue(ApprovalPlanner.options(task.approvals.single()).map { it.choice }.containsAll(listOf("REPLAN", "REQUEST_REVISION")))
        assertTrue(GoalRevisionPlanner.canRevise(task))
        assertTrue(ControlPlanner.options(task).map { it.kind }.contains(ControlKind.REQUEST_REPLAN))

        val expectedKey = TakeoverPlanner.idempotencyKey(task, "operator takeover")
        val detailGetsBefore = harness.detailGets()
        val listGetsBefore = harness.listGets()
        val requestsBefore = harness.routes.transport.requests.size

        val result = controller.requestTakeover(task, "  operator takeover  ")
        assertTrue(result is TakeoverResult.Success, "takeover should queue: $result")
        val outcome = (result as TakeoverResult.Success).outcome
        assertNotNull(result.refreshedTask)
        assertEquals("Takeover queued", outcome.title)
        assertEquals(PresentationTone.PENDING, outcome.tone)
        assertEquals("QUEUED", outcome.phase)
        assertEquals("task-1", outcome.taskId)
        assertEquals("run-1", outcome.fromRunId)
        assertEquals("N3", outcome.targetNodeId)
        assertEquals("cmd-start-2", outcome.commandId)
        assertEquals("6", outcome.taskRev)
        assertEquals("1", outcome.goalVersion)
        assertEquals("operator takeover", outcome.reason)
        assertTrue(outcome.message.contains("task is QUEUED at rev 6"))
        assertTrue(outcome.message.contains("goal v1 unchanged"))
        assertTrue(outcome.message.contains("Awaiting new START_RUN on node N3"))
        assertTrue(outcome.message.contains("This is not complete"))
        assertTrue(outcome.message.contains("run handoff card appears after the node claims the new run"))
        assertFalse(outcome.message.contains("cancelled"))
        assertFalse(outcome.message.contains("approved"))
        assertFalse(outcome.message.contains("Takeover complete"))

        val state = controller.state.value
        assertEquals(outcome, state.takeoverBanner)
        assertEquals(outcome, state.takeoverQueued)
        assertNull(state.actionError)
        assertNull(state.controlBanner)
        assertNull(state.steerBanner)
        assertFalse(state.takeoverInFlight)
        assertFalse(state.isWriteInFlight)
        val refreshed = assertNotNull(state.taskDetail)
        assertEquals("QUEUED", refreshed.phase)
        assertEquals("6", refreshed.rev)
        assertEquals("1", refreshed.goalVersion)
        assertNull(refreshed.currentRunId)
        assertNull(refreshed.currentRunEpoch)
        assertNull(refreshed.latestControlCommand)
        assertNull(refreshed.latestHandoff)
        assertEquals(HandoffState.Absent, HandoffParser.decode(refreshed))
        assertEquals(1, refreshed.approvals.size)
        assertEquals("SUPERSEDED", refreshed.approvals.single().state)
        assertEquals("3", refreshed.approvals.single().approvalRev)
        assertTrue(refreshed.approvals.single().executable != true)
        assertEquals("QUEUED", state.tasks.single().phase)
        assertEquals("6", state.tasks.single().rev)

        // Request: POST /v1/tasks/{id}/takeover, exact same-node body, dev actor, deterministic key.
        val post = harness.takeoverPosts.single()
        assertEquals("POST", post.method)
        assertEquals("actor:U7", post.headers["X-Actor"])
        assertNull(post.headers["Cookie"])
        assertNull(post.headers["X-Node-Id"])
        assertNull(post.headers["X-Node-Token"])
        assertEquals(expectedKey, post.headers["Idempotency-Key"])
        val body = takeoverBodyJson(post)
        assertEquals(setOf("expectedTaskRev", "runId", "epoch", "reason"), body.keys)
        assertEquals("5", body["expectedTaskRev"]!!.jsonPrimitive.content)
        assertEquals("run-1", body["runId"]!!.jsonPrimitive.content)
        assertEquals("1", body["epoch"]!!.jsonPrimitive.content)
        assertEquals("operator takeover", body["reason"]!!.jsonPrimitive.content)
        assertFalse(post.body!!.decodeToString().contains("targetNodeId"))
        assertFalse(post.body!!.decodeToString().contains("instruction"))
        assertTrue(harness.routes.transport.requests.size > requestsBefore)
        assertTrue(harness.detailGets() > detailGetsBefore, "success must refresh task detail")
        assertTrue(harness.listGets() > listGetsBefore, "success must refresh task list")

        // Refreshed QUEUED task: card stays visible with queued wording, action disabled.
        val queuedEval = TakeoverPlanner.evaluate(refreshed, queued = state.takeoverQueued)
        assertTrue(queuedEval.visible)
        assertTrue(queuedEval.queuedPending)
        assertFalse(queuedEval.available)
        assertTrue(queuedEval.stateText!!.contains("Takeover queued — awaiting new START_RUN on node N3"))
        assertTrue(queuedEval.stateText!!.contains("This is not complete yet"))

        // A second attempt while queued is rejected locally without a POST.
        val second = controller.requestTakeover(refreshed, "retry")
        assertTrue(second is TakeoverResult.Failure)
        assertTrue((second as TakeoverResult.Failure).failure.message.contains("already queued"))
        assertEquals(1, harness.takeoverPosts.size)

        // Banner dismissal keeps the queued card state tracked until the new run appears.
        controller.dismissTakeoverBanner()
        assertNull(controller.state.value.takeoverBanner)
        assertEquals(outcome, controller.state.value.takeoverQueued)
    }

    @Test
    fun newRunAppearanceClearsQueuedTakeoverAndExposesHandoff() = runBlocking {
        val superseded = supersededCorrectionApproval(taskRev = "6")
        val harness = TakeoverHarness(
            phase = "HOLDING",
            rev = "5",
            approvals = listOf(approvalJson(approvalId = "appr-1", taskId = "task-1", kind = "CORRECTION", taskRev = "5", executable = true)),
        )
        harness.scriptQueuedSuccess(supersededApprovals = listOf(superseded))
        val (controller, _) = controllerFor(harness.routes, devConfiguration())
        controller.start()
        controller.selectTask("task-1")
        val task = assertNotNull(controller.state.value.taskDetail)
        val result = controller.requestTakeover(task, "operator takeover")
        assertTrue(result is TakeoverResult.Success)
        assertNotNull(controller.state.value.takeoverQueued)

        // The node claims the takeover START_RUN: run-2/epoch-2 + handoff from the closed run-1.
        val handoff = handoffJson(
            handoffId = "handoff-2",
            taskId = "task-1",
            fromRunId = "run-1",
            fromEpoch = "1",
            fromGoalVersion = "1",
            toRunId = "run-2",
            toEpoch = "2",
            toGoalVersion = "1",
            priorWorkspaceRev = "W0",
            assertions = """{"total":0,"PASS":0,"FAIL":0,"UNKNOWN":0,"pass":0,"fail":0,"unknown":0,"byStatus":{"PASS":0,"FAIL":0,"UNKNOWN":0},"missing":0,"missingAssertionIds":[]}""",
            priorApprovals = listOf(superseded),
            priorManifests = """{"count":1,"digests":["sha256:${"m".repeat(64)}"],"truncated":false}""",
            instructionRefs = """{"prior":"user-message:demo:instruction","new":"user-message:demo:instruction"}""",
            unresolvedEffects = emptyList(),
        )
        harness.phase = "RUNNING"
        harness.rev = "7"
        harness.runId = "run-2"
        harness.epoch = "2"
        harness.currentNodeId = "N3"
        harness.goalVersion = "1"
        harness.latestHandoff = handoff
        harness.approvals = listOf(superseded)
        controller.refreshDetail("task-1")

        val state = controller.state.value
        assertNull(state.takeoverQueued, "the new run clears the locally tracked queued takeover")
        assertNull(TakeoverPlanner.effectiveQueued(task, state.takeoverQueued))
        val refreshed = assertNotNull(state.taskDetail)
        assertEquals("RUNNING", refreshed.phase)
        assertEquals("7", refreshed.rev)
        assertEquals("run-2", refreshed.currentRunId)
        assertEquals("2", refreshed.currentRunEpoch)
        assertEquals("1", refreshed.goalVersion)
        assertEquals(1, refreshed.approvals.size)
        assertEquals("SUPERSEDED", refreshed.approvals.single().state)

        val decoded = HandoffParser.decode(refreshed)
        assertTrue(decoded is HandoffState.Available, "expected handoff after new run: $decoded")
        val view = (decoded as HandoffState.Available).handoff
        assertEquals("handoff-2", view.handoffId)
        assertEquals("run-1", view.fromRunId)
        assertEquals("run-2", view.toRunId)
        assertEquals("1", view.fromGoalVersion)
        assertEquals("1", view.toGoalVersion)
        assertEquals("W0", view.priorWorkspaceRev)
        assertEquals(1, view.priorApprovalCount)
        assertEquals("SUPERSEDED", view.priorApprovals.single().state)
        assertEquals(1, view.manifestCount)
        assertEquals(listOf("sha256:" + "m".repeat(64)), view.manifestDigests)
        assertEquals("user-message:demo:instruction", view.instructionRefs.prior)
        assertEquals("user-message:demo:instruction", view.instructionRefs.new)
        assertTrue(view.unresolvedEffects.isEmpty())
        assertTrue(view.warnings.isEmpty(), "unexpected handoff warnings: ${view.warnings}")
        assertFalse(view.truncated)
        assertEquals(listOf("run-1 → run-2", "approvals: 1", "manifests: 1"), HandoffParser.badges(view).map { it.text })

        // The takeover card is hidden again in the new RUNNING run; no queued state remains.
        val eval = TakeoverPlanner.evaluate(refreshed, queued = state.takeoverQueued)
        assertFalse(eval.visible)
        assertFalse(eval.queuedPending)
        assertFalse(eval.available)

        // The 202 banner is a notice that clears on dismissal; the handoff is now authoritative.
        assertEquals("Takeover queued", state.takeoverBanner?.title)
        controller.dismissTakeoverBanner()
        assertNull(controller.state.value.takeoverBanner)

        // If the new run returns to a safe phase, takeover is re-armed for the new run.
        harness.phase = "HOLDING"
        harness.rev = "8"
        controller.refreshDetail("task-1")
        val rearmed = assertNotNull(controller.state.value.taskDetail)
        val rearmedEval = TakeoverPlanner.evaluate(rearmed, queued = controller.state.value.takeoverQueued)
        assertTrue(rearmedEval.visible)
        assertTrue(rearmedEval.available)
        assertEquals("2", rearmedEval.epoch)
        assertEquals("run-2", rearmed.currentRunId)
    }

    @Test
    fun malformedHandoffAndTakeoverStatusDoNotBlockControls() = runBlocking {
        val harness = TakeoverHarness(
            phase = "HOLDING",
            rev = "5",
            latestHandoff = "\"not-an-object\"",
            latestTakeover = "42",
        )
        harness.scriptQueuedSuccess()
        val (controller, _) = controllerFor(harness.routes, devConfiguration())
        controller.start()
        controller.selectTask("task-1")
        val task = assertNotNull(controller.state.value.taskDetail)
        assertTrue(HandoffParser.decode(task) is HandoffState.Malformed)
        assertTrue(TakeoverRecordParser.decode(task) is TakeoverRecordState.Malformed)
        assertTrue(TakeoverPlanner.evaluate(task).available, "malformed handoff/status must not disable takeover")
        assertTrue(GoalRevisionPlanner.canRevise(task))
        assertTrue(ControlPlanner.options(task).isNotEmpty())

        val result = controller.requestTakeover(task, "operator takeover")
        assertTrue(result is TakeoverResult.Success, "takeover should still queue: $result")
        val refreshed = assertNotNull(controller.state.value.taskDetail)
        assertEquals("QUEUED", refreshed.phase)
        assertEquals(HandoffState.Absent, HandoffParser.decode(refreshed))
        assertEquals(TakeoverRecordState.Absent, TakeoverRecordParser.decode(refreshed))
    }

    @Test
    fun serverErrorMatrixRefreshesOnlyForStateAndConflictCodes() = runBlocking {
        data class Case(
            val status: Int,
            val code: String,
            val kind: ClientError.Kind,
            val refresh: Boolean,
            val fragment: String,
            val serverMessage: String = "server detail for $code",
        )
        val cases = listOf(
            Case(409, "INVALID_TASK_STATE", ClientError.Kind.CONFLICT, true, "cancel/stop before takeover", "active turn phase RUNNING: cancel/stop before takeover"),
            Case(409, "REV_CONFLICT", ClientError.Kind.CONFLICT, true, "REV_CONFLICT"),
            Case(409, "RUN_CONFLICT", ClientError.Kind.CONFLICT, true, "RUN_CONFLICT"),
            Case(412, "EPOCH_STALE", ClientError.Kind.PRECONDITION_FAILED, true, "EPOCH_STALE"),
            Case(409, "KEY_REUSED", ClientError.Kind.CONFLICT, true, "KEY_REUSED"),
            Case(409, "NO_ACTIVE_RUN", ClientError.Kind.CONFLICT, true, "NO_ACTIVE_RUN"),
            Case(409, "NO_NODE_TARGET", ClientError.Kind.CONFLICT, true, "NO_NODE_TARGET"),
            Case(403, "FORBIDDEN", ClientError.Kind.FORBIDDEN, false, "FORBIDDEN"),
            Case(403, "NODE_FORBIDDEN", ClientError.Kind.FORBIDDEN, false, "NODE_FORBIDDEN"),
            Case(409, "TARGET_NODE_UNAVAILABLE", ClientError.Kind.CONFLICT, true, "TARGET_NODE_UNAVAILABLE", "target node N4 is offline"),
            Case(500, "INTERNAL", ClientError.Kind.SERVER, false, "server detail for INTERNAL"),
        )
        for (case in cases) {
            val harness = TakeoverHarness(phase = "HOLDING", rev = "5")
            harness.onTakeover = { errorResponse(case.status, case.code, case.serverMessage) }
            val (controller, _) = controllerFor(harness.routes, devConfiguration())
            controller.start()
            controller.selectTask("task-1")
            val task = assertNotNull(controller.state.value.taskDetail)
            val detailBefore = harness.detailGets()
            val listBefore = harness.listGets()
            val nodesBefore = harness.routes.requestsTo("/api/v1/projects/P9/nodes").count { it.method == "GET" }

            val result = controller.requestTakeover(task, "operator takeover")
            assertTrue(result is TakeoverResult.Failure, "${case.code}: $result")
            val failure = (result as TakeoverResult.Failure).failure
            assertEquals("Takeover not queued", failure.title, case.code)
            assertEquals(case.code, failure.code, case.code)
            assertEquals(case.refresh, failure.shouldRefresh, case.code)
            assertTrue(failure.message.contains(case.fragment), "${case.code}: ${failure.message}")

            val state = controller.state.value
            assertNull(state.takeoverBanner, case.code)
            assertNull(state.takeoverQueued, case.code)
            assertFalse(state.takeoverInFlight, case.code)
            assertTakeoverActionError(state.actionError, case.code)
            assertTrue(state.actionError!!.message.contains(case.fragment), case.code)
            assertEquals(case.refresh, harness.detailGets() > detailBefore, "${case.code}: detail refresh")
            assertEquals(case.refresh, harness.listGets() > listBefore, "${case.code}: list refresh")
            val nodesAfter = harness.routes.requestsTo("/api/v1/projects/P9/nodes").count { it.method == "GET" }
            assertEquals(case.code == "TARGET_NODE_UNAVAILABLE", nodesAfter > nodesBefore, "${case.code}: nodes refresh")
            val unchanged = assertNotNull(state.taskDetail)
            assertEquals("HOLDING", unchanged.phase, "failed takeover must not optimistically change phase (${case.code})")
            assertEquals("5", unchanged.rev, case.code)
            // FORBIDDEN/NODE_FORBIDDEN leave the confirmation snapshot intact (no refresh) so the reason stays editable.
            if (!case.refresh) {
                assertFalse(failure.shouldRefresh)
            }
        }
    }

    private fun assertTakeoverActionError(error: com.agentconsistency.nodeclient.core.state.ActionError?, code: String) {
        assertNotNull(error, "$code should set actionError")
        assertEquals("Takeover not queued", error!!.title)
    }

    @Test
    fun localGatingRejectsBeforeNetworkAndLeavesTaskSnapshotIntact() = runBlocking {
        data class Case(
            val label: String,
            val harness: TakeoverHarness,
            val reason: String,
            val expectedCode: String?,
            val messageFragment: String,
        )
        fun harness(phase: String = "HOLDING", rev: String = "5", runId: String? = "run-1", epoch: String? = "1", latest: String? = null) =
            TakeoverHarness(phase = phase, rev = rev, runId = runId, epoch = epoch, latest = latest)

        val cases = listOf(
            Case("empty reason", harness(), "   ", null, "non-empty takeover reason"),
            Case("NUL reason", harness(), "ok\u0000bad", null, "NUL"),
            Case("overlong reason", harness(), "x".repeat(1001), null, "too long"),
            Case("active RUNNING", harness(phase = "RUNNING", rev = "3", epoch = "1"), "operator takeover", "INVALID_TASK_STATE", "cancel/stop before takeover"),
            Case("PREPARING", harness(phase = "PREPARING", rev = "2"), "operator takeover", "INVALID_TASK_STATE", "cancel/stop before takeover"),
            Case("QUEUED", harness(phase = "QUEUED", rev = "6", runId = null, epoch = null), "operator takeover", "INVALID_TASK_STATE", "HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE"),
            Case("no run", harness(runId = null, epoch = null), "operator takeover", "NO_ACTIVE_RUN", "no active run"),
            Case("pending steer", harness(latest = steerCommandJson(status = "PENDING", instruction = "focus")), "operator takeover", "CONTROL_IN_PROGRESS", "Steer active turn command"),
            Case("pending stop", harness(latest = controlCommandJson(status = "PENDING")), "operator takeover", "CONTROL_IN_PROGRESS", "Request stop command"),
        )
        for (case in cases) {
            val (controller, _) = controllerFor(case.harness.routes, devConfiguration())
            controller.start()
            controller.selectTask("task-1")
            val task = assertNotNull(controller.state.value.taskDetail)
            val requestsBefore = case.harness.routes.transport.requests.size
            val detailBefore = case.harness.detailGets()
            val listBefore = case.harness.listGets()

            val result = controller.requestTakeover(task, case.reason)
            assertTrue(result is TakeoverResult.Failure, "${case.label}: $result")
            val failure = (result as TakeoverResult.Failure).failure
            assertEquals("Takeover not queued", failure.title, case.label)
            assertEquals(case.expectedCode, failure.code, case.label)
            assertTrue(failure.message.contains(case.messageFragment), "${case.label}: ${failure.message}")
            assertFalse(failure.shouldRefresh, "${case.label}: local failures never refresh")
            assertEquals(requestsBefore, case.harness.routes.transport.requests.size, "${case.label}: no network")
            assertEquals(detailBefore, case.harness.detailGets(), case.label)
            assertEquals(listBefore, case.harness.listGets(), case.label)
            assertTrue(case.harness.takeoverPosts.isEmpty(), case.label)

            val state = controller.state.value
            assertNull(state.takeoverBanner, case.label)
            assertNull(state.takeoverQueued, case.label)
            assertNull(state.actionError, case.label)
            assertFalse(state.takeoverInFlight, case.label)
            assertEquals(task, state.taskDetail, "${case.label}: snapshot unchanged so the open confirmation/reason stays valid")
        }

        // Snapshot mismatch: a stale TaskDetail argument is rejected before network.
        val mismatchHarness = harness()
        val (mismatchController, _) = controllerFor(mismatchHarness.routes, devConfiguration())
        mismatchController.start()
        mismatchController.selectTask("task-1")
        val loaded = assertNotNull(mismatchController.state.value.taskDetail)
        val mismatch = mismatchController.requestTakeover(loaded.copy(taskId = "task-other"), "operator takeover")
        assertTrue(mismatch is TakeoverResult.Failure)
        assertTrue((mismatch as TakeoverResult.Failure).failure.message.contains("Load the task"))
        assertTrue(mismatchHarness.takeoverPosts.isEmpty())

        // Already-queued local tracking rejects even a safe-phase snapshot for the same task.
        val queuedHarness = harness()
        queuedHarness.scriptQueuedSuccess()
        val (queuedController, _) = controllerFor(queuedHarness.routes, devConfiguration())
        queuedController.start()
        queuedController.selectTask("task-1")
        val queuedTask = assertNotNull(queuedController.state.value.taskDetail)
        val first = queuedController.requestTakeover(queuedTask, "operator takeover")
        assertTrue(first is TakeoverResult.Success)
        val postsAfterFirst = queuedHarness.takeoverPosts.size
        val second = queuedController.requestTakeover(queuedTask, "operator takeover again")
        assertTrue(second is TakeoverResult.Failure)
        assertTrue((second as TakeoverResult.Failure).failure.message.contains("already queued"))
        assertEquals(postsAfterFirst, queuedHarness.takeoverPosts.size, "queued local state must not POST again")
        val refreshedQueued = assertNotNull(queuedController.state.value.taskDetail)
        val third = queuedController.requestTakeover(refreshedQueued, "operator takeover third")
        assertTrue(third is TakeoverResult.Failure)
        assertEquals(postsAfterFirst, queuedHarness.takeoverPosts.size)
    }

    @Test
    fun takeoverIsRejectedWhileAnotherWriteIsInFlightAndAutoRefreshIsSuppressedDuringTakeover() = runBlocking {
        // Part 1: an in-flight steer request rejects takeover locally.
        val harness = TakeoverHarness(phase = "RUNNING", rev = "7", runId = "run-1", epoch = "1")
        harness.onTakeover = { errorResponse(500, "UNSCRIPTED", "takeover must not be called") }
        var latest: String? = null
        harness.routes.command = {
            latest = steerCommandJson(status = "PENDING", instruction = "focus")
            jsonResponse(steerAcceptedJson(taskId = "task-1", commandId = "cmd-steer-1", phase = "RUNNING", taskRev = "7"), status = 202)
        }
        val steerGate = CompletableDeferred<Unit>()
        val steerEntered = CompletableDeferred<Unit>()
        val delegate = harness.routes.transport
        val gatedTransport = object : HttpTransport {
            override suspend fun send(request: HttpRequest): HttpResponse {
                if (request.method == "POST" && URI(request.url).path.endsWith("/commands")) {
                    steerEntered.complete(Unit)
                    steerGate.await()
                }
                return delegate.send(request)
            }
        }
        val controller = ClientController(
            settingsStore = InMemoryClientSettingsStore(devConfiguration()),
            transportFactory = { gatedTransport },
            clock = { 1_700_000_000_000L },
        )
        controller.start()
        controller.selectTask("task-1")
        val runningTask = assertNotNull(controller.state.value.taskDetail)
        var steerResult: SteerResult? = null
        val steerJob = launch { steerResult = controller.requestSteer(runningTask, "focus") }
        steerEntered.await()
        assertTrue(controller.state.value.steerInFlight)
        assertFalse(controller.autoRefreshTick(), "auto-refresh is suppressed while a steer POST is in flight")
        val rejected = controller.requestTakeover(runningTask, "operator takeover")
        assertTrue(rejected is TakeoverResult.Failure)
        assertTrue((rejected as TakeoverResult.Failure).failure.message.contains("Another task action is already in progress"))
        assertTrue(harness.takeoverPosts.isEmpty(), "takeover must not POST while another write is in flight")
        steerGate.complete(Unit)
        steerJob.join()
        assertTrue(steerResult is SteerResult.Success)

        // Part 2: auto-refresh is suppressed while the takeover POST is in flight.
        val takeoverHarness = TakeoverHarness(phase = "HOLDING", rev = "5")
        takeoverHarness.scriptQueuedSuccess()
        val takeoverGate = CompletableDeferred<Unit>()
        val takeoverEntered = CompletableDeferred<Unit>()
        val delegateTakeover = takeoverHarness.routes.transport
        val gatedTakeoverTransport = object : HttpTransport {
            override suspend fun send(request: HttpRequest): HttpResponse {
                if (request.method == "POST" && URI(request.url).path.endsWith("/takeover")) {
                    takeoverEntered.complete(Unit)
                    takeoverGate.await()
                }
                return delegateTakeover.send(request)
            }
        }
        val takeoverController = ClientController(
            settingsStore = InMemoryClientSettingsStore(devConfiguration()),
            transportFactory = { gatedTakeoverTransport },
            clock = { 1_700_000_000_000L },
        )
        takeoverController.start()
        takeoverController.selectTask("task-1")
        val holdingTask = assertNotNull(takeoverController.state.value.taskDetail)
        var takeoverResult: TakeoverResult? = null
        val takeoverJob = launch { takeoverResult = takeoverController.requestTakeover(holdingTask, "  operator takeover  ") }
        takeoverEntered.await()
        val inFlight = takeoverController.state.value
        assertTrue(inFlight.takeoverInFlight)
        assertTrue(inFlight.isWriteInFlight)
        assertFalse(takeoverController.autoRefreshTick(), "auto-refresh is suppressed while a takeover POST is in flight")
        takeoverGate.complete(Unit)
        takeoverJob.join()

        val finished = takeoverController.state.value
        assertFalse(finished.takeoverInFlight)
        assertFalse(finished.isWriteInFlight)
        assertTrue(takeoverResult is TakeoverResult.Success, "takeover should complete after the gate: $takeoverResult")
        assertEquals("Takeover queued", (takeoverResult as TakeoverResult.Success).outcome.title)
        assertEquals("QUEUED", assertNotNull(finished.taskDetail).phase)
        assertEquals("Takeover queued", assertNotNull(finished.takeoverBanner).title)
        assertEquals("Takeover queued", assertNotNull(finished.takeoverQueued).title)
    }

    @Test
    fun trustedModeTakeoverSendsSessionCookieOnly() = runBlocking {
        val harness = TakeoverHarness(phase = "HOLDING", rev = "5", creator = "user:u1")
        harness.scriptQueuedSuccess()
        harness.routes.identity = { request ->
            if (request.headers["Cookie"] == "oauth2_proxy=secret-cookie-value") {
                jsonResponse(trustedIdentityJson(actor = "user:u1", projects = listOf("P9")))
            } else {
                errorResponse(401, "UNAUTHENTICATED", "missing edge session")
            }
        }
        val (controller, _) = controllerFor(harness.routes, trustedConfiguration())
        controller.start()
        assertTrue(controller.state.value.needsSignIn)
        controller.completeLogin("oauth2_proxy=secret-cookie-value")
        assertTrue(controller.state.value.isSignedIn)
        controller.selectTask("task-1")
        val task = assertNotNull(controller.state.value.taskDetail)

        val result = controller.requestTakeover(task, "operator takeover")
        assertTrue(result is TakeoverResult.Success, "trusted takeover should queue: $result")
        val post = harness.takeoverPosts.single()
        assertEquals("oauth2_proxy=secret-cookie-value", post.headers["Cookie"])
        assertNull(post.headers["X-Actor"], "trusted mode never sends X-Actor")
        assertNull(post.headers["X-Node-Id"])
        assertNull(post.headers["X-Node-Token"])
        assertNotNull(post.headers["Idempotency-Key"])
        assertEquals("QUEUED", assertNotNull(controller.state.value.taskDetail).phase)
        assertTrue(harness.routes.transport.requests.all { it.headers["X-Actor"] == null })
    }
}

// MARK: - Cross-node P6 controller / target-picker progress

class CrossNodeTakeoverControllerTests {
    private val testNodes = nodesJson(
        listOf(
            nodeJson(nodeId = "N3", online = true, lastSeen = "2026-12-23T09:00:00Z"),
            nodeJson(nodeId = "N4", online = true, lastSeen = "2026-12-23T09:00:05Z"),
            nodeJson(nodeId = "N5", online = false, lastSeen = "2026-12-23T08:00:00Z"),
            nodeJson(nodeId = "N6", online = null, lastSeen = "2026-12-23T08:30:00Z"),
        ),
    )

    private fun exportPendingJson(
        exportCommandId: String? = "cmd-export-1",
    ): String = takeoverRecordJson(
        takeoverId = "takeover-1",
        taskId = "task-1",
        state = "EXPORT_PENDING",
        fromRunId = "run-1",
        fromEpoch = "1",
        fromGoalVersion = "1",
        sourceNodeId = "N3",
        targetNodeId = "N4",
        exportCommandId = exportCommandId,
        startCommandId = null,
        toRunId = null,
        bundleDigest = null,
        bundleSize = null,
        reason = "operator takeover",
    )

    private fun crossAcceptedJson(
        taskRev: String = "6",
        reason: String = "operator takeover",
    ): String = takeoverAcceptedJson(
        taskId = "task-1",
        fromRunId = "run-1",
        targetNodeId = "N4",
        commandId = "cmd-export-1",
        phase = "QUEUED",
        taskRev = taskRev,
        goalVersion = "1",
        reason = reason,
        takeoverId = "takeover-1",
        state = "EXPORT_PENDING",
    )

    @Test
    fun crossNodeTakeoverSendsTargetKeyAndTracksExportProgress() = runBlocking {
        val superseded = listOf(supersededCorrectionApproval())
        val harness = TakeoverHarness(
            phase = "HOLDING",
            rev = "5",
            approvals = listOf(approvalJson(approvalId = "appr-1", taskId = "task-1", kind = "CORRECTION", taskRev = "5", executable = true)),
            nodes = testNodes,
        )
        harness.scriptQueuedSuccess(
            acceptedJson = crossAcceptedJson(),
            supersededApprovals = superseded,
            queuedLatestTakeover = exportPendingJson(),
        )
        val (controller, _) = controllerFor(harness.routes, devConfiguration())
        controller.start()
        controller.loadNodes("P9")
        assertEquals("P9", controller.state.value.nodesProjectId)
        assertEquals(listOf("N3", "N4", "N5", "N6"), controller.state.value.nodes.map { it.nodeId })
        assertEquals(true, controller.state.value.nodes[0].online)
        assertEquals(true, controller.state.value.nodes[1].online)
        assertEquals(false, controller.state.value.nodes[2].online)
        assertNull(controller.state.value.nodes[3].online)
        controller.selectTask("task-1")
        val task = assertNotNull(controller.state.value.taskDetail)

        val picker = TakeoverTargetPicker.build(
            task = task,
            nodes = controller.state.value.nodes,
            loading = false,
            error = null,
            requestedTarget = "N4",
            queued = null,
            safePhase = true,
        )
        assertEquals("N3", picker.sourceNodeId)
        assertEquals("N4", picker.selectedTargetNodeId)
        assertEquals(listOf("", "N4", "N5", "N6"), picker.options.map { it.nodeId })
        assertFalse(picker.options.first { it.nodeId == "N5" }.enabled)
        assertTrue(picker.infoText.contains("Cross-node takeover selected: source node N3 exports the workspace as a bundle"))

        val sameKey = TakeoverPlanner.idempotencyKey(task, "operator takeover")
        val expectedKey = TakeoverPlanner.idempotencyKey(task, "operator takeover", "N4")
        assertTrue(expectedKey != sameKey)
        val detailBefore = harness.detailGets()
        val listBefore = harness.listGets()

        val result = controller.requestTakeover(task, "  operator takeover  ", "N4")
        assertTrue(result is TakeoverResult.Success, "cross-node takeover should queue: $result")
        val outcome = (result as TakeoverResult.Success).outcome
        assertTrue(outcome.crossNode)
        assertEquals("takeover-1", outcome.takeoverId)
        assertEquals("EXPORT_PENDING", outcome.state)
        assertEquals("N3", outcome.sourceNodeId)
        assertEquals("N4", outcome.targetNodeId)
        assertEquals("cmd-export-1", outcome.commandId)
        assertEquals("cmd-export-1", outcome.exportCommandId)
        assertEquals("QUEUED", outcome.phase)
        assertEquals("6", outcome.taskRev)
        assertEquals("1", outcome.goalVersion)
        assertEquals(PresentationTone.PENDING, outcome.tone)
        assertTrue(outcome.message.contains("Cross-node takeover takeover-1 is EXPORT_PENDING"))
        assertTrue(outcome.message.contains("source node N3"))
        assertTrue(outcome.message.contains("target node N4"))
        assertTrue(outcome.message.contains("This is not complete yet"))
        assertTrue(outcome.message.contains("awaiting workspace export/relay and the target node's new START_RUN"))
        assertFalse(outcome.message.contains("cancelled"))
        assertFalse(outcome.message.contains("approved"))
        assertFalse(outcome.message.contains("Takeover complete"))

        val state = controller.state.value
        assertEquals(outcome, state.takeoverBanner)
        assertNull(state.takeoverQueued, "Q1 latestTakeover progress supersedes the local 202 tracking")
        assertNull(state.actionError)
        assertFalse(state.takeoverInFlight)
        assertFalse(state.isWriteInFlight)
        val refreshed = assertNotNull(state.taskDetail)
        assertEquals("QUEUED", refreshed.phase)
        assertEquals("6", refreshed.rev)
        assertEquals("1", refreshed.goalVersion)
        assertNull(refreshed.currentRunId)
        assertNull(refreshed.currentRunEpoch)
        assertNull(refreshed.currentRunNodeId)
        assertEquals(HandoffState.Absent, HandoffParser.decode(refreshed))
        assertEquals("SUPERSEDED", refreshed.approvals.single().state)
        assertEquals("QUEUED", state.tasks.single().phase)
        assertTrue(harness.detailGets() > detailBefore)
        assertTrue(harness.listGets() > listBefore)

        // Request: exact cross-node body + deterministic target-bearing key; user endpoint only.
        val post = harness.takeoverPosts.single()
        assertEquals("POST", post.method)
        assertEquals("actor:U7", post.headers["X-Actor"])
        assertNull(post.headers["Cookie"])
        assertNull(post.headers["X-Node-Id"])
        assertNull(post.headers["X-Node-Token"])
        assertEquals(expectedKey, post.headers["Idempotency-Key"])
        val body = takeoverBodyJson(post)
        assertEquals(setOf("expectedTaskRev", "runId", "epoch", "reason", "targetNodeId"), body.keys)
        assertEquals("5", body["expectedTaskRev"]!!.jsonPrimitive.content)
        assertEquals("run-1", body["runId"]!!.jsonPrimitive.content)
        assertEquals("1", body["epoch"]!!.jsonPrimitive.content)
        assertEquals("operator takeover", body["reason"]!!.jsonPrimitive.content)
        assertEquals("N4", body["targetNodeId"]!!.jsonPrimitive.content)

        // Q1 progress is authoritative: EXPORT_PENDING is visible, in progress and not complete.
        val recordState = TakeoverRecordParser.decode(refreshed)
        assertTrue(recordState is TakeoverRecordState.Available)
        val record = (recordState as TakeoverRecordState.Available).record
        assertEquals("EXPORT_PENDING", record.state)
        assertEquals("takeover-1", record.takeoverId)
        assertEquals("N3", record.sourceNodeId)
        assertEquals("N4", record.targetNodeId)
        assertEquals("cmd-export-1", record.exportCommandId)
        assertEquals("—", record.startCommandId)
        assertEquals("—", record.toRunId)
        assertEquals("—", record.bundleDigest)
        assertEquals("—", record.bundleSize)
        val eval = TakeoverPlanner.evaluate(refreshed)
        assertTrue(eval.visible)
        assertTrue(eval.hasLatestTakeover)
        assertTrue(eval.takeoverInProgress)
        assertFalse(eval.safePhase)
        assertFalse(eval.available)
        assertEquals("EXPORT_PENDING", eval.latestTakeoverState)
        assertTrue(eval.stateText!!.contains("Takeover in progress (EXPORT_PENDING) — exporting workspace from node N3 to node N4; task is QUEUED."))
        assertTrue(eval.stateText!!.contains("This is not complete yet; the run handoff card appears after the target node claims the new run."))

        // A second attempt while EXPORT_PENDING is rejected locally without a POST.
        val repeat = controller.requestTakeover(refreshed, "again", "N4")
        assertTrue(repeat is TakeoverResult.Failure)
        assertTrue((repeat as TakeoverResult.Failure).failure.message.contains("already in progress"))
        assertEquals(1, harness.takeoverPosts.size)
    }

    @Test
    fun crossNodeProgressReadyClaimedHandoffAndHistoricalSafety() = runBlocking {
        val superseded = supersededCorrectionApproval()
        val harness = TakeoverHarness(
            phase = "HOLDING",
            rev = "5",
            approvals = listOf(approvalJson(approvalId = "appr-1", taskId = "task-1", kind = "CORRECTION", taskRev = "5", executable = true)),
            nodes = testNodes,
        )
        harness.scriptQueuedSuccess(
            acceptedJson = crossAcceptedJson(),
            supersededApprovals = listOf(superseded),
            queuedLatestTakeover = exportPendingJson(),
        )
        val (controller, _) = controllerFor(harness.routes, devConfiguration())
        controller.start()
        controller.loadNodes("P9")
        controller.selectTask("task-1")
        val task = assertNotNull(controller.state.value.taskDetail)
        assertTrue(controller.requestTakeover(task, "operator takeover", "N4") is TakeoverResult.Success)

        // READY: bundle uploaded + target START_RUN queued; task still QUEUED; banner retires.
        harness.latestTakeover = takeoverRecordJson(
            takeoverId = "takeover-1",
            taskId = "task-1",
            state = "READY",
            fromRunId = "run-1",
            fromEpoch = "1",
            fromGoalVersion = "1",
            sourceNodeId = "N3",
            targetNodeId = "N4",
            exportCommandId = "cmd-export-1",
            startCommandId = "cmd-start-2",
            toRunId = null,
            bundleDigest = "sha256:" + "d".repeat(64),
            bundleSize = 4096,
            reason = "operator takeover",
        )
        controller.refreshDetail("task-1")
        var state = controller.state.value
        assertNull(state.takeoverBanner, "READY progress retires the stale queued banner")
        assertNull(state.takeoverQueued)
        var detail = assertNotNull(state.taskDetail)
        assertEquals("QUEUED", detail.phase)
        var eval = TakeoverPlanner.evaluate(detail)
        assertTrue(eval.visible)
        assertTrue(eval.takeoverInProgress)
        assertFalse(eval.available)
        assertEquals("READY", eval.latestTakeoverState)
        assertTrue(eval.stateText!!.contains("Takeover in progress (READY) — workspace bundle ready and awaiting target node N4 to claim the new START_RUN."))
        assertTrue(eval.stateText!!.contains("Task is QUEUED; this is not complete yet; the run handoff card appears after the new run starts."))
        val readyRecord = (TakeoverRecordParser.decode(detail) as TakeoverRecordState.Available).record
        assertEquals("READY", readyRecord.state)
        assertEquals("cmd-start-2", readyRecord.startCommandId)
        assertEquals("sha256:" + "d".repeat(64), readyRecord.bundleDigest)
        assertEquals("4096", readyRecord.bundleSize)
        assertTrue(TakeoverRecordParser.stateDetail(readyRecord, "QUEUED").contains("size 4096 bytes"))
        assertFalse(TakeoverRecordParser.stateDetail(readyRecord, "QUEUED").contains("workspace bundle did not complete"))

        // CLAIMED: target claimed run-2; task RUNNING on target node; handoff from closed run appears.
        val handoff = handoffJson(
            handoffId = "handoff-1",
            fromRunId = "run-1",
            fromEpoch = "1",
            fromGoalVersion = "1",
            toRunId = "run-2",
            toEpoch = "2",
            toGoalVersion = "1",
            priorApprovals = listOf(superseded),
            priorManifests = """{"count":1,"digests":["sha256:${"m".repeat(64)}"],"truncated":false}""",
            instructionRefs = """{"prior":"user-message:demo:instruction","new":"user-message:demo:instruction"}""",
        )
        harness.phase = "RUNNING"
        harness.rev = "8"
        harness.runId = "run-2"
        harness.epoch = "2"
        harness.currentNodeId = "N4"
        harness.latestHandoff = handoff
        harness.latestTakeover = takeoverRecordJson(
            takeoverId = "takeover-1",
            taskId = "task-1",
            state = "CLAIMED",
            fromRunId = "run-1",
            fromEpoch = "1",
            fromGoalVersion = "1",
            sourceNodeId = "N3",
            targetNodeId = "N4",
            exportCommandId = "cmd-export-1",
            startCommandId = "cmd-start-2",
            toRunId = "run-2",
            bundleDigest = "sha256:" + "d".repeat(64),
            bundleSize = 4096,
            reason = "operator takeover",
        )
        controller.refreshDetail("task-1")
        state = controller.state.value
        assertNull(state.takeoverBanner)
        assertNull(state.takeoverQueued)
        detail = assertNotNull(state.taskDetail)
        assertEquals("RUNNING", detail.phase)
        assertEquals("8", detail.rev)
        assertEquals("run-2", detail.currentRunId)
        assertEquals("2", detail.currentRunEpoch)
        assertEquals("N4", detail.currentRunNodeId)
        val handoffState = HandoffParser.decode(detail)
        assertTrue(handoffState is HandoffState.Available)
        val handoffView = (handoffState as HandoffState.Available).handoff
        assertEquals("run-1", handoffView.fromRunId)
        assertEquals("run-2", handoffView.toRunId)
        assertEquals("SUPERSEDED", handoffView.priorApprovals.single().state)
        assertEquals(listOf("sha256:" + "m".repeat(64)), handoffView.manifestDigests)
        eval = TakeoverPlanner.evaluate(detail)
        assertTrue(eval.visible, "latestTakeover keeps the card visible as history")
        assertTrue(eval.hasLatestTakeover)
        assertFalse(eval.takeoverInProgress)
        assertFalse(eval.available)
        assertEquals("CLAIMED", eval.latestTakeoverState)
        assertTrue(eval.stateText!!.contains("Latest takeover CLAIMED by target node N4 — new run run-2 is RUNNING."))
        assertTrue(eval.stateText!!.contains("This is takeover progress, not task completion or approval; see the handoff card."))
        val claimedRecord = (TakeoverRecordParser.decode(detail) as TakeoverRecordState.Available).record
        assertEquals("CLAIMED", claimedRecord.state)
        assertEquals("run-2", claimedRecord.toRunId)
        assertEquals("N4", claimedRecord.targetNodeId)
        assertTrue(TakeoverRecordParser.stateDetail(claimedRecord, "RUNNING").contains("claimed new run run-2"))
        assertTrue(TakeoverRecordParser.stateDetail(claimedRecord, "RUNNING").contains("not task completion or approval"))

        // Historical CLAIMED does not block a new takeover once the new run is safe again.
        harness.phase = "HOLDING"
        harness.rev = "9"
        controller.refreshDetail("task-1")
        detail = assertNotNull(controller.state.value.taskDetail)
        eval = TakeoverPlanner.evaluate(detail)
        assertTrue(eval.visible)
        assertTrue(eval.available)
        assertFalse(eval.takeoverInProgress)
        assertEquals("CLAIMED", eval.latestTakeoverState)
        assertTrue(eval.stateText!!.contains("Active phase HOLDING — same-node takeover is available."))
        assertTrue(eval.stateText!!.contains("Choose an online target node for cross-node bundle relay, or keep the same-node fork."))
        // The handoff remains current-run-only and visible after the refresh.
        assertTrue(HandoffParser.decode(detail) is HandoffState.Available)
    }

    @Test
    fun crossNodeFailedBlockedClearsBannersAndShowsFailClosedProgress() = runBlocking {
        val harness = TakeoverHarness(
            phase = "HOLDING",
            rev = "5",
            nodes = testNodes,
        )
        harness.scriptQueuedSuccess(
            acceptedJson = crossAcceptedJson(),
            queuedLatestTakeover = exportPendingJson(),
        )
        val (controller, _) = controllerFor(harness.routes, devConfiguration())
        controller.start()
        controller.loadNodes("P9")
        controller.selectTask("task-1")
        val task = assertNotNull(controller.state.value.taskDetail)
        assertTrue(controller.requestTakeover(task, "operator takeover", "N4") is TakeoverResult.Success)
        assertEquals("Takeover queued", assertNotNull(controller.state.value.takeoverBanner).title)

        // Export receipt REJECTED → takeover FAILED + task BLOCKED fail-closed.
        harness.phase = "BLOCKED"
        harness.rev = "7"
        harness.runId = null
        harness.epoch = null
        harness.currentNodeId = null
        harness.latestHandoff = null
        harness.latestTakeover = takeoverRecordJson(
            takeoverId = "takeover-1",
            taskId = "task-1",
            state = "FAILED",
            fromRunId = "run-1",
            fromEpoch = "1",
            fromGoalVersion = "1",
            sourceNodeId = "N3",
            targetNodeId = "N4",
            exportCommandId = "cmd-export-1",
            startCommandId = null,
            toRunId = null,
            bundleDigest = null,
            bundleSize = null,
            error = "EXPORT_WORKSPACE receipt REJECTED: export unsupported",
            reason = "operator takeover",
        )
        controller.refreshDetail("task-1")
        val state = controller.state.value
        assertNull(state.takeoverBanner, "FAILED progress clears the stale queued banner")
        assertNull(state.takeoverQueued)
        assertNull(state.actionError, "refresh-driven failure is shown in the read-only progress card")
        val refreshed = assertNotNull(state.taskDetail)
        assertEquals("BLOCKED", refreshed.phase)
        assertEquals("7", refreshed.rev)
        assertNull(refreshed.currentRunId)
        assertNull(refreshed.currentRunEpoch)
        assertNull(refreshed.currentRunNodeId)
        assertEquals(HandoffState.Absent, HandoffParser.decode(refreshed))
        val eval = TakeoverPlanner.evaluate(refreshed)
        assertTrue(eval.visible, "FAILED progress remains visible on the BLOCKED task")
        assertTrue(eval.hasLatestTakeover)
        assertFalse(eval.takeoverInProgress)
        assertTrue(eval.latestTakeoverMalformed.not())
        assertFalse(eval.available)
        assertFalse(eval.safePhase)
        assertEquals("FAILED", eval.latestTakeoverState)
        assertEquals(PresentationTone.ERROR, eval.stateTone)
        assertEquals("Latest takeover FAILED — task is BLOCKED (BLOCKED, fail-closed); action is unavailable. See failure details below.", eval.stateText)
        val record = (TakeoverRecordParser.decode(refreshed) as TakeoverRecordState.Available).record
        assertEquals("FAILED", record.state)
        assertEquals("EXPORT_WORKSPACE receipt REJECTED: export unsupported", record.error)
        assertEquals("—", record.startCommandId)
        assertEquals("—", record.toRunId)
        val progressText = TakeoverRecordParser.stateDetail(record, "BLOCKED")
        assertTrue(progressText.contains("EXPORT_WORKSPACE receipt REJECTED: export unsupported"))
        assertTrue(progressText.contains("(BLOCKED, fail-closed)"))
        assertTrue(progressText.contains("no new run was started and the workspace bundle relay did not complete"))
        assertFalse(progressText.contains("Takeover complete"))

        // Retrying from BLOCKED is rejected locally without a POST.
        val retry = controller.requestTakeover(refreshed, "retry after failure")
        assertTrue(retry is TakeoverResult.Failure)
        assertEquals("INVALID_TASK_STATE", (retry as TakeoverResult.Failure).failure.code)
        assertEquals(1, harness.takeoverPosts.size)
    }

    @Test
    fun crossNodeTargetUnavailableRefreshesTaskListNodesAndLocalOfflineRejected() = runBlocking {
        val harness = TakeoverHarness(phase = "HOLDING", rev = "5", nodes = testNodes)
        val (controller, _) = controllerFor(harness.routes, devConfiguration())
        controller.start()
        controller.loadNodes("P9")
        controller.selectTask("task-1")
        val task = assertNotNull(controller.state.value.taskDetail)

        // Known-offline target: rejected locally before any network call or refresh.
        val offline = controller.requestTakeover(task, "operator takeover", "N5")
        assertTrue(offline is TakeoverResult.Failure, "offline target should be rejected locally: $offline")
        val offlineFailure = (offline as TakeoverResult.Failure).failure
        assertEquals("TARGET_NODE_UNAVAILABLE", offlineFailure.code)
        assertTrue(offlineFailure.message.contains("offline"))
        assertTrue(offlineFailure.message.contains("online target node in the same project or same-node takeover"))
        assertFalse(offlineFailure.shouldRefresh)
        assertTrue(harness.takeoverPosts.isEmpty())
        assertNull(controller.state.value.actionError)
        assertNull(controller.state.value.takeoverBanner)
        assertNull(controller.state.value.takeoverQueued)
        assertEquals(task, controller.state.value.taskDetail)

        // Unknown-online target (N6 online=null) is sent best-effort; server says unavailable.
        harness.onTakeover = { errorResponse(409, "TARGET_NODE_UNAVAILABLE", "target node is unavailable for this project") }
        val detailBefore = harness.detailGets()
        val listBefore = harness.listGets()
        val nodesBefore = harness.routes.requestsTo("/api/v1/projects/P9/nodes").count { it.method == "GET" }
        val serverFailureResult = controller.requestTakeover(task, "operator takeover", "N6")
        assertTrue(serverFailureResult is TakeoverResult.Failure)
        val serverFailure = (serverFailureResult as TakeoverResult.Failure).failure
        assertEquals("TARGET_NODE_UNAVAILABLE", serverFailure.code)
        assertTrue(serverFailure.shouldRefresh)
        assertTrue(serverFailure.message.contains("Choose an online target node in the same project or same-node takeover"))
        assertTrue(serverFailure.message.contains("The task and node list have been refreshed; reopen takeover and retry."))
        val post = harness.takeoverPosts.single()
        assertEquals("N6", takeoverBodyJson(post)["targetNodeId"]!!.jsonPrimitive.content)
        assertTrue(harness.detailGets() > detailBefore, "target error refreshes task detail")
        assertTrue(harness.listGets() > listBefore, "target error refreshes task list")
        val nodesAfter = harness.routes.requestsTo("/api/v1/projects/P9/nodes").count { it.method == "GET" }
        assertTrue(nodesAfter > nodesBefore, "target error refreshes project nodes")
        val state = controller.state.value
        assertNotNull(state.actionError)
        assertEquals("Takeover not queued", state.actionError!!.title)
        assertTrue(state.actionError!!.message.contains("TARGET_NODE_UNAVAILABLE"))
        assertNull(state.takeoverBanner)
        assertNull(state.takeoverQueued)
        val unchanged = assertNotNull(state.taskDetail)
        assertEquals("HOLDING", unchanged.phase)
        assertEquals("5", unchanged.rev)

        // A target equal to the current run node is normalized to same-node (no targetNodeId in body/key).
        harness.scriptQueuedSuccess()
        val sameResult = controller.requestTakeover(unchanged, "operator takeover", "N3")
        assertTrue(sameResult is TakeoverResult.Success, "same-node target should queue: $sameResult")
        val sameOutcome = (sameResult as TakeoverResult.Success).outcome
        assertFalse(sameOutcome.crossNode)
        assertNull(sameOutcome.takeoverId)
        assertEquals("N3", sameOutcome.sourceNodeId)
        val samePost = harness.takeoverPosts.last()
        assertEquals(
            setOf("expectedTaskRev", "runId", "epoch", "reason"),
            takeoverBodyJson(samePost).keys,
        )
        assertEquals(
            TakeoverPlanner.idempotencyKey(unchanged, "operator takeover"),
            samePost.headers["Idempotency-Key"],
        )
        val refreshed = assertNotNull(controller.state.value.taskDetail)
        assertEquals("QUEUED", refreshed.phase)
        assertEquals(sameOutcome, controller.state.value.takeoverQueued)
        assertEquals(sameOutcome, controller.state.value.takeoverBanner)
    }

    @Test
    fun nodesLoadPerProjectWithOnlineFlagsAndErrors() = runBlocking {
        val harness = TakeoverHarness(nodes = testNodes)
        val (controller, _) = controllerFor(harness.routes, devConfiguration())
        controller.start()
        controller.loadNodes("P9")
        var state = controller.state.value
        assertEquals("P9", state.nodesProjectId)
        assertEquals(listOf("N3", "N4", "N5", "N6"), state.nodes.map { it.nodeId })
        assertEquals(listOf(true, true, false, null), state.nodes.map { it.online })
        assertEquals("2026-12-23T09:00:05Z", state.nodes[1].lastSeen)
        assertNull(state.nodesError)
        assertFalse(state.isLoadingNodes)
        assertNotNull(state.nodesUpdatedAt)
        val firstGet = harness.routes.requestsTo("/api/v1/projects/P9/nodes").single { it.method == "GET" }
        assertEquals("actor:U7", firstGet.headers["X-Actor"])
        assertNull(firstGet.headers["X-Node-Id"])
        assertNull(firstGet.headers["X-Node-Token"])

        // Loading another project uses that project path and clears the stale list first.
        controller.loadNodes("P8")
        state = controller.state.value
        assertEquals("P8", state.nodesProjectId)
        assertEquals(1, harness.routes.requestsTo("/api/v1/projects/P8/nodes").count { it.method == "GET" })

        // Fetch error: nodes cleared, error recorded for the project, UI keeps same-node usable.
        harness.routes.nodes = { errorResponse(503, "UNAVAILABLE", "nodes directory down") }
        controller.loadNodes("P9")
        state = controller.state.value
        assertEquals("P9", state.nodesProjectId)
        assertTrue(state.nodes.isEmpty())
        assertNotNull(state.nodesError)
        assertTrue(state.nodesError!!.contains("503"))
        assertTrue(state.nodesError!!.contains("nodes directory down"))
        assertFalse(state.isLoadingNodes)
        assertNotNull(state.nodesUpdatedAt)

        // Refresh succeeds again and clears the error.
        harness.routes.nodes = { jsonResponse(testNodes) }
        controller.loadNodes("P9")
        state = controller.state.value
        assertEquals("P9", state.nodesProjectId)
        assertEquals(4, state.nodes.size)
        assertNull(state.nodesError)

        controller.clearNodes()
        state = controller.state.value
        assertTrue(state.nodes.isEmpty())
        assertNull(state.nodesError)
        assertNull(state.nodesProjectId)
        assertNull(state.nodesUpdatedAt)
    }
}
