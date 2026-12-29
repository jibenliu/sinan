package com.agentconsistency.nodeclient.core

import com.agentconsistency.nodeclient.core.api.HttpRequest
import com.agentconsistency.nodeclient.core.api.HttpResponse
import com.agentconsistency.nodeclient.core.api.HttpTransport
import com.agentconsistency.nodeclient.core.api.NodeClientApi
import com.agentconsistency.nodeclient.core.config.BaseUrl
import com.agentconsistency.nodeclient.core.config.ClientConfigurationResolver
import com.agentconsistency.nodeclient.core.config.IdentityMode
import com.agentconsistency.nodeclient.core.config.ResolvedClientConfiguration
import com.agentconsistency.nodeclient.core.models.Approval
import com.agentconsistency.nodeclient.core.models.ControlCommand
import com.agentconsistency.nodeclient.core.models.ControlReceipt
import com.agentconsistency.nodeclient.core.models.Goal
import com.agentconsistency.nodeclient.core.models.TaskDetail
import com.agentconsistency.nodeclient.core.session.ClientIdentity
import com.agentconsistency.nodeclient.core.session.IdentityInfo
import com.agentconsistency.nodeclient.core.session.TrustedWebSession
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import kotlinx.serialization.json.putJsonObject

/** Records requests and returns scripted responses; no network. */
class MockTransport(
    private val handler: (HttpRequest) -> HttpResponse = { jsonResponse("{}") },
) : HttpTransport {
    val requests = mutableListOf<HttpRequest>()

    override suspend fun send(request: HttpRequest): HttpResponse {
        requests += request
        return handler(request)
    }

    fun last(): HttpRequest = requests.last()

    fun lastBody(): String = requests.last().body?.decodeToString() ?: ""
}

fun jsonResponse(body: String, status: Int = 200): HttpResponse =
    HttpResponse(
        statusCode = status,
        headers = mapOf("content-type" to "application/json"),
        data = body.toByteArray(Charsets.UTF_8),
    )

fun htmlResponse(body: String = "<!doctype html><html><body>Sign in</body></html>", status: Int = 200): HttpResponse =
    HttpResponse(
        statusCode = status,
        headers = mapOf("content-type" to "text/html; charset=utf-8"),
        data = body.toByteArray(Charsets.UTF_8),
    )

fun errorResponse(status: Int, code: String, message: String): HttpResponse =
    jsonResponse("""{"code":"$code","message":"$message"}""", status)

fun resolvedDevConfig(
    baseUrl: String = "http://127.0.0.1:8081",
    actor: String = "actor:U7",
    projectId: String = "P9",
    refreshSeconds: Int = 3,
): ResolvedClientConfiguration {
    val resolution = ClientConfigurationResolver().resolve(
        com.agentconsistency.nodeclient.core.config.ClientConfiguration(
            baseUrl = baseUrl,
            identityMode = IdentityMode.DEV,
            devActor = actor,
            projectId = projectId,
            refreshSeconds = refreshSeconds,
        ),
    )
    return resolution.configuration ?: error("invalid dev config: ${resolution.issues}")
}

fun resolvedTrustedConfig(
    baseUrl: String = "https://sinan.example.com",
    projectId: String = "P9",
    refreshSeconds: Int = 3,
): ResolvedClientConfiguration {
    val resolution = ClientConfigurationResolver().resolve(
        com.agentconsistency.nodeclient.core.config.ClientConfiguration(
            baseUrl = baseUrl,
            identityMode = IdentityMode.TRUSTED,
            projectId = projectId,
            refreshSeconds = refreshSeconds,
        ),
    )
    return resolution.configuration ?: error("invalid trusted config: ${resolution.issues}")
}

fun devApi(
    transport: HttpTransport,
    config: ResolvedClientConfiguration = resolvedDevConfig(),
    actor: String? = null,
): NodeClientApi = NodeClientApi(
    configuration = config,
    identity = ClientIdentity.Dev(actor ?: config.devActor ?: "actor:U7"),
    transport = transport,
)

