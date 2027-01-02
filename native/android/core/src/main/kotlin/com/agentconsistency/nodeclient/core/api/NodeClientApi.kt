package com.agentconsistency.nodeclient.core.api

import com.agentconsistency.nodeclient.core.config.BaseUrl
import com.agentconsistency.nodeclient.core.config.IdentityMode
import com.agentconsistency.nodeclient.core.config.ResolvedClientConfiguration
import com.agentconsistency.nodeclient.core.logic.ProjectTaskTools
import com.agentconsistency.nodeclient.core.logic.TaskCreateDraft
import com.agentconsistency.nodeclient.core.logic.TaskCreatePlanner
import com.agentconsistency.nodeclient.core.models.Approval
import com.agentconsistency.nodeclient.core.models.ApprovalDecisionRequest
import com.agentconsistency.nodeclient.core.models.ApprovalDecisionResponse
import com.agentconsistency.nodeclient.core.models.ContextManifestPage
import com.agentconsistency.nodeclient.core.models.GoalRevisionAccepted
import com.agentconsistency.nodeclient.core.models.GoalRevisionRequest
import com.agentconsistency.nodeclient.core.models.GoalValidator
import com.agentconsistency.nodeclient.core.models.HealthResponse
import com.agentconsistency.nodeclient.core.models.NodeDirectoryPage
import com.agentconsistency.nodeclient.core.models.NodeInfo
import com.agentconsistency.nodeclient.core.models.ProjectListResponse
import com.agentconsistency.nodeclient.core.models.ProjectSummary
import com.agentconsistency.nodeclient.core.models.TaskAccepted
import com.agentconsistency.nodeclient.core.models.TaskCommandAccepted
import com.agentconsistency.nodeclient.core.models.TakeoverAccepted
import com.agentconsistency.nodeclient.core.models.TakeoverRequest
import com.agentconsistency.nodeclient.core.models.TaskCommandRequest
import com.agentconsistency.nodeclient.core.models.TaskCreateRequest
import com.agentconsistency.nodeclient.core.models.TaskDetail
import com.agentconsistency.nodeclient.core.models.TaskListPage
import com.agentconsistency.nodeclient.core.session.ClientIdentity
import com.agentconsistency.nodeclient.core.session.IdentityInfo
import kotlinx.coroutines.CancellationException
import kotlinx.serialization.SerializationException
import kotlinx.serialization.decodeFromString
import kotlinx.serialization.encodeToString

/**
 * HTTP client for the native user client.
 *
 * Talks only to the browser-facing web client/edge origin:
 * - `GET /identity` (dev identity document or trusted-mode web login check)
 * - `GET /api/v1/health`
 * - `GET /api/v1/projects` (accessible project registry; coordinator-filtered by identity/claims)
 * - `GET /api/v1/projects/{projectId}/nodes`
 * - `GET/POST /api/v1/tasks`, `GET /api/v1/tasks/{taskId}`
 * - `GET /api/v1/approvals/{approvalId}`, `POST /api/v1/approvals/{approvalId}/decisions`
 * - `POST /api/v1/tasks/{taskId}/commands` (P4 control commands incl. soft STEER_RUN)
 * - `POST /api/v1/tasks/{taskId}/goals` (P3 goal revision)
 * - `GET /api/v1/tasks/{taskId}/context-manifests` (Q6 audit summaries)
 *
 * P3/P4 are user endpoints: they use the app identity (dev `X-Actor` or
 * trusted `Cookie`) and never send `X-Node-Id` or `X-Node-Token`.
 *
 * In dev mode requests carry `X-Actor`; in trusted mode they carry the
 * oauth2-proxy session `Cookie` header and never `X-Actor`. The client never
 * logs request headers or cookies and never talks directly to the coordinator
 * (which is not exposed at the edge).
 */