fun trustedApi(
    transport: HttpTransport,
    cookie: String = "oauth2_proxy=session-cookie-value",
    actor: String = "user:u1",
    projects: List<String> = listOf("P9"),
    config: ResolvedClientConfiguration = resolvedTrustedConfig(),
): NodeClientApi = NodeClientApi(
    configuration = config,
    identity = ClientIdentity.Trusted(
        TrustedWebSession(
            cookieHeader = cookie,
            identity = IdentityInfo(
                mode = "trusted-header",
                actor = actor,
                authenticated = true,
                actorEditable = false,
                projects = projects,
            ),
        ),
    ),
    transport = transport,
)

fun identityJson(
    mode: String = "dev",
    actor: String = "actor:U7",
    authenticated: Boolean? = null,
    projects: List<String> = emptyList(),
): String = buildJsonObject {
    put("mode", mode)
    put("actor", actor)
    put("actorEditable", mode == "dev")
    if (authenticated != null) put("authenticated", authenticated)
    putJsonArray("projects") { projects.forEach { add(kotlinx.serialization.json.JsonPrimitive(it)) } }
}.toString()

fun trustedIdentityJson(
    actor: String = "user:u1",
    projects: List<String> = listOf("P9"),
): String = buildJsonObject {
    put("mode", "trusted-header")
    put("actor", actor)
    put("authenticated", true)
    put("actorEditable", false)
    putJsonArray("projects") { projects.forEach { add(kotlinx.serialization.json.JsonPrimitive(it)) } }
    put("identityHeader", "X-Authenticated-Subject")
    put("projectClaimsHeader", "X-Authenticated-Projects")
}.toString()

fun taskSummaryJson(
    taskId: String = "task-1",
    projectId: String = "P9",
    creator: String = "actor:U7",
    phase: String = "RUNNING",
    rev: String = "3",
    goalVersion: String = "1",
    currentRunId: String? = "run-1",
): String = buildJsonObject {
    put("taskId", taskId)
    put("projectId", projectId)
    put("creator", creator)
    put("clientTaskId", "android-task-$taskId")
    put("goalVersion", goalVersion)
    put("phase", phase)
    put("rev", rev)
    if (currentRunId != null) put("currentRunId", currentRunId)
    put("createdAt", "2026-12-23T08:00:00Z")
    put("updatedAt", "2026-12-23T08:05:00Z")
}.toString()

fun approvalJson(
    approvalId: String = "appr-1",
    taskId: String = "task-1",
    kind: String = "CORRECTION",
    state: String = "PENDING",
    approvalRev: String = "2",
    taskRev: String = "5",
    choices: List<String> = if (kind == "FINAL") listOf("ACCEPT", "RETURN") else listOf("CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"),
    executable: Boolean = true,
    remainingSeconds: Int = 120,
    boundDigest: String = "sha256:bound-digest",
    boundFacts: Map<String, String> = mapOf("taskId" to taskId, "runId" to "run-1", "nodeId" to "N3", "epoch" to "1"),
    runId: String = "run-1",
    preview: String? = null,
    workspaceRev: String = "W0",
): String = buildJsonObject {
    put("approvalId", approvalId)
    put("taskId", taskId)
    put("runId", runId)
    put("kind", kind)
    put("state", state)
    put("approvalRev", approvalRev)
    put("taskRev", taskRev)
    put("boundDigest", boundDigest)
    put("expiresAt", "2026-12-23T09:00:00Z")
    put("remainingSeconds", remainingSeconds)
    put("executable", executable)
    putJsonArray("choices") { choices.forEach { add(kotlinx.serialization.json.JsonPrimitive(it)) } }
    putJsonObject("boundFacts") {
        if (preview != null && !boundFacts.containsKey("workspaceRev")) {
            put("workspaceRev", workspaceRev)
        }
        boundFacts.forEach { (key, value) -> put(key, value) }
        if (preview != null) put("preview", Json.parseToJsonElement(preview))
    }
}.toString()

fun taskDetailJson(
    taskId: String = "task-1",
    phase: String = "RUNNING",
    rev: String = "3",
    goalVersion: String = "1",
    currentRunId: String? = "run-1",
    currentRunEpoch: String? = "1",
    currentRunNodeId: String? = null,
    latestControlCommand: String? = null,
    latestHandoff: String? = null,
    latestTakeover: String? = null,
    approvals: List<String> = emptyList(),
    goal: String? = null,
    deliveryType: String? = null,
    workspaceMode: String? = null,
    developmentSession: String? = null,
): String = buildJsonObject {
    put("taskId", taskId)
    put("projectId", "P9")
    put("creator", "actor:U7")
    put("clientTaskId", "android-task-$taskId")
    put("goalVersion", goalVersion)
    put("phase", phase)
    put("rev", rev)
    if (currentRunId != null) put("currentRunId", currentRunId)
    if (currentRunEpoch != null) put("currentRunEpoch", currentRunEpoch) else put("currentRunEpoch", kotlinx.serialization.json.JsonNull)
    if (currentRunNodeId != null) put("currentRunNodeId", currentRunNodeId)
    if (latestControlCommand != null) {
        put("latestControlCommand", kotlinx.serialization.json.Json.parseToJsonElement(latestControlCommand))
    } else {
        put("latestControlCommand", kotlinx.serialization.json.JsonNull)
    }
    if (latestHandoff != null) {
        put("latestHandoff", kotlinx.serialization.json.Json.parseToJsonElement(latestHandoff))
    } else {
        put("latestHandoff", kotlinx.serialization.json.JsonNull)
    }
    if (latestTakeover != null) {
        put("latestTakeover", kotlinx.serialization.json.Json.parseToJsonElement(latestTakeover))
    }
    if (goal != null) {
        put("goal", kotlinx.serialization.json.Json.parseToJsonElement(goal))
    } else {
        put("goal", kotlinx.serialization.json.JsonNull)
    }
    putJsonArray("approvals") { approvals.forEach { add(kotlinx.serialization.json.Json.parseToJsonElement(it)) } }
    if (deliveryType != null) put("deliveryType", deliveryType)
    if (workspaceMode != null) put("workspaceMode", workspaceMode)
    if (developmentSession != null) put("developmentSession", developmentSession)
}.toString()

fun controlCommandJson(
    commandId: String = "cmd-ctrl-1",
    kind: String = "REQUEST_STOP",
    status: String = "PENDING",
    runId: String = "run-1",
    epoch: String = "1",
    expectedPhase: String = "STOPPING",
    receipt: String? = null,
    instruction: String? = null,
    createdAt: String = "2026-12-23T08:10:00Z",
    updatedAt: String = "2026-12-23T08:10:01Z",
): String = buildJsonObject {
    put("commandId", commandId)
    put("kind", kind)
    put("status", status)
    put("runId", runId)
    put("epoch", epoch)
    put("expectedPhase", expectedPhase)
    if (instruction != null) put("instruction", instruction)
    put("targetNodeId", "N3")
    put("claimedBy", "node-1")
    if (receipt != null) {
        put("nativeReceipt", kotlinx.serialization.json.Json.parseToJsonElement(receipt))
    } else {
        put("nativeReceipt", kotlinx.serialization.json.JsonNull)
    }
    put("createdAt", createdAt)
    put("updatedAt", updatedAt)
}.toString()

/** STEER_RUN latestControlCommand fixture (PENDING by default; createdAt is the F10 queue time). */
fun steerCommandJson(
    commandId: String = "cmd-steer-1",
    status: String = "PENDING",
    instruction: String = "focus on the failing test",
    receipt: String? = null,
    runId: String = "run-1",
    epoch: String = "1",
    expectedPhase: String = "RUNNING",
    createdAt: String = "2026-12-23T09:00:00Z",
): String = controlCommandJson(
    commandId = commandId,
    kind = "STEER_RUN",
    status = status,
    runId = runId,
    epoch = epoch,
    expectedPhase = expectedPhase,
    receipt = receipt,
    instruction = instruction,
    createdAt = createdAt,
)