class NodeClientApi(
    val configuration: ResolvedClientConfiguration,
    val identity: ClientIdentity,
    private val transport: HttpTransport = LiveHttpTransport(),
) {
    // MARK: - Identity / health / nodes

    suspend fun fetchIdentity(): IdentityInfo {
        val validated = validatedIdentity()
        val request = makeRequest(method = "GET", url = configuration.identityUrl, identity = validated)
        return perform(request)
    }

    suspend fun fetchHealth(): HealthResponse {
        val validated = validatedIdentity()
        val request = makeRequest(
            method = "GET",
            url = configuration.baseUrl.apiUrl("/v1/health"),
            identity = validated,
        )
        return perform(request)
    }

    suspend fun fetchNodes(projectID: String? = null): List<NodeInfo> = fetchNodes(projectID, emptyList())

    private suspend fun fetchNodes(projectID: String?, query: List<Pair<String, String>>): List<NodeInfo> {
        val validated = validatedIdentity()
        val project = resolvedProjectId(projectID)
        val encoded = BaseUrl.encodePathSegment(project)
        val request = makeRequest(
            method = "GET",
            url = configuration.baseUrl.apiUrl("/v1/projects/$encoded/nodes", query),
            identity = validated,
        )
        val page: NodeDirectoryPage = perform(request)
        return page.nodes
    }

    /**
     * List accessible projects from the coordinator project registry
     * (`GET /api/v1/projects`, operation PR1).
     *
     * Uses the same validated identity and transport pipeline as [fetchNodes]:
     * dev mode sends `X-Actor`, trusted mode sends only the edge `Cookie`, and
     * neither sends `X-Node-*` or `Idempotency-Key`. The coordinator filters
     * the response for the caller's identity/claims; only bounded metadata is
     * returned (never Host filesystem paths).
     */
    suspend fun fetchProjects(): List<ProjectSummary> {
        val validated = validatedIdentity()
        val request = makeRequest(
            method = "GET",
            url = configuration.baseUrl.apiUrl("/v1/projects"),
            identity = validated,
        )
        val page: ProjectListResponse = perform(request)
        return page.projects
    }

    // MARK: - Tasks

    suspend fun fetchTaskList(
        projectID: String? = null,
        creator: String? = null,
        limit: Int = 50,
        afterCursor: String? = null,
    ): TaskListPage {
        val validated = validatedIdentity()
        val project = resolvedProjectId(projectID)
        if (limit !in 1..100) {
            throw ClientError.invalidRequest("Task list limit must be between 1 and 100.")
        }
        val query = mutableListOf(
            "projectId" to project,
            "limit" to limit.toString(),
        )
        val creatorValue = (creator ?: validated.actor)?.trim()
        if (!creatorValue.isNullOrEmpty()) {
            query += "creator" to creatorValue
        }
        val cursor = afterCursor?.trim()
        if (!cursor.isNullOrEmpty()) {
            query += "afterCursor" to cursor
        }
        val request = makeRequest(
            method = "GET",
            url = configuration.baseUrl.apiUrl("/v1/tasks", query),
            identity = validated,
        )
        return perform(request)
    }

    suspend fun fetchTask(taskID: String): TaskDetail {
        val validated = validatedIdentity()
        val id = nonEmpty(taskID, "Task id")
        val encoded = BaseUrl.encodePathSegment(id)
        val request = makeRequest(
            method = "GET",
            url = configuration.baseUrl.apiUrl("/v1/tasks/$encoded"),
            identity = validated,
        )
        return perform(request)
    }

    suspend fun createTask(
        request: TaskCreateRequest, idempotencyKey: String, tools: ProjectTaskTools = ProjectTaskTools(),
    ): TaskAccepted {
        val validated = validatedIdentity()
        val issues = validateCreateRequest(request, tools)
        if (issues.isNotEmpty()) {
            throw ClientError.invalidRequest(issues.joinToString(" "))
        }
        if (request.harness.trim() !in TaskCreateDraft.harnessOptions) {
            // A cached P1 observation may be stale. Recheck before the single P2 POST.
            val filter = listOf("harness" to request.harness, "requiredMode" to request.mode)
            val fresh = ProjectTaskTools(request.projectId, fetchNodes(request.projectId, filter))
            val changed = validateCreateRequest(request, fresh)
            if (changed.isNotEmpty()) throw ClientError.invalidRequest(changed.joinToString(" "))
        }
        val urlRequest = makeRequest(
            method = "POST",
            url = configuration.baseUrl.apiUrl("/v1/tasks"),
            identity = validated,
            idempotencyKey = idempotencyKey,
            body = encode(request),
        )
        return perform(urlRequest)
    }

    // MARK: - Approvals

    suspend fun fetchApproval(approvalID: String): Approval {
        val validated = validatedIdentity()
        val id = nonEmpty(approvalID, "Approval id")
        val encoded = BaseUrl.encodePathSegment(id)
        val request = makeRequest(
            method = "GET",
            url = configuration.baseUrl.apiUrl("/v1/approvals/$encoded"),
            identity = validated,
        )
        return perform(request)
    }

    suspend fun decideApproval(
        approvalID: String,
        request: ApprovalDecisionRequest,
        idempotencyKey: String,
    ): ApprovalDecisionResponse {
        val validated = validatedIdentity()
        val id = nonEmpty(approvalID, "Approval id")
        val issues = validateDecisionRequest(request)
        if (issues.isNotEmpty()) {
            throw ClientError.invalidRequest(issues.joinToString(" "))
        }
        val encoded = BaseUrl.encodePathSegment(id)
        val urlRequest = makeRequest(
            method = "POST",
            url = configuration.baseUrl.apiUrl("/v1/approvals/$encoded/decisions"),
            identity = validated,
            idempotencyKey = idempotencyKey,
            body = encode(request),
        )
        return perform(urlRequest)
    }

    // MARK: - P4 task controls

    suspend fun requestCommand(
        taskID: String,
        request: TaskCommandRequest,
        idempotencyKey: String,
    ): TaskCommandAccepted {
        val validated = validatedIdentity()
        val id = nonEmpty(taskID, "Task id")
        val issues = validateControlRequest(request)
        if (issues.isNotEmpty()) {
            throw ClientError.invalidRequest(issues.joinToString(" "))
        }
        val encoded = BaseUrl.encodePathSegment(id)
        val urlRequest = makeRequest(
            method = "POST",
            url = configuration.baseUrl.apiUrl("/v1/tasks/$encoded/commands"),
            identity = validated,
            idempotencyKey = idempotencyKey,
            body = encode(request),
        )
        return perform(urlRequest)
    }

    // MARK: - P6 same-node run takeover (F25)

    /**
     * Queue an explicit run takeover in a safe/idle phase (P6/F25).
     *
     * Same-node body: `{expectedTaskRev, runId, epoch, reason}` (no
     * `targetNodeId`; omitted when null). Cross-node body: the same fields plus
     * `targetNodeId` (a non-empty target different from the current run node).
     * Unknown fields are rejected by the coordinator. Only the task creator
     * may take over; HTTP 202 means QUEUED, not complete (same-node: node
     * claims START_RUN; cross-node: export → bundle upload → target claim).
     */
    suspend fun requestTakeover(
        taskID: String,
        request: TakeoverRequest,
        idempotencyKey: String,
    ): TakeoverAccepted {
        val validated = validatedIdentity()
        val id = nonEmpty(taskID, "Task id")
        val issues = validateTakeoverRequest(request)
        if (issues.isNotEmpty()) {
            throw ClientError.invalidRequest(issues.joinToString(" "))
        }
        val encoded = BaseUrl.encodePathSegment(id)
        val urlRequest = makeRequest(
            method = "POST",
            url = configuration.baseUrl.apiUrl("/v1/tasks/$encoded/takeover"),
            identity = validated,
            idempotencyKey = idempotencyKey,
            body = encode(request),
        )
        return perform(urlRequest)
    }

    // MARK: - P3 goal revision

    suspend fun reviseGoal(
        taskID: String,
        request: GoalRevisionRequest,
        idempotencyKey: String,
    ): GoalRevisionAccepted {
        val validated = validatedIdentity()
        val id = nonEmpty(taskID, "Task id")
        val issues = validateGoalRevisionRequest(request)
        if (issues.isNotEmpty()) {
            throw ClientError.invalidRequest(issues.joinToString(" "))
        }
        val encoded = BaseUrl.encodePathSegment(id)
        val urlRequest = makeRequest(
            method = "POST",
            url = configuration.baseUrl.apiUrl("/v1/tasks/$encoded/goals"),
            identity = validated,
            idempotencyKey = idempotencyKey,
            body = encode(request),
        )
        return perform(urlRequest)
    }

    // MARK: - Q6 context-manifest audit summaries

    /**
     * Read one Q6 context-manifest audit page. Returns summary-only records
     * (raw evidence refs are counted and discarded during decoding). Cursors
     * are opaque strings; `runId` optionally filters to one run. This is a
     * read: no `Idempotency-Key` and no `X-Node-*` headers are sent.
     */
    suspend fun fetchContextManifests(
        taskID: String,
        runID: String? = null,
        limit: Int = DEFAULT_CONTEXT_MANIFEST_LIMIT,
        afterCursor: String? = null,
    ): ContextManifestPage {
        val validated = validatedIdentity()
        val id = nonEmpty(taskID, "Task id")
        if (limit !in 1..MAX_CONTEXT_MANIFEST_LIMIT) {
            throw ClientError.invalidRequest("Context manifest limit must be between 1 and $MAX_CONTEXT_MANIFEST_LIMIT.")
        }
        val query = mutableListOf("limit" to limit.toString())
        if (runID != null) {
            val trimmedRun = runID.trim()
            if (trimmedRun.isEmpty()) {
                throw ClientError.invalidRequest("runId must not be empty when provided.")
            }
            if (trimmedRun.any { it.code < 0x20 || it.code == 0x7F }) {
                throw ClientError.invalidRequest("runId must not contain control characters.")
            }
            query += "runId" to trimmedRun
        }
        val cursor = afterCursor?.trim()
        if (!cursor.isNullOrEmpty()) {
            if (cursor.any { it.code < 0x20 || it.code == 0x7F }) {
                throw ClientError.invalidRequest("afterCursor must not contain control characters.")
            }
            query += "afterCursor" to cursor
        }
        val encoded = BaseUrl.encodePathSegment(id)
        val request = makeRequest(
            method = "GET",
            url = configuration.baseUrl.apiUrl("/v1/tasks/$encoded/context-manifests", query),
            identity = validated,
        )
        return perform(request)
    }

    // MARK: - Request validation

    private inline fun <reified T> encode(value: T): ByteArray =
        JsonSupport.json.encodeToString(value).toByteArray(Charsets.UTF_8)

    private fun nonEmpty(value: String, label: String): String {
        val trimmed = value.trim()
        if (trimmed.isEmpty()) throw ClientError.invalidRequest("$label must not be empty.")
        return trimmed
    }

    private fun resolvedProjectId(override: String?): String {
        val value = (override ?: configuration.projectId).trim()
        if (value.isEmpty()) throw ClientError.configuration("Project id must not be empty.")
        if (value.any { it.code < 0x20 || it.code == 0x7F }) {
            throw ClientError.configuration("Project id must not contain control characters.")
        }
        return value
    }

    private fun validatedIdentity(): ClientIdentity {
        if (identity.mode != configuration.identityMode) {
            throw ClientError.configuration(
                "Identity mode does not match the app configuration (configured ${configuration.identityMode.wire}, got ${identity.mode.wire}).",
            )
        }
        when (identity) {
            is ClientIdentity.Dev -> {
                if (identity.actor.isBlank()) throw ClientError.configuration("Dev actor must not be empty.")
            }

            is ClientIdentity.Trusted -> {
                if (identity.session.cookieHeader.isBlank()) {
                    throw ClientError(
                        kind = ClientError.Kind.UNAUTHENTICATED,
                        message = "No web-login session is available. Sign in through the web login.",
                    )
                }
            }
        }
        return identity
    }

    private fun makeRequest(
        method: String,
        url: String,
        identity: ClientIdentity,
        idempotencyKey: String? = null,
        body: ByteArray? = null,
    ): HttpRequest {
        val headers = linkedMapOf(
            "Accept" to "application/json",
            "User-Agent" to USER_AGENT,
            "Cache-Control" to "no-store",
            // Client minimum-version metadata (coordinator
            // gate is opt-in, OFF by default). Compatibility only, not auth.
            "X-Client-Kind" to CLIENT_KIND,
            "X-Client-Version" to CLIENT_VERSION,
        )
        when (identity) {
            is ClientIdentity.Dev -> {
                headers["X-Actor"] = identity.actor.trim()
            }

            is ClientIdentity.Trusted -> {
                // Only the edge/oauth2-proxy cookie header is attached; X-Actor
                // is never sent in trusted mode (the edge strips it anyway).
                headers["Cookie"] = identity.session.cookieHeader
            }
        }
        if (idempotencyKey != null) {
            val trimmed = idempotencyKey.trim()
            if (trimmed.isEmpty()) throw ClientError.invalidRequest("Idempotency-Key must not be empty.")
            headers["Idempotency-Key"] = trimmed
        }
        if (body != null) {
            headers["Content-Type"] = "application/json"
        }
        return HttpRequest(method = method, url = url, headers = headers, body = body)
    }

    private suspend inline fun <reified Value> perform(request: HttpRequest): Value {
        val response = try {
            transport.send(request)
        } catch (error: CancellationException) {
            throw error
        } catch (error: ClientError) {
            throw error
        } catch (error: Exception) {
            throw ClientError.fromException(error)
        }

        if (response.statusCode !in 200..299) {
            throw ClientError.mapHttp(
                status = response.statusCode,
                data = response.data,
                contentType = response.contentType,
                identityMode = configuration.identityMode,
            )
        }

        return try {
            JsonSupport.json.decodeFromString<Value>(response.data.decodeToString())
        } catch (error: SerializationException) {
            throw decodeFailure(response, request.url)
        } catch (error: IllegalArgumentException) {
            throw decodeFailure(response, request.url)
        }
    }

    private fun decodeFailure(response: HttpResponse, url: String): ClientError {
        if (ClientError.isHtmlResponse(response.data, response.contentType)) {
            return if (configuration.identityMode == IdentityMode.TRUSTED) {
                ClientError(
                    kind = ClientError.Kind.UNAUTHENTICATED,
                    status = response.statusCode,
                    message = "The edge returned a sign-in page instead of JSON. Sign in through the web login again.",
                )
            } else {
                ClientError(
                    kind = ClientError.Kind.INVALID_RESPONSE,
                    status = response.statusCode,
                    message = "The web endpoint returned an HTML page instead of JSON. Check the base URL.",
                )
            }
        }
        return ClientError(
            kind = ClientError.Kind.INVALID_RESPONSE,
            status = response.statusCode,
            message = "The server returned an unexpected response for $url.",
        )
    }

    companion object {
        const val USER_AGENT = "NodeClient/0.1.0 (Android)"
        const val CLIENT_KIND = "android"
        const val CLIENT_VERSION = "0.1.0"
        const val DEFAULT_CONTEXT_MANIFEST_LIMIT = 100
        const val TAKEOVER_REASON_MAX = 1000
        const val MAX_CONTEXT_MANIFEST_LIMIT = 100

        /** P4 command kinds accepted by the coordinator (incl. soft STEER_RUN). */
        val CONTROL_KINDS: Set<String> = setOf("REQUEST_STOP", "CANCEL_RUN", "REQUEST_REPLAN", "STEER_RUN")
        /** P4 also accepts the DONE-only, lease-less RETRY_OUTPUT_APPLY command. */
        val COMMAND_KINDS: Set<String> = CONTROL_KINDS + "RETRY_OUTPUT_APPLY"

        fun validateCreateRequest(
            request: TaskCreateRequest, tools: ProjectTaskTools = ProjectTaskTools(),
        ): List<String> {
            val issues = mutableListOf<String>()
            fun check(value: String, label: String) {
                val trimmed = value.trim()
                if (trimmed.isEmpty()) {
                    issues += "$label must not be empty."
                } else if (trimmed.any { it.code < 0x20 || it.code == 0x7F }) {
                    issues += "$label must not contain control characters."
                }
            }
            check(request.clientTaskId, "clientTaskId")
            check(request.projectId, "projectId")
            check(request.nodeId, "nodeId")
            tools.issue(
                request.projectId, request.nodeId, request.capabilityRef, request.harness,
                request.mode, request.goal.allow.isNotEmpty(),
            )?.let { issues += it }
            check(request.mode, "mode")
            check(request.capabilityRef, "capabilityRef")
            check(request.sopRef, "sopRef")
            issues += TaskCreatePlanner.validateExecutionMetadata(
                deliveryType = request.deliveryType,
                workspaceMode = request.workspaceMode,
                developmentSession = request.developmentSession,
                approvalPolicy = request.approvalPolicy,
            )
            issues += GoalValidator.validate(request.goal)
            return issues
        }

        fun validateDecisionRequest(request: ApprovalDecisionRequest): List<String> {
            val issues = mutableListOf<String>()
            fun check(value: String, label: String) {
                if (value.isBlank()) issues += "$label must not be empty."
            }
            check(request.choice, "choice")
            check(request.expectedTaskRev, "expectedTaskRev")
            check(request.expectedApprovalRev, "expectedApprovalRev")
            check(request.boundDigest, "boundDigest")
            request.reason?.let { reason ->
                if (reason.any { (it.code < 0x20 && it != '\n' && it != '\t') || it.code == 0x7F }) {
                    issues += "reason must not contain control characters."
                }
            }
            return issues
        }

        fun validateGoalRevisionRequest(request: GoalRevisionRequest): List<String> {
            val issues = mutableListOf<String>()
            val rev = request.expectedTaskRev.trim()
            if (rev.isEmpty() || rev.any { it !in '0'..'9' }) {
                issues += "expectedTaskRev must be a non-negative integer string."
            }
            if (request.parentGoalVersion.trim().isEmpty()) {
                issues += "parentGoalVersion must not be empty."
            } else if (request.parentGoalVersion.any { it.code < 0x20 || it.code == 0x7F }) {
                issues += "parentGoalVersion must not contain control characters."
            }
            if (request.reason.trim().isEmpty()) {
                issues += "reason must not be empty."
            } else if (request.reason.any { (it.code < 0x20 && it != '\n' && it != '\t') || it.code == 0x7F }) {
                issues += "reason must not contain control characters."
            }
            issues += GoalValidator.validate(request.goal)
            return issues
        }

        fun validateTakeoverRequest(request: TakeoverRequest): List<String> {
            val issues = mutableListOf<String>()
            if (request.expectedTaskRev.isBlank()) {
                issues += "expectedTaskRev must not be empty."
            } else {
                val rev = request.expectedTaskRev.trim().toIntOrNull()
                if (rev == null || rev < 1) issues += "expectedTaskRev must be a positive integer string."
            }
            if (request.runId.isBlank()) issues += "runId must not be empty."
            if (request.epoch.isBlank()) {
                issues += "epoch must not be empty."
            } else {
                val epoch = request.epoch.trim().toIntOrNull()
                if (epoch == null || epoch < 0) issues += "epoch must be a non-negative integer string."
            }
            val trimmedReason = request.reason.trim()
            if (trimmedReason.isEmpty()) {
                issues += "reason must not be empty or whitespace-only."
            } else if (request.reason.contains('\u0000')) {
                issues += "reason must not contain NUL characters."
            } else if (trimmedReason.length > TAKEOVER_REASON_MAX) {
                issues += "reason must be at most $TAKEOVER_REASON_MAX characters after trimming."
            }
            request.targetNodeId?.let { rawTarget ->
                val trimmedTarget = rawTarget.trim()
                if (trimmedTarget.isEmpty()) {
                    issues += "targetNodeId must not be empty when provided."
                } else if (rawTarget.contains('\u0000')) {
                    issues += "targetNodeId must not contain NUL characters."
                }
            }
            return issues
        }

        fun validateControlRequest(request: TaskCommandRequest): List<String> {
            val issues = mutableListOf<String>()
            fun check(value: String, label: String) {
                if (value.isBlank()) issues += "$label must not be empty."
            }
            check(request.expectedTaskRev, "expectedTaskRev")
            check(request.runId, "runId")
            check(request.epoch, "epoch")
            check(request.kind, "kind")
            check(request.reason, "reason")
            if (request.kind.isNotBlank() && request.kind !in COMMAND_KINDS) {
                issues += "kind must be one of ${COMMAND_KINDS.sorted().joinToString(", ")}."
            }
            if (request.expectedTaskRev.isNotBlank()) {
                val rev = request.expectedTaskRev.trim().toIntOrNull()
                if (rev == null || rev < 1) issues += "expectedTaskRev must be a positive integer string."
            }
            if (request.epoch.isNotBlank()) {
                val epoch = request.epoch.trim().toIntOrNull()
                if (epoch == null || epoch < 0) issues += "epoch must be a non-negative integer string."
            }
            if (request.reason.any { (it.code < 0x20 && it != '\n' && it != '\t') || it.code == 0x7F }) {
                issues += "reason must not contain control characters."
            }
            val instruction = request.instruction
            if (request.kind == "STEER_RUN") {
                val trimmed = instruction?.trim().orEmpty()
                if (instruction == null || trimmed.isEmpty()) {
                    issues += "instruction is required for STEER_RUN and must not be blank."
                } else {
                    if (instruction.contains('\u0000')) {
                        issues += "instruction must not contain NUL characters."
                    }
                    if (trimmed.length > 4000) {
                        issues += "instruction must be at most 4000 characters after trimming."
                    }
                }
            } else if (instruction != null && instruction.trim().isNotEmpty()) {
                issues += "instruction is only valid for STEER_RUN."
            }
            return issues
        }
    }
}