/** 202 response for a queued STEER_RUN. */
fun steerAcceptedJson(
    taskId: String = "task-1",
    commandId: String = "cmd-steer-1",
    phase: String = "RUNNING",
    taskRev: String = "3",
    status: String = "PENDING",
): String = buildJsonObject {
    put("taskId", taskId)
    put("commandId", commandId)
    put("kind", "STEER_RUN")
    put("status", status)
    put("phase", phase)
    put("taskRev", taskRev)
    put("commandUrl", "/v1/commands/$commandId")
}.toString()

fun receiptJson(status: String, reason: String = "native cancel available"): String = buildJsonObject {
    put("receiptSeq", "7")
    put("status", status)
    put("reason", reason)
    put("observedAt", "2026-12-23T08:10:02Z")
}.toString()

fun taskDetail(
    taskId: String = "task-1",
    phase: String = "RUNNING",
    rev: String = "3",
    runId: String? = "run-1",
    epoch: String? = "1",
    currentNodeId: String? = null,
    latest: ControlCommand? = null,
    approvals: List<Approval> = emptyList(),
    goalVersion: String = "1",
    goal: Goal? = null,
    latestHandoff: kotlinx.serialization.json.JsonElement? = null,
    latestTakeover: kotlinx.serialization.json.JsonElement? = null,
): TaskDetail = TaskDetail(
    taskId = taskId,
    projectId = "P9",
    creator = "actor:U7",
    clientTaskId = "android-task-$taskId",
    goalVersion = goalVersion,
    phase = phase,
    rev = rev,
    currentRunId = runId,
    currentRunEpoch = epoch,
    currentRunNodeId = currentNodeId,
    latestControlCommand = latest,
    latestHandoff = latestHandoff,
    latestTakeover = latestTakeover,
    goal = goal,
    approvals = approvals,
)

fun approval(
    approvalId: String = "appr-1",
    taskId: String = "task-1",
    kind: String = "CORRECTION",
    state: String = "PENDING",
    approvalRev: String = "2",
    taskRev: String = "5",
    choices: List<String> = if (kind == "FINAL") listOf("ACCEPT", "RETURN") else listOf("CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"),
    executable: Boolean = true,
    remainingSeconds: Int? = 120,
): Approval = Approval(
    approvalId = approvalId,
    taskId = taskId,
    runId = "run-1",
    kind = kind,
    state = state,
    approvalRev = approvalRev,
    taskRev = taskRev,
    boundDigest = "sha256:bound-digest",
    expiresAt = "2026-12-23T09:00:00Z",
    choices = choices,
    remainingSeconds = remainingSeconds,
    executable = executable,
)

fun controlCommand(
    commandId: String = "cmd-ctrl-1",
    kind: String = "REQUEST_STOP",
    status: String = "PENDING",
    expectedPhase: String = "STOPPING",
    receipt: ControlReceipt? = null,
    instruction: String? = null,
    createdAt: String? = null,
): ControlCommand = ControlCommand(
    commandId = commandId,
    kind = kind,
    status = status,
    runId = "run-1",
    epoch = "1",
    expectedPhase = expectedPhase,
    instruction = instruction,
    targetNodeId = "N3",
    claimedBy = "node-1",
    nativeReceipt = receipt,
    createdAt = createdAt,
)

/** Preview file fixture for approval.boundFacts.preview tests (JSON string). */
fun previewFileJson(
    path: String = "web/index.html",
    status: String = "MODIFIED",
    additions: Int = 10,
    deletions: Int = 3,
    binary: Boolean = false,
    protected: Boolean = false,
    outsideAllow: Boolean = false,
    truncated: Boolean = false,
    diff: String? = "@@ -1 +1 @@\n-old\n+new\n",
    extra: String? = null,
): String = buildJsonObject {
    put("path", path)
    put("status", status)
    put("additions", additions)
    put("deletions", deletions)
    put("binary", binary)
    put("protected", protected)
    put("outsideAllow", outsideAllow)
    put("truncated", truncated)
    if (diff != null) put("diff", diff)
    if (extra != null) {
        kotlinx.serialization.json.Json.parseToJsonElement(extra).jsonObject.forEach { (key, value) -> put(key, value) }
    }
}.toString()

/** Valid WorkspacePreview fixture (JSON string) for approval.boundFacts.preview tests. */
fun workspacePreviewJson(
    files: List<String> = listOf(
        previewFileJson(),
        previewFileJson(
            path = "ac/store.py",
            status = "DELETED",
            additions = 0,
            deletions = 20,
            protected = true,
            outsideAllow = true,
            truncated = true,
            diff = null,
        ),
    ),
    workspaceRev: String = "W0",
    baselineDigest: String? = "sha256:baseline",
    generatedAt: String = "2026-12-23T09:00:00Z",
    previewDigest: String? = "sha256:" + "a".repeat(64),
    fileCount: Int? = null,
    includeFileCount: Boolean = true,
    truncated: Boolean = false,
    redactions: Any? = 2,
    schemaVersion: String = "1",
    extra: String? = null,
): String = buildJsonObject {
    put("schemaVersion", schemaVersion)
    put("workspaceRev", workspaceRev)
    if (baselineDigest != null) put("baselineDigest", baselineDigest)
    put("generatedAt", generatedAt)
    if (previewDigest != null) put("previewDigest", previewDigest)
    putJsonArray("files") { files.forEach { add(Json.parseToJsonElement(it)) } }
    if (includeFileCount) put("fileCount", fileCount ?: files.size)
    put("truncated", truncated)
    if (redactions != null) {
        when (redactions) {
            is Int -> put("redactions", redactions)
            is String -> put("redactions", redactions)
            is List<*> -> putJsonArray("redactions") {
                redactions.forEach { item -> add(kotlinx.serialization.json.JsonPrimitive(item.toString())) }
            }
            else -> put("redactions", kotlinx.serialization.json.Json.parseToJsonElement(redactions.toString()))
        }
    }
    if (extra != null) {
        kotlinx.serialization.json.Json.parseToJsonElement(extra).jsonObject.forEach { (key, value) -> put(key, value) }
    }
}.toString()

fun baseUrl(raw: String = "http://127.0.0.1:8081"): BaseUrl = BaseUrl.parse(raw)

fun goalRevisionAcceptedJson(
    taskId: String = "task-1",
    goalVersion: String = "2",
    previousGoalVersion: String? = "1",
    phase: String = "QUEUED",
    taskRev: String = "6",
    commandId: String = "cmd-start-2",
): String = buildJsonObject {
    put("taskId", taskId)
    put("goalVersion", goalVersion)
    if (previousGoalVersion != null) put("previousGoalVersion", previousGoalVersion) else put("previousGoalVersion", JsonNull)
    put("phase", phase)
    put("taskRev", taskRev)
    put("commandId", commandId)
}.toString()

/**
 * Q6 audit record fixture. Includes raw evidence refs / a fake secret in the
 * manifest so tests can prove the summary decoder counts and discards them.
 */
fun manifestRecordJson(
    manifestId: String = "m-1",
    taskId: String = "task-1",
    runId: String = "run-1",
    commandId: String? = "cmd-1",
    goalVersion: String = "1",
    p0Digest: String = "sha256:p0-run-1",
    manifestDigest: String = "sha256:manifest-1",
    createdAt: String = "2026-12-23T08:00:00Z",
    planRef: String = "S1",
    rendererName: String? = "android-live-renderer",
    rendererVersion: String? = "1.0.0",
    tokenValue: Int? = 111,
    tokenMethod: String? = "heuristic",
    included: Int = 2,
    omitted: Int = 1,
    summaries: Int = 1,
): String = buildJsonObject {
    put("manifestId", manifestId)
    put("taskId", taskId)
    put("runId", runId)
    if (commandId != null) put("commandId", commandId)
    put("goalVersion", goalVersion)
    put("p0Digest", p0Digest)
    put("manifestDigest", manifestDigest)
    put("createdAt", createdAt)
    put("manifest", buildJsonObject {
        put("goalVersion", goalVersion)
        put("planRef", planRef)
        put("p0Digest", p0Digest)
        putJsonArray("includedEvidence") {
            for (index in 0 until included) {
                add(
                    buildJsonObject {
                        put("kind", if (index == 0) "GOAL" else "CONSTRAINT")
                        put("ref", "goal:raw-evidence-ref-$index")
                        put("digest", "sha256:evidence-$index")
                        put("cookie", "session-cookie-should-not-surface")
                    },
                )
            }
        }
        putJsonArray("omittedEntries") {
            for (index in 0 until omitted) {
                add(
                    buildJsonObject {
                        put("ref", "history:raw-omitted-ref-$index")
                        put("reason", "BUDGET")
                    },
                )
            }
        }
        putJsonArray("summarySources") {
            for (index in 0 until summaries) {
                add(
                    buildJsonObject {
                        put("ref", "summary:raw-summary-ref-$index")
                        put("digest", "sha256:summary-$index")
                    },
                )
            }
        }
        if (rendererName != null || rendererVersion != null) {
            put("renderer", buildJsonObject {
                if (rendererName != null) put("name", rendererName)
                if (rendererVersion != null) put("version", rendererVersion)
            })
        }
        if (tokenValue != null) {
            put("tokenEstimate", buildJsonObject {
                if (tokenMethod != null) put("method", tokenMethod)
                put("value", tokenValue)
            })
        }
        put("createdAt", createdAt)
    })
}.toString()

fun manifestPageJson(
    items: List<String>,
    nextCursor: String = "0",
    hasMore: Boolean = false,
): String = buildJsonObject {
    putJsonArray("items") { items.forEach { add(Json.parseToJsonElement(it)) } }
    put("nextCursor", nextCursor)
    put("hasMore", hasMore)
}.toString()


// -- run handoff / takeover fixtures -----------------------------------------

private fun sha256Digest(letter: Char): String = "sha256:" + letter.toString().repeat(64)

/** Q1 latestHandoff fixture (coordinator RunHandoff summary shape). */
fun handoffJson(
    handoffId: String = "handoff-1",
    taskId: String = "task-1",
    fromRunId: String = "run-1",
    fromEpoch: String = "1",
    fromGoalVersion: String = "1",
    toRunId: String = "run-2",
    toEpoch: String = "2",
    toGoalVersion: String = "2",
    priorWorkspaceRev: String = "W0",
    priorBundleId: String = "bundle-1",
    priorBundleRef: String = "bundle:1",
    priorArtifactRef: String = "artifact:W1",
    priorBundleEligible: Boolean = true,
    priorBundleDigest: String = sha256Digest('b'),
    assertions: String? = """{"total":4,"PASS":3,"FAIL":1,"UNKNOWN":0,"pass":3,"fail":1,"unknown":0,"byStatus":{"PASS":3,"FAIL":1,"UNKNOWN":0},"missing":1,"missingAssertionIds":["AC02"]}""",
    priorApprovals: List<String> = listOf(
        """{"approvalId":"approval-1","kind":"CORRECTION","state":"SUPERSEDED","choice":null,"decisionRef":"D1","approvalRev":"2","createdAt":"2026-12-23T09:00:00Z","updatedAt":"2026-12-23T09:05:00Z"}""",
    ),
    priorApprovalCount: Int? = null,
    priorManifests: String? = """{"count":2,"digests":["${sha256Digest('m')}","${sha256Digest('n')}"],"truncated":false}""",
    priorManifestCount: Int? = null,
    priorManifestDigests: List<String>? = null,
    instructionRefs: String? = """{"prior":"user-message:demo:instruction","new":"user-message:demo:instruction-v2"}""",
    unresolvedEffects: List<String>? = listOf("call:X1"),
    handoffDigest: String = sha256Digest('c'),
    createdAt: String = "2026-12-23T10:00:00Z",
    truncated: Boolean = false,
    extra: String? = null,
): String = buildJsonObject {
    put("handoffId", handoffId)
    put("taskId", taskId)
    put("fromRunId", fromRunId)
    put("fromEpoch", fromEpoch)
    put("fromGoalVersion", fromGoalVersion)
    put("toRunId", toRunId)
    put("toEpoch", toEpoch)
    put("toGoalVersion", toGoalVersion)
    put("priorWorkspaceRev", priorWorkspaceRev)
    put("priorBundleId", priorBundleId)
    put("priorBundleRef", priorBundleRef)
    put("priorArtifactRef", priorArtifactRef)
    put("priorBundleEligible", priorBundleEligible)
    put("priorBundleDigest", priorBundleDigest)
    if (assertions != null) put("assertions", Json.parseToJsonElement(assertions))
    putJsonArray("priorApprovals") { priorApprovals.forEach { add(Json.parseToJsonElement(it)) } }
    put("priorApprovalCount", priorApprovalCount ?: priorApprovals.size)
    if (priorManifests != null) put("priorManifests", Json.parseToJsonElement(priorManifests))
    if (priorManifestCount != null) put("priorManifestCount", priorManifestCount)
    if (priorManifestDigests != null) {
        putJsonArray("priorManifestDigests") { priorManifestDigests.forEach { digest -> add(kotlinx.serialization.json.JsonPrimitive(digest)) } }
    }
    if (instructionRefs != null) put("instructionRefs", Json.parseToJsonElement(instructionRefs))
    if (unresolvedEffects != null) {
        putJsonArray("unresolvedEffects") { unresolvedEffects.forEach { add(kotlinx.serialization.json.JsonPrimitive(it)) } }
    }
    put("handoffDigest", handoffDigest)
    put("createdAt", createdAt)
    put("truncated", truncated)
    if (extra != null) {
        Json.parseToJsonElement(extra).jsonObject.forEach { (key, value) -> put(key, value) }
    }
}.toString()


/** P6 202 response fixture (same-node takeover). */
fun takeoverAcceptedJson(
    taskId: String = "task-1",
    fromRunId: String = "run-1",
    targetNodeId: String = "N3",
    commandId: String = "cmd-start-2",
    phase: String = "QUEUED",
    taskRev: String = "6",
    goalVersion: String = "1",
    reason: String = "android client: take over run",
    takeoverId: String? = null,
    state: String? = null,
): String = buildJsonObject {
    put("taskId", taskId)
    put("fromRunId", fromRunId)
    put("targetNodeId", targetNodeId)
    put("commandId", commandId)
    put("phase", phase)
    put("taskRev", taskRev)
    put("goalVersion", goalVersion)
    put("reason", reason)
    if (takeoverId != null) put("takeoverId", takeoverId)
    if (state != null) put("state", state)
}.toString()

/** P1 NodeView fixture (online is coordinator-computed; pass null to omit it). */
fun nodeJson(
    nodeId: String = "N3",
    capabilityRef: String = "K1",
    lastSeen: String = "2026-12-23T09:00:00Z",
    online: Boolean? = true,
    harness: String? = "codex",
): String = buildJsonObject {
    put("nodeId", nodeId)
    put("capabilityRef", capabilityRef)
    put("lastSeen", lastSeen)
    if (online != null) put("online", online)
    putJsonArray("availableActions") {
        add(kotlinx.serialization.json.JsonPrimitive("write"))
        add(kotlinx.serialization.json.JsonPrimitive("read"))
    }
    if (harness != null) {
        putJsonObject("environment") { put("harness", harness) }
    }
}.toString()

fun nodesJson(nodes: List<String>): String =
    """{"nodes":[${nodes.joinToString(",")}]}"""

/** PR1 `Project` fixture (full registered project by default). */
fun projectJson(
    projectId: String = "P9",
    displayName: String = "Payments demo",
    kind: String = "git",
    registered: Boolean = true,
    sourceLabel: String = "payments-demo",
    hostId: String = "host-1",
    hostLabel: String = "Host A",
    workerNodeId: String? = "N3",
    workerOnline: Boolean? = true,
    gitRemoteIdentity: String? = "github.com/example/payments-demo",
    profileSummary: String? = """{"schemaVersion":"1","projectId":"P9","allowedModes":["isolated_copy","git_worktree"],"deliveryProfiles":["code","analysis-doc"],"hasSource":true}""",
    nodeCount: Int = 2,
    onlineNodeCount: Int = 1,
    createdAt: String? = "2026-12-22T08:00:00Z",
    updatedAt: String? = "2026-12-23T08:00:00Z",
): String = buildJsonObject {
    put("projectId", projectId)
    put("displayName", displayName)
    put("kind", kind)
    put("registered", registered)
    put("sourceLabel", sourceLabel)
    put("hostId", hostId)
    put("hostLabel", hostLabel)
    if (workerNodeId != null) put("workerNodeId", workerNodeId) else put("workerNodeId", JsonNull)
    if (workerOnline != null) put("workerOnline", workerOnline) else put("workerOnline", JsonNull)
    if (gitRemoteIdentity != null) put("gitRemoteIdentity", gitRemoteIdentity) else put("gitRemoteIdentity", JsonNull)
    if (profileSummary != null) put("profileSummary", Json.parseToJsonElement(profileSummary)) else put("profileSummary", buildJsonObject {})
    put("nodeCount", nodeCount)
    put("onlineNodeCount", onlineNodeCount)
    if (createdAt != null) put("createdAt", createdAt) else put("createdAt", JsonNull)
    if (updatedAt != null) put("updatedAt", updatedAt) else put("updatedAt", JsonNull)
}.toString()

fun projectsJson(projects: List<String>): String =
    """{"projects":[${projects.joinToString(",")}]}"""

/** Optional Q1 latestTakeover fixture (coordinator TakeoverProjection shape). */
fun takeoverRecordJson(
    takeoverId: String = "takeover-1",
    taskId: String = "task-1",
    state: String = "READY",
    fromRunId: String = "run-1",
    fromEpoch: String = "1",
    fromGoalVersion: String = "2",
    sourceNodeId: String = "N3",
    targetNodeId: String = "N4",
    exportCommandId: String? = "cmd-export-1",
    startCommandId: String? = "cmd-start-2",
    toRunId: String? = null,
    bundleDigest: String? = sha256Digest('d'),
    bundleSize: Int? = 4096,
    error: String? = null,
    reason: String = "cross-node takeover",
    createdAt: String = "2026-12-23T10:00:00Z",
    updatedAt: String = "2026-12-23T10:00:05Z",
    extra: String? = null,
): String = buildJsonObject {
    put("takeoverId", takeoverId)
    put("taskId", taskId)
    put("state", state)
    put("fromRunId", fromRunId)
    put("fromEpoch", fromEpoch)
    put("fromGoalVersion", fromGoalVersion)
    put("sourceNodeId", sourceNodeId)
    put("targetNodeId", targetNodeId)
    if (exportCommandId != null) put("exportCommandId", exportCommandId) else put("exportCommandId", JsonNull)
    if (startCommandId != null) put("startCommandId", startCommandId) else put("startCommandId", JsonNull)
    if (toRunId != null) put("toRunId", toRunId) else put("toRunId", JsonNull)
    if (bundleDigest != null) put("bundleDigest", bundleDigest) else put("bundleDigest", JsonNull)
    if (bundleSize != null) put("bundleSize", bundleSize) else put("bundleSize", JsonNull)
    if (error != null) put("error", error) else put("error", JsonNull)
    put("reason", reason)
    put("createdAt", createdAt)
    put("updatedAt", updatedAt)
    if (extra != null) {
        Json.parseToJsonElement(extra).jsonObject.forEach { (key, value) -> put(key, value) }
    }
}.toString()
