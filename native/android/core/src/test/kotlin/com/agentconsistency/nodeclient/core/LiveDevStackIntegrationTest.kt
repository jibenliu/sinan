package com.agentconsistency.nodeclient.core

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.api.HttpRequest
import com.agentconsistency.nodeclient.core.api.HttpResponse
import com.agentconsistency.nodeclient.core.api.LiveHttpTransport
import com.agentconsistency.nodeclient.core.api.NodeClientApi
import com.agentconsistency.nodeclient.core.config.ClientConfiguration
import com.agentconsistency.nodeclient.core.config.IdentityMode
import com.agentconsistency.nodeclient.core.logic.ApprovalPlanner
import com.agentconsistency.nodeclient.core.logic.ApprovalPreviewText
import com.agentconsistency.nodeclient.core.logic.ContextAudit
import com.agentconsistency.nodeclient.core.logic.ControlKind
import com.agentconsistency.nodeclient.core.logic.ControlPlanner
import com.agentconsistency.nodeclient.core.logic.CreateResult
import com.agentconsistency.nodeclient.core.logic.GoalRevisionDraft
import com.agentconsistency.nodeclient.core.logic.GoalRevisionPlanner
import com.agentconsistency.nodeclient.core.logic.GoalRevisionResult
import com.agentconsistency.nodeclient.core.logic.HandoffParser
import com.agentconsistency.nodeclient.core.logic.MutationSupport
import com.agentconsistency.nodeclient.core.logic.PresentationTone
import com.agentconsistency.nodeclient.core.logic.SteerPlanner
import com.agentconsistency.nodeclient.core.logic.SteerResult
import com.agentconsistency.nodeclient.core.logic.TakeoverPlanner
import com.agentconsistency.nodeclient.core.logic.TakeoverRecordParser
import com.agentconsistency.nodeclient.core.logic.TakeoverTargetPicker
import com.agentconsistency.nodeclient.core.logic.TaskCreateDraft
import com.agentconsistency.nodeclient.core.logic.TaskPresentation
import com.agentconsistency.nodeclient.core.logic.TaskQueryService
import com.agentconsistency.nodeclient.core.logic.WorkspacePreviewParser
import com.agentconsistency.nodeclient.core.models.Approval
import com.agentconsistency.nodeclient.core.models.ApprovalPreview
import com.agentconsistency.nodeclient.core.models.GoalRevisionRequest
import com.agentconsistency.nodeclient.core.models.GoalText
import com.agentconsistency.nodeclient.core.models.HandoffState
import com.agentconsistency.nodeclient.core.models.TakeoverRecordState
import com.agentconsistency.nodeclient.core.models.TakeoverResult
import com.agentconsistency.nodeclient.core.models.TaskDetail
import com.agentconsistency.nodeclient.core.session.ClientIdentity
import com.agentconsistency.nodeclient.core.state.ClientController
import com.agentconsistency.nodeclient.core.state.InMemoryClientSettingsStore
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import kotlinx.serialization.json.putJsonObject
import org.junit.Assume.assumeTrue
import java.net.URI
import java.security.MessageDigest
import java.util.Base64
import java.time.Instant
import java.time.temporal.ChronoUnit
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

/**
 * Opt-in live verification of the shared Android client core against a real
 * local dev stack (coordinator in AC_IDENTITY_MODE=dev + web client proxy in
 * dev identity mode).
 *
 * Run through `scripts/live_dev_stack.py`, which starts the disposable stack,
 * sets `AC_ANDROID_LIVE_BASE_URL` / `AC_ANDROID_LIVE_COORDINATOR_URL` and runs
 * this test. Without those variables the test is skipped, so the normal
 * `./gradlew test` stays hermetic.
 *
 * The test seeds tasks/approvals through the real web P2/P5/A1/E2 endpoints and
 * the node protocol (heartbeat/pull/claim/receipt/consume), then drives the
 * Android core exactly as the app does: list enrichment, detail, create,
 * CORRECTION/FINAL decisions, P4 controls, STOPPING retry, P3 goal revision,
 * approval preview, P4 STEER_RUN, run handoff display and P6 same-node
 * and cross-node run takeover. No model turns or external network calls
 * are needed.
 */
class LiveDevStackIntegrationTest {
    private val baseUrl: String? = System.getenv("AC_ANDROID_LIVE_BASE_URL")
    private val coordinatorUrl: String? = System.getenv("AC_ANDROID_LIVE_COORDINATOR_URL")
    private val project: String = System.getenv("AC_ANDROID_LIVE_PROJECT") ?: "P9"
    private val actor: String = System.getenv("AC_ANDROID_LIVE_ACTOR") ?: "actor:U7"
    private val nodeId: String = System.getenv("AC_ANDROID_LIVE_NODE_ID") ?: "N3"
    private val capabilityRef: String = System.getenv("AC_ANDROID_LIVE_CAPABILITY_REF") ?: "K1"
    private val nodeToken: String? = System.getenv("AC_ANDROID_LIVE_NODE_TOKEN")
    private val secondNodeId: String = System.getenv("AC_ANDROID_LIVE_TARGET_NODE_ID") ?: "N4"
    private val foreignNodeId: String = System.getenv("AC_ANDROID_LIVE_FOREIGN_NODE_ID") ?: "N5"
    private val offlineNodeId: String = System.getenv("AC_ANDROID_LIVE_OFFLINE_NODE_ID") ?: "N6"
    private val onlineWindowSeconds: Int = System.getenv("AC_ANDROID_LIVE_NODE_ONLINE_WINDOW_SECONDS")?.toIntOrNull() ?: 120

    private val transport = LiveHttpTransport(connectTimeoutMs = 5_000, readTimeoutMs = 20_000)
    private var keyCounter = 0

    private fun nextKey(prefix: String): String {
        keyCounter += 1
        return "android-live-$prefix-$keyCounter"
    }

    private fun ensure(condition: Boolean, message: () -> String) {
        if (!condition) throw AssertionError(message())
    }

    private fun jsonObject(response: HttpResponse): JsonObject {
        val text = response.data.decodeToString().trim()
        if (text.isEmpty()) return JsonObject(emptyMap())
        return Json.parseToJsonElement(text).jsonObject
    }

    private fun JsonObject.str(key: String): String = this[key]!!.jsonPrimitive.content

    // -- raw HTTP (seed + server assertions only) ---------------------------

    private suspend fun coordinatorRequest(
        method: String,
        path: String,
        body: JsonElement? = null,
        headers: Map<String, String> = emptyMap(),
    ): Pair<Int, JsonObject> {
        val requestHeaders = linkedMapOf(
            "Accept" to "application/json",
            "Content-Type" to "application/json",
        )
        nodeToken?.takeIf { it.isNotBlank() }?.let { requestHeaders["X-Node-Token"] = it }
        requestHeaders.putAll(headers)
        val response = transport.send(
            HttpRequest(
                method = method,
                url = coordinatorUrl + path,
                headers = requestHeaders,
                body = body?.toString()?.toByteArray(Charsets.UTF_8),
            ),
        )
        return response.statusCode to jsonObject(response)
    }

    private suspend fun webRequest(
        method: String,
        path: String,
        body: JsonElement? = null,
        idempotencyKey: String? = null,
    ): Pair<Int, JsonObject> {
        val headers = linkedMapOf(
            "Accept" to "application/json",
            "Content-Type" to "application/json",
            "X-Actor" to actor,
        )
        if (idempotencyKey != null) headers["Idempotency-Key"] = idempotencyKey
        val response = transport.send(
            HttpRequest(
                method = method,
                url = baseUrl + path,
                headers = headers,
                body = body?.toString()?.toByteArray(Charsets.UTF_8),
            ),
        )
        return response.statusCode to jsonObject(response)
    }

    // -- node protocol seeding ---------------------------------------------

    private suspend fun heartbeat(
        lease: JsonObject?,
        nodeId: String = this.nodeId,
        projectId: String = project,
        onlineRef: String = capabilityRef,
    ) {
        val body = buildJsonObject {
            put("deviceVersion", "android-live-verify")
            putJsonArray("capabilities") {
                add(
                    buildJsonObject {
                        put("action", "write")
                        put("mode", "MANAGED_WRITE")
                        putJsonArray("modes") {
                            add(JsonPrimitive("MANAGED_WRITE"))
                            add(JsonPrimitive("IMPLEMENT"))
                        }
                    },
                )
                add(
                    buildJsonObject {
                        put("action", "read")
                        put("mode", "READ_ONLY")
                    },
                )
            }
            put("currentLease", lease ?: JsonObject(emptyMap()))
            put("lastCursor", "0")
            put("projectId", projectId)
            put("harness", "codex")
            put("capabilityRef", onlineRef)
        }
        val (status, payload) = coordinatorRequest(
            "PUT",
            "/v1/nodes/$nodeId/heartbeat",
            body,
            mapOf("Idempotency-Key" to nextKey("heartbeat")),
        )
        ensure(status == 200) { "heartbeat for $nodeId failed: HTTP $status $payload" }
    }

    private suspend fun leaseFor(taskId: String, runId: String, epoch: String): JsonObject = buildJsonObject {
        put("taskId", taskId)
        put("runId", runId)
        put("epoch", epoch.toInt())
    }

    private suspend fun waitForCommand(
        commandId: String,
        lease: JsonObject? = null,
        kind: String? = null,
        nodeId: String = this.nodeId,
    ): JsonObject {
        var last: Any? = null
        repeat(25) {
            heartbeat(lease, nodeId = nodeId)
            val (status, page) = coordinatorRequest("GET", "/v1/nodes/$nodeId/commands?afterCursor=0")
            ensure(status == 200) { "pull commands for $nodeId failed: HTTP $status $page" }
            val commands = page["commands"] as? JsonArray ?: JsonArray(emptyList())
            for (element in commands) {
                val command = element.jsonObject
                if (command["commandId"]?.jsonPrimitive?.content != commandId) continue
                if (kind != null && command["kind"]?.jsonPrimitive?.content != kind) continue
                val commandStatus = command["status"]?.jsonPrimitive?.content
                if (commandStatus == "PENDING" || commandStatus == "DELIVERED") return command
                last = command
            }
            delay(120)
        }
        throw AssertionError("command $commandId (${kind ?: "any kind"}) was not delivered to $nodeId; last=$last")
    }

    private suspend fun claimCommand(
        commandId: String,
        nodeId: String = this.nodeId,
        capabilityRef: String = this.capabilityRef,
    ): JsonObject {
        val (status, claim) = coordinatorRequest(
            "POST",
            "/v1/commands/$commandId/claim",
            buildJsonObject {
                put("nodeId", nodeId)
                put("capabilityRef", capabilityRef)
            },
            mapOf("Idempotency-Key" to nextKey("claim")),
        )
        ensure(status == 200) { "claim $commandId by $nodeId failed: HTTP $status $claim" }
        return claim
    }

    private suspend fun submitReceipt(claim: JsonObject, status: String, reason: String? = null): JsonObject {
        val commandId = claim.str("commandId")
        val body = buildJsonObject {
            put("runId", claim.str("runId"))
            put("epoch", claim["epoch"]!!.jsonPrimitive.content.toInt())
            put("receiptSeq", "$commandId:1")
            put("status", status)
            if (reason != null) put("reason", reason)
        }
        val (code, receipt) = coordinatorRequest(
            "POST",
            "/v1/commands/$commandId/receipts",
            body,
            mapOf("Idempotency-Key" to nextKey("receipt")),
        )
        ensure(code == 200) { "receipt $commandId ($status) failed: HTTP $code $receipt" }
        return receipt
    }

    private suspend fun claimStartRun(
        taskId: String,
        commandId: String,
        nodeId: String = this.nodeId,
    ): JsonObject {
        waitForCommand(commandId, kind = "START_RUN", nodeId = nodeId)
        val claim = claimCommand(commandId, nodeId = nodeId)
        submitReceipt(claim, "APPLIED")
        return claim
    }

    private suspend fun claimControlOnly(
        taskId: String,
        runId: String,
        epoch: String,
        commandId: String,
    ): JsonObject {
        heartbeat(leaseFor(taskId, runId, epoch))
        val claim = claimCommand(commandId)
        ensure(claim.str("runId") == runId && claim.str("epoch") == epoch) {
            "control claim mismatch for $commandId: expected run $runId/epoch $epoch, got $claim"
        }
        return claim
    }

    private suspend fun claimControl(
        taskId: String,
        runId: String,
        epoch: String,
        commandId: String,
        status: String,
        reason: String? = null,
    ): JsonObject {
        val claim = claimControlOnly(taskId, runId, epoch, commandId)
        submitReceipt(claim, status, reason)
        return claim
    }

    private suspend fun consumeApproval(claim: JsonObject, approval: Approval) {
        val commandId = claim.str("commandId")
        val body = buildJsonObject {
            put("runId", claim.str("runId"))
            put("epoch", claim["epoch"]!!.jsonPrimitive.content.toInt())
            put("observedWorkspaceRev", "W0")
            put("boundDigest", approval.boundDigest)
            put("capabilityRef", capabilityRef)
        }
        val (status, payload) = coordinatorRequest(
            "POST",
            "/v1/commands/$commandId/consume",
            body,
            mapOf("Idempotency-Key" to nextKey("consume")),
        )
        ensure(status == 200) { "consume $commandId failed: HTTP $status $payload" }
    }

    private suspend fun holdTask(taskId: String, api: NodeClientApi) {
        val task = api.fetchTask(taskId)
        val (status, payload) = webRequest(
            "POST",
            "/api/v1/tasks/$taskId/hold",
            buildJsonObject {
                put("expectedTaskRev", task.rev)
                put("reason", "android live seed hold")
            },
            nextKey("hold"),
        )
        ensure(status == 200) { "hold $taskId failed: HTTP $status $payload" }
    }

    private suspend fun openCorrectionApproval(
        taskId: String,
        runId: String,
        epoch: String,
        api: NodeClientApi,
        preview: JsonObject? = null,
    ): String {
        holdTask(taskId, api)
        val task = api.fetchTask(taskId)
        val expiresAt = Instant.now().plus(15, ChronoUnit.MINUTES).truncatedTo(ChronoUnit.SECONDS).toString()
        val choices = listOf("CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL")
        val body = buildJsonObject {
            put("kind", "CORRECTION")
            put("decisionRef", "D1")
            put("expectedTaskRev", task.rev)
            put("choices", buildJsonArray { choices.forEach { add(JsonPrimitive(it)) } })
            put("expiresAt", expiresAt)
            putJsonObject("boundFacts") {
                put("taskId", taskId)
                put("runId", runId)
                put("nodeId", nodeId)
                put("epoch", epoch)
                put("goalVersion", task.goalVersion)
                put("planRef", "S1")
                put("workspaceRev", "W0")
                put("decisionRef", "D1")
                put("originalActionDigest", "sha256:original-action")
                put("replacementPlanDigest", "sha256:replacement-plan")
                put("capabilityRef", capabilityRef)
                put("allowedChoiceSet", buildJsonArray { choices.forEach { add(JsonPrimitive(it)) } })
                put("expiresAt", expiresAt)
                if (preview != null) {
                    ensure(preview.str("workspaceRev") == "W0") { "A1 preview workspaceRev must match boundFacts W0: $preview" }
                    put("preview", preview)
                }
            }
        }
        val (status, approval) = coordinatorRequest(
            "POST",
            "/v1/runs/$runId/approvals",
            body,
            mapOf("Idempotency-Key" to nextKey("open-approval")),
        )
        ensure(status == 201) { "open CORRECTION approval failed: HTTP $status $approval" }
        return approval.str("approvalId")
    }

    private suspend fun openFinalApproval(
        taskId: String,
        runId: String,
        api: NodeClientApi,
        preview: JsonObject? = null,
    ): String {
        val task = api.fetchTask(taskId)
        val assertion = buildJsonObject {
            put("assertionId", "AC01")
            put("inputsDigest", "sha256:inputs")
            put("expected", "PASS")
            put("actual", "PASS")
            put("status", "PASS")
            put("source", "INDEPENDENT_VERIFIER")
            put("evidenceRef", "evidence:AC01")
            put("verifierVersion", "verifier@1.0.0")
        }
        val body = buildJsonObject {
            put("workspaceRev", "W1")
            put("goalVersion", task.goalVersion)
            put("planRef", "S1")
            put("bundleRef", "B1")
            putJsonArray("assertionResults") { add(assertion) }
            put("artifactRef", "artifact:W1")
            if (preview != null) {
                ensure(preview.str("workspaceRev") == "W1") { "E2 preview workspaceRev must match W1: $preview" }
                put("workspacePreview", preview)
            }
        }
        val (status, bundle) = coordinatorRequest(
            "POST",
            "/v1/runs/$runId/bundles",
            body,
            mapOf("Idempotency-Key" to nextKey("bundle")),
        )
        ensure(status == 201) { "submit E2 bundle failed: HTTP $status $bundle" }
        ensure(bundle["acceptanceEligible"]?.jsonPrimitive?.content == "true") { "bundle was not acceptance-eligible: $bundle" }
        val approvalId = bundle["approvalId"]?.takeIf { it !is JsonNull }?.jsonPrimitive?.content
        return approvalId ?: throw AssertionError("eligible bundle did not create a FINAL approval: $bundle")
    }

    private suspend fun storeManifest(
        runId: String,
        goalVersion: String,
        tokenValue: Int,
        p0Digest: String,
    ): JsonObject {
        val manifest = buildJsonObject {
            put("goalVersion", goalVersion)
            put("planRef", "S1")
            put("p0Digest", p0Digest)
            putJsonArray("includedEvidence") {
                add(
                    buildJsonObject {
                        put("kind", "GOAL")
                        put("ref", "goal:web/index.html")
                        put("digest", "sha256:goal")
                    },
                )
                add(
                    buildJsonObject {
                        put("kind", "CONSTRAINT")
                        put("ref", "constraint:allow")
                        put("digest", "sha256:constraint")
                    },
                )
            }
            putJsonArray("omittedEntries") {
                add(
                    buildJsonObject {
                        put("ref", "history:1")
                        put("reason", "BUDGET")
                    },
                )
            }
            putJsonArray("summarySources") {
                add(
                    buildJsonObject {
                        put("ref", "summary:1")
                        put("digest", "sha256:summary")
                    },
                )
            }
            putJsonObject("renderer") {
                put("name", "android-live-renderer")
                put("version", "1.0.0")
            }
            putJsonObject("tokenEstimate") {
                put("method", "heuristic")
                put("value", tokenValue)
            }
        }
        val body = buildJsonObject { put("manifest", manifest) }
        val (status, stored) = coordinatorRequest(
            "POST",
            "/v1/runs/$runId/context-manifests",
            body,
            mapOf("Idempotency-Key" to nextKey("manifest")),
        )
        ensure(status == 201) { "store context manifest for $runId failed: HTTP $status $stored" }
        ensure(stored.str("goalVersion") == goalVersion && stored.str("runId") == runId) {
            "stored manifest run/goal mismatch: $stored"
        }
        ensure(stored.str("manifestDigest").startsWith("sha256:")) { "stored manifest digest missing: $stored" }
        return stored
    }

    // -- approval preview + steer seeding helpers ---------------------------

    private fun sha256Hex(bytes: ByteArray): String =
        MessageDigest.getInstance("SHA-256").digest(bytes)
            .joinToString("") { byte -> "%02x".format(byte) }

    private fun sha256Hex(text: String): String = sha256Hex(text.toByteArray(Charsets.UTF_8))

    /** Node-marked workspace-bundle upload (source node only). */
    private suspend fun uploadBundle(
        takeoverId: String,
        archive: ByteArray,
        digest: String,
        nodeId: String,
    ): Pair<Int, JsonObject> = coordinatorRequest(
        "POST",
        "/v1/takeovers/$takeoverId/workspace-bundle",
        buildJsonObject {
            put("format", "tar.gz")
            put("digest", digest)
            put("size", archive.size)
            put("archiveBase64", Base64.getEncoder().encodeToString(archive))
        },
        mapOf("X-Node-Id" to nodeId),
    )

    /** Node-marked workspace-bundle download (target node only). */
    private suspend fun downloadBundle(
        takeoverId: String,
        nodeId: String,
    ): Pair<Int, JsonObject> = coordinatorRequest(
        "GET",
        "/v1/takeovers/$takeoverId/workspace-bundle",
        null,
        mapOf("X-Node-Id" to nodeId),
    )

    /** Preview digest matching coordinator `_workspace_preview_digest` (excludes generatedAt/previewDigest). */
    private fun previewDigestOf(preview: JsonObject): String {
        val covered = JsonObject(preview.filterKeys { it != "generatedAt" && it != "previewDigest" })
        return "sha256:" + sha256Hex(MutationSupport.canonicalJson(covered))
    }

    /** Realistic bounded WorkspacePreview fixture for A1 and E2 live seeding. */
    private fun workspacePreviewObject(workspaceRev: String): JsonObject {
        val base = buildJsonObject {
            put("schemaVersion", "1")
            put("workspaceRev", workspaceRev)
            put("baselineDigest", "sha256:baseline-live")
            put("generatedAt", "2026-12-23T09:30:00Z")
            putJsonArray("files") {
                add(
                    buildJsonObject {
                        put("path", "web/index.html")
                        put("status", "MODIFIED")
                        put("additions", 12)
                        put("deletions", 4)
                        put("binary", false)
                        put("protected", false)
                        put("outsideAllow", false)
                        put("truncated", false)
                        put("diff", "@@ -1 +1 @@\n-<title>Old</title>\n+<title>New timeline</title>\n")
                    },
                )
                add(
                    buildJsonObject {
                        put("path", "ac/store.py")
                        put("status", "DELETED")
                        put("additions", 0)
                        put("deletions", 20)
                        put("binary", false)
                        put("protected", true)
                        put("outsideAllow", true)
                        put("truncated", true)
                    },
                )
                add(
                    buildJsonObject {
                        put("path", "assets/report.bin")
                        put("status", "ADDED")
                        put("additions", 0)
                        put("deletions", 0)
                        put("binary", true)
                        put("protected", false)
                        put("outsideAllow", false)
                        put("truncated", false)
                    },
                )
            }
            put("fileCount", 3)
            put("truncated", false)
            put("redactions", 1)
        }
        return buildJsonObject {
            base.forEach { (key, value) -> put(key, value) }
            put("previewDigest", previewDigestOf(base))
        }
    }

    /** Raw STEER_RUN probe bypassing client-side gating (server conflict tests). */
    private suspend fun rawSteer(
        task: TaskDetail,
        instruction: String,
        reason: String,
        expectedRev: String = task.rev,
        runId: String = task.currentRunId!!,
        epoch: String = task.currentRunEpoch!!,
        key: String = nextKey("raw-steer"),
    ): Pair<Int, JsonObject> = webRequest(
        "POST",
        "/api/v1/tasks/${task.taskId}/commands",
        buildJsonObject {
            put("expectedTaskRev", expectedRev)
            put("runId", runId)
            put("epoch", epoch)
            put("kind", "STEER_RUN")
            put("instruction", instruction)
            put("reason", reason)
        },
        key,
    )

    /** Raw P6 same-node takeover probe bypassing client-side gating. */
    private suspend fun rawTakeover(
        task: TaskDetail,
        reason: String,
        expectedRev: String = task.rev,
        runId: String = task.currentRunId ?: "",
        epoch: String = task.currentRunEpoch ?: "",
        targetNodeId: String? = null,
        key: String = nextKey("raw-takeover"),
    ): Pair<Int, JsonObject> = rawTakeover(
        taskId = task.taskId,
        expectedRev = expectedRev,
        runId = runId,
        epoch = epoch,
        reason = reason,
        targetNodeId = targetNodeId,
        key = key,
    )

    private suspend fun rawTakeover(
        taskId: String,
        expectedRev: String,
        runId: String,
        epoch: String,
        reason: String,
        targetNodeId: String? = null,
        key: String = nextKey("raw-takeover"),
    ): Pair<Int, JsonObject> = webRequest(
        "POST",
        "/api/v1/tasks/$taskId/takeover",
        buildJsonObject {
            put("expectedTaskRev", expectedRev)
            put("runId", runId)
            put("epoch", epoch)
            put("reason", reason)
            if (targetNodeId != null) put("targetNodeId", targetNodeId)
        },
        key,
    )

    /** Raw P6 probe as another dev actor (F25 creator-only FORBIDDEN). */
    private suspend fun rawTakeoverAs(
        actorName: String,
        taskId: String,
        expectedRev: String,
        runId: String,
        epoch: String,
        reason: String,
        key: String = nextKey("raw-takeover-other"),
    ): Pair<Int, JsonObject> {
        val response = transport.send(
            HttpRequest(
                method = "POST",
                url = baseUrl + "/api/v1/tasks/$taskId/takeover",
                headers = linkedMapOf(
                    "Accept" to "application/json",
                    "Content-Type" to "application/json",
                    "X-Actor" to actorName,
                    "Idempotency-Key" to key,
                ),
                body = buildJsonObject {
                    put("expectedTaskRev", expectedRev)
                    put("runId", runId)
                    put("epoch", epoch)
                    put("reason", reason)
                }.toString().toByteArray(Charsets.UTF_8),
            ),
        )
        return response.statusCode to jsonObject(response)
    }

    /** Raw P6 probe with a node marker: user-only endpoint rejects it with NODE_FORBIDDEN. */
    private suspend fun rawTakeoverWithNodeHeader(
        taskId: String,
        expectedRev: String,
        runId: String,
        epoch: String,
        reason: String,
    ): Pair<Int, JsonObject> = coordinatorRequest(
        "POST",
        "/v1/tasks/$taskId/takeover",
        buildJsonObject {
            put("expectedTaskRev", expectedRev)
            put("runId", runId)
            put("epoch", epoch)
            put("reason", reason)
        },
        mapOf(
            "X-Actor" to actor,
            "Idempotency-Key" to nextKey("raw-takeover-node-header"),
            "X-Node-Id" to nodeId,
        ),
    )

    private suspend fun getCommand(commandId: String): JsonObject {
        val (status, payload) = coordinatorRequest("GET", "/v1/commands/$commandId")
        ensure(status == 200) { "get command $commandId failed: HTTP $status $payload" }
        return payload
    }

    // -- client drive helpers ----------------------------------------------

    private fun config(): ClientConfiguration = ClientConfiguration(
        baseUrl = baseUrl!!,
        identityMode = IdentityMode.DEV,
        devActor = actor,
        projectId = project,
        refreshSeconds = 2,
    )

    private fun makeController(): ClientController = ClientController(
        settingsStore = InMemoryClientSettingsStore(config()),
        transportFactory = { transport },
        clock = { System.currentTimeMillis() },
    )

    private fun makeApi(): NodeClientApi = NodeClientApi(
        configuration = com.agentconsistency.nodeclient.core.config.ClientConfigurationResolver().resolve(config()).configuration!!,
        identity = ClientIdentity.Dev(actor),
        transport = transport,
    )

    private fun apiFor(actorName: String): NodeClientApi {
        val configuration = com.agentconsistency.nodeclient.core.config.ClientConfigurationResolver()
            .resolve(config().copy(devActor = actorName))
            .configuration
            ?: error("invalid config for $actorName")
        return NodeClientApi(configuration, ClientIdentity.Dev(actorName), transport)
    }

    private suspend fun createRunningTask(
        controller: ClientController,
        label: String,
    ): Triple<String, String, String> {
        val draft = TaskCreateDraft.sample(
            projectId = project,
            nodeId = nodeId,
            harness = "codex",
            capabilityRef = capabilityRef,
        )
        val result = controller.createTask(draft)
        ensure(result is CreateResult.Success) { "create task ($label) failed: $result" }
        val accepted = (result as CreateResult.Success).created.accepted
        val claim = claimStartRun(accepted.taskId, accepted.commandId)
        val runId = claim.str("runId")
        val epoch = claim.str("epoch")
        controller.refreshAll()
        val detail = controller.state.value.taskDetail
        ensure(detail != null && detail.taskId == accepted.taskId && detail.phase == "RUNNING") {
            "task ${accepted.taskId} ($label) not RUNNING after START_RUN receipt: $detail"
        }
        ensure(detail!!.currentRunId == runId && detail.currentRunEpoch == epoch) {
            "task ${accepted.taskId} run/epoch mismatch: ${detail.currentRunId}/${detail.currentRunEpoch} vs $runId/$epoch"
        }
        return Triple(accepted.taskId, runId, epoch)
    }

    private suspend fun rawDecision(approval: Approval, choice: String): Pair<Int, JsonObject> = webRequest(
        "POST",
        "/api/v1/approvals/${approval.approvalId}/decisions",
        buildJsonObject {
            put("choice", choice)
            put("expectedTaskRev", approval.taskRev)
            put("expectedApprovalRev", approval.approvalRev)
            put("boundDigest", approval.boundDigest)
            put("reason", "android live raw $choice")
        },
        nextKey("raw-decision"),
    )

    private suspend fun rawControl(task: TaskDetail, kind: String, reason: String): Pair<Int, JsonObject> = webRequest(
        "POST",
        "/api/v1/tasks/${task.taskId}/commands",
        buildJsonObject {
            put("expectedTaskRev", task.rev)
            put("runId", task.currentRunId!!)
            put("epoch", task.currentRunEpoch!!)
            put("kind", kind)
            put("reason", reason)
        },
        nextKey("raw-control"),
    )

    @Test
    fun liveDevStackScenario() = runBlocking {
        assumeTrue(
            "AC_ANDROID_LIVE_BASE_URL / AC_ANDROID_LIVE_COORDINATOR_URL not set; skipping live dev-stack test",
            !baseUrl.isNullOrBlank() && !coordinatorUrl.isNullOrBlank(),
        )
        val api = makeApi()
        val controller = makeController()

        // 1. Identity, health, node self-registration.
        controller.start()
        var state = controller.state.value
        // In dev mode the web client reports mode=dev and leaves the actor to the
        // caller (X-Actor); the app validates it sent the configured actor itself.
        ensure(state.identityInfo?.mode == "dev" && state.identityInfo?.isTrusted == false) {
            "dev identity mismatch: ${state.identityInfo}"
        }
        ensure(state.tasksError == null) { "initial task list failed: ${state.tasksError}" }
        ensure(api.fetchHealth().isHealthy) { "health check failed" }
        heartbeat(null)
        val nodes = api.fetchNodes()
        ensure(nodes.any { it.nodeId == nodeId && it.reportedHarness == "codex" }) {
            "node $nodeId not self-registered in project $project: $nodes"
        }
        // PR1 project registry: the seeded P9 node project is discoverable through
        // the browser-facing GET /api/v1/projects and the controller state.
        controller.loadProjects()
        state = controller.state.value
        ensure(state.projectsError == null) { "project discovery failed: ${state.projectsError}" }
        val discovered = state.projects.firstOrNull { it.projectId == project }
        ensure(discovered != null) {
            "project $project missing from GET /api/v1/projects: ${state.projects.map { it.projectId }}"
        }
        ensure(discovered!!.displayLabel.isNotBlank()) {
            "project $project display label mismatch: '${discovered.displayLabel}'"
        }
        ensure(discovered.nodeCount >= 1 && discovered.onlineNodeCount >= 1) {
            "project $project node counts not populated: ${discovered.onlineNodeCount}/${discovered.nodeCount}"
        }
        println("PASS live identity/health/nodes: actor=$actor project=$project node=$nodeId")
        println(
            "PASS live project registry: project=$project name=${discovered.displayLabel} " +
                "registered=${discovered.registered} nodes=${discovered.onlineNodeCount}/${discovered.nodeCount}",
        )

        // 2. P2 create + START_RUN + list/detail.
        val (basicTaskId, basicRunId, _) = createRunningTask(controller, "basic")
        state = controller.state.value
        ensure(state.tasks.any { it.taskId == basicTaskId }) { "created task missing from list: ${state.tasks.map { it.taskId }}" }
        ensure(state.taskDetail?.taskId == basicTaskId && state.taskDetail?.phase == "RUNNING") {
            "detail after create/start mismatch: ${state.taskDetail}"
        }
        println("PASS live create/START_RUN: task=$basicTaskId run=$basicRunId phase=RUNNING")

        // 3. CORRECTION / CORRECT with list enrichment, guidance and no-optimistic state.
        val (correctTaskId, correctRunId, correctEpoch) = createRunningTask(controller, "correct")
        val correctApprovalId = openCorrectionApproval(correctTaskId, correctRunId, correctEpoch, api)
        controller.refreshAll()
        state = controller.state.value
        var detail = assertNotNull(state.taskDetail)
        ensure(detail.taskId == correctTaskId && detail.phase == "WAITING_DECISION") {
            "CORRECT seed not WAITING_DECISION: ${detail.phase}"
        }
        val row = state.tasks.first { it.taskId == correctTaskId }
        ensure(row.pendingApprovalCount == 1 && row.hasActionableApproval) {
            "list row should show one actionable pending approval: pending=${row.pendingApprovalCount} actionable=${row.hasActionableApproval}"
        }
        val correctApproval = detail.approvals.first { it.approvalId == correctApprovalId }
        ensure(correctApproval.isExecutable) { "CORRECTION approval not executable: $correctApproval" }
        ensure(TaskPresentation.guidance(detail).title == "Action needed") {
            "guidance should be Action needed: ${TaskPresentation.guidance(detail)}"
        }
        ensure(ApprovalPlanner.options(correctApproval).map { it.choice } == listOf("CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL")) {
            "CORRECTION choices mismatch: ${ApprovalPlanner.options(correctApproval).map { it.choice }}"
        }
        controller.decide(correctApproval, "CORRECT", "android live approval")
        state = controller.state.value
        ensure(state.decisionBanner?.title == "Correction approved") { "CORRECT banner mismatch: ${state.decisionBanner}" }
        detail = assertNotNull(state.taskDetail)
        ensure(detail.phase == "CORRECTING") { "CORRECT authoritative phase ${detail.phase} != CORRECTING" }
        val decidedCorrect = detail.approvals.first { it.approvalId == correctApprovalId }
        ensure(decidedCorrect.state == "DECIDED" && decidedCorrect.choice == "CORRECT") {
            "approval not DECIDED/CORRECT: ${decidedCorrect.state}/${decidedCorrect.choice}"
        }
        ensure(state.tasks.first { it.taskId == correctTaskId }.pendingApprovalCount == 0) {
            "list should show 0 pending approvals after CORRECT"
        }
        // A second decision on the stale snapshot is rejected locally and never flipped optimistically.
        val localRetry = runCatching { ApprovalPlanner.buildRequest(decidedCorrect, "CORRECT") }.exceptionOrNull()
        ensure(localRetry is com.agentconsistency.nodeclient.core.api.ClientError && localRetry.code == "APPROVAL_FINAL") {
            "double decision should be locally rejected with APPROVAL_FINAL, got $localRetry"
        }
        println("PASS live decision CORRECTION/CORRECT: task=$correctTaskId phase=${detail.phase}")

        // 4. Stale decision snapshot: server rejects, controller shows error and refreshes.
        val (staleTaskId, staleRunId, staleEpoch) = createRunningTask(controller, "stale")
        val staleApprovalId = openCorrectionApproval(staleTaskId, staleRunId, staleEpoch, api)
        controller.refreshDetail(staleTaskId)
        val staleSnapshot = assertNotNull(controller.state.value.taskDetail)
            .approvals.first { it.approvalId == staleApprovalId }
        ensure(staleSnapshot.isExecutable) { "stale snapshot not executable" }
        val (rawStatus, rawPayload) = rawDecision(staleSnapshot, "REQUEST_REVISION")
        ensure(rawStatus == 200) { "raw REQUEST_REVISION decision failed: HTTP $rawStatus $rawPayload" }
        controller.decide(staleSnapshot, "CORRECT", "stale probe")
        state = controller.state.value
        ensure(state.decisionBanner == null) { "stale decision must not show a success banner: ${state.decisionBanner}" }
        ensure(state.actionError?.title == "Decision not recorded") { "stale decision error missing: ${state.actionError}" }
        // The coordinator rejects a stale snapshot with 409 APPROVAL_FINAL (approval
        // already decided) or REV_CONFLICT (task rev changed); both are explicit.
        ensure(
            state.actionError!!.message.contains("APPROVAL_FINAL") ||
                state.actionError!!.message.contains("REV_CONFLICT") ||
                state.actionError!!.message.contains("CONFLICT"),
        ) {
            "stale decision error should mention the conflict: ${state.actionError}"
        }
        val refreshedStale = assertNotNull(state.taskDetail)
        ensure(refreshedStale.phase == "WAITING_DECISION") { "stale task phase changed unexpectedly: ${refreshedStale.phase}" }
        val staleApprovalAfter = refreshedStale.approvals.first { it.approvalId == staleApprovalId }
        ensure(staleApprovalAfter.state == "DECIDED" && staleApprovalAfter.choice == "REQUEST_REVISION") {
            "approval should reflect the earlier REQUEST_REVISION: ${staleApprovalAfter.state}/${staleApprovalAfter.choice}"
        }
        println("PASS live stale decision rejected: task=$staleTaskId error=${state.actionError!!.message.take(60)}")

        // 5. CORRECTION / REPLAN: WAITING_DECISION + REQUEST_REPLAN control, node APPLIED keeps WAITING_DECISION.
        val (replanTaskId, replanRunId, replanEpoch) = createRunningTask(controller, "replan")
        val replanApprovalId = openCorrectionApproval(replanTaskId, replanRunId, replanEpoch, api)
        controller.refreshDetail(replanTaskId)
        detail = assertNotNull(controller.state.value.taskDetail)
        val replanApproval = detail.approvals.first { it.approvalId == replanApprovalId }
        controller.decide(replanApproval, "REPLAN", "android live replan")
        state = controller.state.value
        ensure(state.decisionBanner?.title == "Replan recorded") { "REPLAN banner mismatch: ${state.decisionBanner}" }
        detail = assertNotNull(state.taskDetail)
        ensure(detail.phase == "WAITING_DECISION") { "REPLAN phase ${detail.phase} != WAITING_DECISION" }
        var control = assertNotNull(detail.latestControlCommand)
        ensure(control.kind == "REQUEST_REPLAN" && control.status == "PENDING" && control.expectedPhase == "WAITING_DECISION") {
            "REPLAN control mismatch: $control"
        }
        ensure(TaskPresentation.controlSummary(detail)?.tone == PresentationTone.PENDING) {
            "replan command summary should be pending: ${TaskPresentation.controlSummary(detail)}"
        }
        val decidedReplan = detail.approvals.first { it.approvalId == replanApprovalId }
        ensure(decidedReplan.state == "DECIDED" && decidedReplan.choice == "REPLAN") {
            "REPLAN should mark its approval DECIDED/REPLAN: ${decidedReplan.state}/${decidedReplan.choice}"
        }
        claimControl(replanTaskId, replanRunId, replanEpoch, control.commandId, "APPLIED", "android live replan applied")
        controller.refreshDetail(replanTaskId)
        detail = assertNotNull(controller.state.value.taskDetail)
        control = assertNotNull(detail.latestControlCommand)
        ensure(detail.phase == "WAITING_DECISION" && control.status == "APPLIED") {
            "REPLAN APPLIED should keep WAITING_DECISION: phase=${detail.phase} control=$control"
        }
        ensure(TaskPresentation.guidance(detail).message.contains("P3")) {
            "replan APPLIED guidance should point to P3: ${TaskPresentation.guidance(detail)}"
        }
        println("PASS live decision CORRECTION/REPLAN: task=$replanTaskId control=REQUEST_REPLAN->APPLIED phase=WAITING_DECISION")

        // 6. CORRECTION / CANCEL: STOPPING + approval-bound CANCEL_RUN; A4 consume then APPLIED -> CANCELLED.
        val (cancelTaskId, cancelRunId, cancelEpoch) = createRunningTask(controller, "cancel")
        val cancelApprovalId = openCorrectionApproval(cancelTaskId, cancelRunId, cancelEpoch, api)
        controller.refreshDetail(cancelTaskId)
        detail = assertNotNull(controller.state.value.taskDetail)
        val cancelApproval = detail.approvals.first { it.approvalId == cancelApprovalId }
        controller.decide(cancelApproval, "CANCEL", "android live cancel")
        state = controller.state.value
        ensure(state.decisionBanner?.title == "Cancel requested") { "CANCEL banner mismatch: ${state.decisionBanner}" }
        ensure(!state.decisionBanner!!.title.contains("cancelled", ignoreCase = true)) {
            "CANCEL banner must not claim cancellation: ${state.decisionBanner}"
        }
        ensure(state.decisionBanner!!.message.contains("not cancelled yet")) {
            "CANCEL banner should say not cancelled yet: ${state.decisionBanner}"
        }
        detail = assertNotNull(state.taskDetail)
        ensure(detail.phase == "STOPPING") { "CANCEL phase ${detail.phase} != STOPPING" }
        control = assertNotNull(detail.latestControlCommand)
        ensure(control.kind == "CANCEL_RUN" && control.status == "PENDING") { "CANCEL control mismatch: $control" }
        ensure(TaskPresentation.guidance(detail).tone == PresentationTone.PENDING) {
            "STOPPING guidance should be pending, not success: ${TaskPresentation.guidance(detail)}"
        }
        val decidedCancel = detail.approvals.first { it.approvalId == cancelApprovalId }
        // The approval-bound CANCEL_RUN must be claimed and A4-consumed before its
        // receipt is accepted (the node confirms the idle stop directly).
        val cancelClaim = claimControlOnly(cancelTaskId, cancelRunId, cancelEpoch, control.commandId)
        consumeApproval(cancelClaim, decidedCancel)
        submitReceipt(cancelClaim, "APPLIED", "android live idle cancel applied")
        controller.refreshDetail(cancelTaskId)
        detail = assertNotNull(controller.state.value.taskDetail)
        ensure(detail.phase == "CANCELLED") { "APPLIED cancel receipt should confirm CANCELLED, got ${detail.phase}" }
        ensure(detail.latestControlCommand?.status == "APPLIED") { "CANCEL control should be APPLIED: ${detail.latestControlCommand}" }
        ensure(TaskPresentation.guidance(detail).title == "Cancelled") { "guidance should confirm Cancelled: ${TaskPresentation.guidance(detail)}" }
        ensure(ControlPlanner.options(detail).isEmpty()) { "no controls should be offered after CANCELLED" }
        println("PASS live decision CORRECTION/CANCEL: task=$cancelTaskId STOPPING->CANCELLED control=CANCEL_RUN/APPLIED")

        // 7. FINAL / ACCEPT -> DONE and FINAL / RETURN -> RUNNING.
        val (acceptTaskId, acceptRunId, _) = createRunningTask(controller, "accept")
        val acceptApprovalId = openFinalApproval(acceptTaskId, acceptRunId, api)
        controller.refreshDetail(acceptTaskId)
        detail = assertNotNull(controller.state.value.taskDetail)
        ensure(detail.phase == "AWAITING_ACCEPTANCE") { "FINAL seed phase ${detail.phase} != AWAITING_ACCEPTANCE" }
        val acceptApproval = detail.approvals.first { it.approvalId == acceptApprovalId }
        ensure(ApprovalPlanner.options(acceptApproval).map { it.choice } == listOf("ACCEPT", "RETURN")) {
            "FINAL choices mismatch: ${ApprovalPlanner.options(acceptApproval).map { it.choice }}"
        }
        controller.decide(acceptApproval, "ACCEPT", "android live accept")
        state = controller.state.value
        ensure(state.decisionBanner?.title == "Accepted — task DONE") { "ACCEPT banner mismatch: ${state.decisionBanner}" }
        detail = assertNotNull(state.taskDetail)
        ensure(detail.phase == "DONE") { "ACCEPT phase ${detail.phase} != DONE" }
        ensure(TaskPresentation.guidance(detail).title == "Done") { "guidance should be Done: ${TaskPresentation.guidance(detail)}" }
        println("PASS live decision FINAL/ACCEPT: task=$acceptTaskId phase=DONE")

        val (returnTaskId, returnRunId, _) = createRunningTask(controller, "return")
        val returnApprovalId = openFinalApproval(returnTaskId, returnRunId, api)
        controller.refreshDetail(returnTaskId)
        detail = assertNotNull(controller.state.value.taskDetail)
        val returnApproval = detail.approvals.first { it.approvalId == returnApprovalId }
        controller.decide(returnApproval, "RETURN", "android live return")
        state = controller.state.value
        ensure(state.decisionBanner?.title == "Returned for revision") { "RETURN banner mismatch: ${state.decisionBanner}" }
        detail = assertNotNull(state.taskDetail)
        ensure(detail.phase == "RUNNING") { "RETURN phase ${detail.phase} != RUNNING" }
        ensure(detail.latestControlCommand == null) { "RETURN should not expose a control command: ${detail.latestControlCommand}" }
        println("PASS live decision FINAL/RETURN: task=$returnTaskId phase=RUNNING")

        // 8. P4 REQUEST_STOP: 202 queued, degraded UNSUPPORTED, STOPPING retry, APPLIED -> CANCELLED.
        val (p4TaskId, p4RunId, p4Epoch) = createRunningTask(controller, "p4-stop")
        detail = assertNotNull(controller.state.value.taskDetail)
        ensure(ControlPlanner.options(detail).map { it.kind } == listOf(ControlKind.REQUEST_STOP, ControlKind.CANCEL_RUN)) {
            "RUNNING controls mismatch: ${ControlPlanner.options(detail).map { it.kind }}"
        }
        controller.requestControl(detail, ControlKind.REQUEST_STOP)
        state = controller.state.value
        ensure(state.controlBanner?.title == "Stop requested") { "STOP banner mismatch: ${state.controlBanner}" }
        ensure(state.controlBanner!!.message.contains("NOT cancelled yet")) {
            "STOP banner must not claim cancellation: ${state.controlBanner}"
        }
        detail = assertNotNull(state.taskDetail)
        ensure(detail.phase == "STOPPING") { "STOP phase ${detail.phase} != STOPPING" }
        val firstControl = assertNotNull(detail.latestControlCommand)
        ensure(firstControl.kind == "REQUEST_STOP" && firstControl.status == "PENDING") { "first control mismatch: $firstControl" }
        ensure(ControlPlanner.options(detail).isEmpty() && ControlPlanner.retryableStoppingContext(detail) == null) {
            "retry must not be offered while the control is PENDING"
        }
        val (inProgressStatus, inProgressPayload) = rawControl(detail, "REQUEST_STOP", "android live in-flight retry probe")
        ensure(inProgressStatus == 409 && inProgressPayload["code"]?.jsonPrimitive?.content == "CONTROL_IN_PROGRESS") {
            "server should reject retry while PENDING: HTTP $inProgressStatus $inProgressPayload"
        }
        claimControl(p4TaskId, p4RunId, p4Epoch, firstControl.commandId, "UNSUPPORTED", "android live: no native cancel")
        controller.refreshDetail(p4TaskId)
        detail = assertNotNull(controller.state.value.taskDetail)
        ensure(detail.phase == "STOPPING" && detail.latestControlCommand?.status == "UNSUPPORTED") {
            "degraded stop must stay STOPPING/UNSUPPORTED: phase=${detail.phase} control=${detail.latestControlCommand}"
        }
        ensure(detail.latestControlCommand?.nativeReceipt?.reason == "android live: no native cancel") {
            "degraded receipt reason missing: ${detail.latestControlCommand?.nativeReceipt}"
        }
        val retryOptions = ControlPlanner.options(detail)
        ensure(retryOptions.map { it.kind } == listOf(ControlKind.REQUEST_STOP, ControlKind.CANCEL_RUN) && retryOptions.all { it.isRetry }) {
            "STOPPING degraded should offer retry stop/cancel: $retryOptions"
        }
        ensure(TaskPresentation.guidance(detail).message.contains("Retry stop/cancel is available below.")) {
            "STOPPING degraded guidance should mention retry: ${TaskPresentation.guidance(detail)}"
        }
        val revBeforeRetry = detail.rev.toInt()
        controller.requestControl(detail, ControlKind.REQUEST_STOP, retry = true)
        state = controller.state.value
        ensure(state.controlBanner?.title == "Stop requested") { "retry banner mismatch: ${state.controlBanner}" }
        detail = assertNotNull(state.taskDetail)
        ensure(detail.phase == "STOPPING") { "retry must keep STOPPING: ${detail.phase}" }
        val retryControl = assertNotNull(detail.latestControlCommand)
        ensure(retryControl.commandId != firstControl.commandId && retryControl.status == "PENDING") {
            "retry should queue a fresh PENDING control: first=${firstControl.commandId} retry=$retryControl"
        }
        ensure(detail.rev.toInt() == revBeforeRetry + 1) {
            "retry should bump task rev: $revBeforeRetry -> ${detail.rev}"
        }
        claimControl(p4TaskId, p4RunId, p4Epoch, retryControl.commandId, "APPLIED", "android live: stop applied")
        controller.refreshDetail(p4TaskId)
        detail = assertNotNull(controller.state.value.taskDetail)
        ensure(detail.phase == "CANCELLED" && detail.latestControlCommand?.status == "APPLIED") {
            "APPLIED retry receipt should confirm CANCELLED: phase=${detail.phase} control=${detail.latestControlCommand}"
        }
        ensure(TaskPresentation.guidance(detail).title == "Cancelled") { "CANCELLED guidance mismatch: ${TaskPresentation.guidance(detail)}" }
        ensure(ControlPlanner.options(detail).isEmpty()) { "no controls after CANCELLED" }
        val lateRetry = runCatching {
            ControlPlanner.plan(detail, ControlKind.REQUEST_STOP, retry = true)
        }.exceptionOrNull()
        ensure(lateRetry is com.agentconsistency.nodeclient.core.api.ClientError && lateRetry.code == "INVALID_TASK_STATE") {
            "local retry after CANCELLED should be INVALID_TASK_STATE, got $lateRetry"
        }
        println("PASS live P4 stop/retry: task=$p4TaskId ${firstControl.commandId} PENDING->UNSUPPORTED -> retry ${retryControl.commandId} PENDING->APPLIED phase=CANCELLED")

        // 9. P4 REQUEST_REPLAN from HOLDING, node APPLIED keeps WAITING_DECISION.
        val (p4ReplanTaskId, p4ReplanRunId, p4ReplanEpoch) = createRunningTask(controller, "p4-replan")
        holdTask(p4ReplanTaskId, api)
        controller.refreshDetail(p4ReplanTaskId)
        detail = assertNotNull(controller.state.value.taskDetail)
        ensure(detail.phase == "HOLDING") { "P4 replan seed phase ${detail.phase} != HOLDING" }
        ensure(ControlPlanner.options(detail).map { it.kind }.contains(ControlKind.REQUEST_REPLAN)) {
            "HOLDING controls should include REQUEST_REPLAN: ${ControlPlanner.options(detail).map { it.kind }}"
        }
        controller.requestControl(detail, ControlKind.REQUEST_REPLAN)
        state = controller.state.value
        ensure(state.controlBanner?.title == "Replan requested") { "P4 replan banner mismatch: ${state.controlBanner}" }
        ensure(state.controlBanner!!.message.contains("WAITING_DECISION") && state.controlBanner!!.message.contains("P3")) {
            "P4 replan banner should mention WAITING_DECISION and P3: ${state.controlBanner}"
        }
        detail = assertNotNull(state.taskDetail)
        ensure(detail.phase == "WAITING_DECISION") { "P4 replan phase ${detail.phase} != WAITING_DECISION" }
        val replanControl = assertNotNull(detail.latestControlCommand)
        ensure(replanControl.kind == "REQUEST_REPLAN" && replanControl.status == "PENDING") {
            "P4 replan control mismatch: $replanControl"
        }
        claimControl(p4ReplanTaskId, p4ReplanRunId, p4ReplanEpoch, replanControl.commandId, "APPLIED", "android live p4 replan applied")
        controller.refreshDetail(p4ReplanTaskId)
        detail = assertNotNull(controller.state.value.taskDetail)
        ensure(detail.phase == "WAITING_DECISION" && detail.latestControlCommand?.status == "APPLIED") {
            "P4 replan APPLIED should keep WAITING_DECISION: phase=${detail.phase} control=${detail.latestControlCommand}"
        }
        ensure(TaskPresentation.controlSummary(detail)?.tone == PresentationTone.SUCCESS) {
            "P4 replan APPLIED summary should be success: ${TaskPresentation.controlSummary(detail)}"
        }
        println("PASS live P4 replan: task=$p4ReplanTaskId control=${replanControl.commandId}/APPLIED phase=WAITING_DECISION")

        // 10. P3 goal revision from HOLDING: FORBIDDEN/stale/wrong-parent probes,
        //     revision -> QUEUED, node-claimed run-2/epoch-2, E3 uploads and Q6 reads.
        val (p3TaskId, p3RunId, p3Epoch) = createRunningTask(controller, "p3-holding")
        val p3Run1Manifest = storeManifest(p3RunId, "1", 111, "sha256:p0-run-1")
        holdTask(p3TaskId, api)
        controller.refreshDetail(p3TaskId)
        var p3Detail = assertNotNull(controller.state.value.taskDetail)
        ensure(p3Detail.phase == "HOLDING") { "P3 seed phase ${p3Detail.phase} != HOLDING" }
        ensure(p3Detail.currentRunNodeId == nodeId) { "Q1 currentRunNodeId mismatch: ${p3Detail.currentRunNodeId} vs $nodeId" }
        ensure(p3Detail.latestHandoff == null && HandoffParser.decode(p3Detail) == HandoffState.Absent) {
            "first run must not expose latestHandoff: ${p3Detail.latestHandoff}"
        }
        ensure(GoalRevisionPlanner.canRevise(p3Detail)) { "HOLDING task should allow P3" }
        val p3Draft = GoalRevisionDraft.fromTask(p3Detail)
        ensure(p3Draft.expectedTaskRev == p3Detail.rev && p3Draft.parentGoalVersion == p3Detail.goalVersion) {
            "P3 draft snapshot mismatch: ${p3Draft.expectedTaskRev}/${p3Draft.parentGoalVersion} vs ${p3Detail.rev}/${p3Detail.goalVersion}"
        }
        ensure(!p3Draft.goalText.contains("\"digest\"")) { "P3 draft should not carry the old goal digest: ${p3Draft.goalText}" }

        // Another actor cannot revise somebody else's task (FORBIDDEN, no refresh).
        val otherActorApi = apiFor("actor:U8")
        val forbiddenError = runCatching {
            otherActorApi.reviseGoal(
                taskID = p3TaskId,
                request = GoalRevisionRequest(
                    expectedTaskRev = p3Draft.expectedTaskRev,
                    parentGoalVersion = p3Draft.parentGoalVersion,
                    goal = GoalText.parse(p3Draft.goalText),
                    reason = "android live other actor probe",
                ),
                idempotencyKey = "android-live-other-actor-goal",
            )
        }.exceptionOrNull()
        ensure(forbiddenError is ClientError && forbiddenError.code == "FORBIDDEN" && forbiddenError.status == 403) {
            "other actor P3 should fail with 403 FORBIDDEN, got $forbiddenError"
        }
        val forbiddenMapped = GoalRevisionPlanner.failure(forbiddenError as ClientError)
        ensure(!forbiddenMapped.shouldRefresh && forbiddenMapped.message.contains("FORBIDDEN")) {
            "FORBIDDEN mapping mismatch: $forbiddenMapped"
        }
        ensure(otherActorApi.fetchTask(p3TaskId).phase == "HOLDING") { "FORBIDDEN probe mutated the task" }

        // Stale task rev -> 409 REV_CONFLICT with refreshed snapshot; success banner must stay empty.
        val staleResult = controller.reviseGoal(
            p3Draft.copy(
                expectedTaskRev = (p3Detail.rev.toInt() - 1).toString(),
                reason = "android live stale rev probe",
            ),
        )
        ensure(staleResult is GoalRevisionResult.Failure) { "stale rev P3 should fail: $staleResult" }
        val staleFailure = staleResult as GoalRevisionResult.Failure
        ensure(staleFailure.failure.code == "REV_CONFLICT" && staleFailure.failure.shouldRefresh) {
            "stale rev P3 should be REV_CONFLICT: $staleFailure"
        }
        ensure(staleFailure.failure.message.contains("REV_CONFLICT")) { "stale rev message mismatch: ${staleFailure.failure.message}" }
        ensure(staleFailure.refreshedTask?.taskId == p3TaskId) { "stale conflict should return the refreshed snapshot: $staleFailure" }
        ensure(controller.state.value.goalBanner == null) { "stale P3 must not show a success banner" }

        // Wrong parent goal version -> 409 GOAL_VERSION_CONFLICT.
        val wrongParent = controller.reviseGoal(
            p3Draft.copy(parentGoalVersion = "99", reason = "android live wrong parent probe"),
        )
        ensure(
            wrongParent is GoalRevisionResult.Failure &&
                wrongParent.failure.code == "GOAL_VERSION_CONFLICT" &&
                wrongParent.failure.shouldRefresh,
        ) {
            "wrong parent P3 should be GOAL_VERSION_CONFLICT: $wrongParent"
        }
        ensure(controller.state.value.goalBanner == null) { "wrong-parent P3 must not show a success banner" }
        controller.refreshDetail(p3TaskId)
        val afterProbes = assertNotNull(controller.state.value.taskDetail)
        ensure(afterProbes.phase == "HOLDING" && afterProbes.goalVersion == "1" && afterProbes.rev == p3Detail.rev) {
            "failed P3 probes mutated the task: phase=${afterProbes.phase} goal=${afterProbes.goalVersion} rev=${afterProbes.rev}"
        }

        // Valid P3 revision: 202 accepted -> QUEUED, START_RUN queued, no run claimed yet.
        val revisedGoal = GoalText.parse(p3Draft.goalText).copy(instructionRef = "Android live revised goal for run 2")
        val validDraft = p3Draft.copy(reason = "android live P3 from HOLDING", goalText = GoalText.prettyJson(revisedGoal))
        val revisedResult = controller.reviseGoal(validDraft)
        ensure(revisedResult is GoalRevisionResult.Success) { "valid P3 from HOLDING failed: $revisedResult" }
        val p3Outcome = (revisedResult as GoalRevisionResult.Success).outcome
        ensure(p3Outcome.title == "Goal revised to v2" && p3Outcome.previousGoalVersion == "1") { "P3 outcome mismatch: $p3Outcome" }
        ensure(
            p3Outcome.message.contains("QUEUED") &&
                p3Outcome.message.contains("START_RUN command") &&
                p3Outcome.message.contains("queued"),
        ) {
            "P3 outcome should report a queued START_RUN: ${p3Outcome.message}"
        }
        ensure(!p3Outcome.message.lowercase().contains("run started")) {
            "P3 outcome must not claim a run started before the node claims START_RUN: ${p3Outcome.message}"
        }
        var p3State = controller.state.value
        ensure(p3State.goalBanner?.title == "Goal revised to v2") { "P3 banner missing: ${p3State.goalBanner}" }
        p3Detail = assertNotNull(p3State.taskDetail)
        ensure(p3Detail.phase == "QUEUED" && p3Detail.goalVersion == "2" && p3Detail.currentRunId == null) {
            "authoritative task after P3 mismatch: phase=${p3Detail.phase} goal=${p3Detail.goalVersion} run=${p3Detail.currentRunId}"
        }
        ensure(p3State.tasks.first { it.taskId == p3TaskId }.phase == "QUEUED") { "list should show task QUEUED after P3" }
        ensure(p3Detail.currentRunNodeId == null) { "QUEUED task should have no currentRunNodeId: ${p3Detail.currentRunNodeId}" }
        ensure(p3Detail.latestHandoff == null && HandoffParser.decode(p3Detail) == HandoffState.Absent) {
            "latestHandoff must be null while QUEUED after P3 (before the new run's START_RUN is claimed): ${p3Detail.latestHandoff}"
        }
        ensure(p3State.contextManifests.any { it.runId == p3RunId && it.goalVersion == "1" }) {
            "existing run-1 audit summary should still be visible after P3: ${p3State.contextManifests}"
        }
        val queuedProbe = controller.reviseGoal(GoalRevisionDraft.fromTask(p3Detail).copy(reason = "android live queued probe"))
        ensure(
            queuedProbe is GoalRevisionResult.Failure &&
                queuedProbe.failure.message.contains("HOLDING or WAITING_DECISION"),
        ) {
            "P3 in QUEUED should be locally rejected: $queuedProbe"
        }

        // The node claims the new START_RUN; run-2/epoch-2 exist only after this claim.
        val run2Claim = claimStartRun(p3TaskId, p3Outcome.accepted.commandId)
        val run2Id = run2Claim.str("runId")
        val run2Epoch = run2Claim.str("epoch")
        ensure(run2Id != p3RunId && run2Epoch == "2") {
            "P3 should start run-2/epoch-2: run=$run2Id epoch=$run2Epoch (run1=$p3RunId)"
        }
        controller.refreshAll()
        p3Detail = assertNotNull(controller.state.value.taskDetail)
        ensure(
            p3Detail.phase == "RUNNING" &&
                p3Detail.goalVersion == "2" &&
                p3Detail.currentRunId == run2Id &&
                p3Detail.currentRunEpoch == run2Epoch,
        ) {
            "authoritative task after run-2 claim mismatch: ${p3Detail.phase} goal=${p3Detail.goalVersion} run=${p3Detail.currentRunId}/${p3Detail.currentRunEpoch}"
        }
        ensure(p3Detail.currentRunNodeId == nodeId) { "run-2 currentRunNodeId mismatch: ${p3Detail.currentRunNodeId}" }
        val p3HandoffState = HandoffParser.decode(p3Detail)
        ensure(p3HandoffState is HandoffState.Available) { "P3 run-2 should expose Q1 latestHandoff: $p3HandoffState" }
        val p3Handoff = (p3HandoffState as HandoffState.Available).handoff
        ensure(p3Handoff.fromRunId == p3RunId && p3Handoff.fromEpoch == p3Epoch && p3Handoff.fromGoalVersion == "1") {
            "P3 handoff prior run mismatch: $p3Handoff"
        }
        ensure(p3Handoff.toRunId == run2Id && p3Handoff.toEpoch == run2Epoch && p3Handoff.toGoalVersion == "2") {
            "P3 handoff new run mismatch: $p3Handoff"
        }
        ensure(p3Handoff.priorWorkspaceRev == "—" && p3Handoff.priorApprovalCount == 0 && p3Handoff.priorApprovals.isEmpty()) {
            "P3 from HOLDING has no prior bundle/approval: ${p3Handoff.priorWorkspaceRev}/${p3Handoff.priorApprovalCount}"
        }
        ensure(p3Handoff.manifestCount == 1 && p3Handoff.manifestDigests == listOf(p3Run1Manifest.str("manifestDigest"))) {
            "P3 handoff prior manifest mismatch: count=${p3Handoff.manifestCount} digests=${p3Handoff.manifestDigests}"
        }
        ensure(
            p3Handoff.instructionRefs.prior.isNotBlank() &&
                p3Handoff.instructionRefs.new.contains("Android live revised goal for run 2") &&
                p3Handoff.instructionRefs.prior != p3Handoff.instructionRefs.new,
        ) {
            "P3 handoff instruction refs mismatch: ${p3Handoff.instructionRefs}"
        }
        ensure(p3Handoff.unresolvedEffects.isEmpty() && !p3Handoff.truncated && p3Handoff.warnings.isEmpty()) {
            "P3 handoff unexpected effects/truncation/warnings: effects=${p3Handoff.unresolvedEffects} truncated=${p3Handoff.truncated} warnings=${p3Handoff.warnings}"
        }
        ensure(p3Handoff.handoffId.startsWith("handoff-") && p3Handoff.createdAt.isNotBlank()) {
            "P3 handoff identity/timestamp mismatch: ${p3Handoff.handoffId}/${p3Handoff.createdAt}"
        }
        ensure(p3Handoff.handoffDigest.matches(Regex("^sha256:[0-9a-f]{64}$"))) { "P3 handoff digest malformed: ${p3Handoff.handoffDigest}" }
        ensure(HandoffParser.badges(p3Handoff).map { it.text } == listOf("$p3RunId → $run2Id", "approvals: 0", "manifests: 1")) {
            "P3 handoff badges mismatch: ${HandoffParser.badges(p3Handoff).map { it.text }}"
        }
        val p3HandoffRendered = (
            p3Handoff.toString() + "\n" +
                HandoffParser.summaryRows(p3Handoff).joinToString("\n") + "\n" +
                p3Handoff.warnings.joinToString("\n")
            )
        for (forbidden in listOf("goal:web/index.html", "constraint:allow", "history:1", "summary:1", "sha256:goal", "session-cookie", "Bearer")) {
            ensure(!p3HandoffRendered.contains(forbidden)) { "P3 handoff render leaked raw evidence/secret '$forbidden': $p3HandoffRendered" }
        }
        val p3Run1Q6 = TaskQueryService(api).loadContextManifests(p3TaskId, runID = p3RunId, limit = 100, maxPages = 5)
        ensure(p3Run1Q6.items.single().manifestDigest == p3Handoff.manifestDigests.single()) {
            "handoff manifest digest should match the prior run's Q6 manifest: handoff=${p3Handoff.manifestDigests} q6=${p3Run1Q6.items.map { it.manifestDigest }}"
        }
        storeManifest(run2Id, "2", 222, "sha256:p0-run-2")
        println("PASS live P3 from HOLDING: task=$p3TaskId goalVersion=1->2 run=$p3RunId/epoch=$p3Epoch -> run=$run2Id/epoch=$run2Epoch")

        // 11. Q6 context-manifest audit summaries: newest-first, summary-only,
        //     pagination, run filter, 404 notice.
        controller.refreshContextManifests()
        p3State = controller.state.value
        val summaries = p3State.contextManifests
        ensure(summaries.size == 2) { "expected 2 Q6 audit summaries, got ${summaries.map { it.manifestId }}" }
        ensure(summaries.map { it.runId } == listOf(run2Id, p3RunId)) { "Q6 should be newest-first: ${summaries.map { it.runId }}" }
        ensure(summaries.map { it.goalVersion } == listOf("2", "1")) { "Q6 goal versions mismatch: ${summaries.map { it.goalVersion }}" }
        ensure(summaries[0].tokenEstimate == "222 tokens (heuristic)" && summaries[0].tokenEstimateValue == 222) {
            "Q6 newest token estimate mismatch: ${summaries[0]}"
        }
        ensure(summaries[1].tokenEstimate == "111 tokens (heuristic)" && summaries[1].tokenEstimateValue == 111) {
            "Q6 older token estimate mismatch: ${summaries[1]}"
        }
        ensure(summaries[0].p0Digest == "sha256:p0-run-2" && summaries[1].p0Digest == "sha256:p0-run-1") {
            "Q6 p0 digest mismatch: ${summaries.map { it.p0Digest }}"
        }
        ensure(
            summaries.all {
                it.manifestDigest.startsWith("sha256:") && it.createdAt.isNotBlank() &&
                    it.planRef == "S1" && it.taskId == p3TaskId
            },
        ) {
            "Q6 summary metadata mismatch: $summaries"
        }
        ensure(summaries[0].renderer == "android-live-renderer 1.0.0") { "Q6 renderer mismatch: ${summaries[0].renderer}" }
        ensure(summaries[0].includedEvidenceCount == 2 && summaries[0].omittedEntriesCount == 1 && summaries[0].summarySourcesCount == 1) {
            "Q6 counts mismatch: ${summaries[0]}"
        }
        val auditRendered = summaries.joinToString("\n") { it.toString() }
        for (forbidden in listOf("goal:web/index.html", "constraint:allow", "history:1", "summary:1", "sha256:goal", "sha256:summary", "session-cookie", "Bearer")) {
            ensure(!auditRendered.contains(forbidden)) { "Q6 summary leaked raw evidence/secret '$forbidden': $auditRendered" }
        }
        val liveService = TaskQueryService(api)
        val pagedQ6 = liveService.loadContextManifests(p3TaskId, limit = 1, maxPages = 5)
        ensure(pagedQ6.items.map { it.runId } == listOf(p3RunId, run2Id) && pagedQ6.pages == 2 && !pagedQ6.hasMore) {
            "Q6 pagination mismatch: items=${pagedQ6.items.map { it.runId }} pages=${pagedQ6.pages} hasMore=${pagedQ6.hasMore}"
        }
        ensure(ContextAudit.newestFirst(pagedQ6.items).map { it.runId } == listOf(run2Id, p3RunId)) { "Q6 display order mismatch" }
        val run1OnlyQ6 = liveService.loadContextManifests(p3TaskId, runID = p3RunId, limit = 100, maxPages = 5)
        ensure(run1OnlyQ6.items.map { it.runId } == listOf(p3RunId) && run1OnlyQ6.items.single().tokenEstimateValue == 111) {
            "Q6 runId filter mismatch: ${run1OnlyQ6.items}"
        }
        val missingQ6 = runCatching { api.fetchContextManifests("task-does-not-exist") }.exceptionOrNull()
        ensure(missingQ6 is ClientError && missingQ6.code == "NOT_FOUND" && missingQ6.status == 404) {
            "Q6 missing task should be NOT_FOUND: $missingQ6"
        }
        ensure(ContextAudit.failure(missingQ6 as ClientError).hint!!.contains("context-manifests")) {
            "Q6 NOT_FOUND mapping missing allowlist hint"
        }
        println("PASS live Q6 audit: task=$p3TaskId summaries=2 newest=run-2 runFilter=run-1 pagination=2x1 notFound=NOT_FOUND")

        // 12. P3 goal revision from WAITING_DECISION supersedes a pending approval
        //     and starts run-2/epoch-2 after the node claims START_RUN.
        val (p3wTaskId, p3wRunId, p3wEpoch) = createRunningTask(controller, "p3-waiting")
        val p3wApprovalId = openCorrectionApproval(p3wTaskId, p3wRunId, p3wEpoch, api)
        controller.refreshDetail(p3wTaskId)
        var p3wDetail = assertNotNull(controller.state.value.taskDetail)
        ensure(p3wDetail.phase == "WAITING_DECISION") { "P3 waiting seed phase ${p3wDetail.phase} != WAITING_DECISION" }
        ensure(p3wDetail.approvals.first { it.approvalId == p3wApprovalId }.isExecutable) { "P3 waiting seed approval not executable" }
        ensure(WorkspacePreviewParser.decode(p3wDetail.approvals.first { it.approvalId == p3wApprovalId }) == ApprovalPreview.Absent) {
            "an approval opened without boundFacts.preview must decode as Absent"
        }
        val p3wDraft = GoalRevisionDraft.fromTask(p3wDetail)
        ensure(p3wDraft.reason.isEmpty()) { "a pending approval should not suggest a P3 reason: '${p3wDraft.reason}'" }
        val p3wRevise = controller.reviseGoal(
            p3wDraft.copy(
                reason = "android live P3 from WAITING_DECISION",
                goalText = GoalText.prettyJson(
                    GoalText.parse(p3wDraft.goalText).copy(instructionRef = "Android live revised goal from WAITING_DECISION"),
                ),
            ),
        )
        ensure(p3wRevise is GoalRevisionResult.Success) { "P3 from WAITING_DECISION failed: $p3wRevise" }
        var p3wState = controller.state.value
        p3wDetail = assertNotNull(p3wState.taskDetail)
        ensure(p3wDetail.phase == "QUEUED" && p3wDetail.goalVersion == "2") {
            "P3 from WAITING_DECISION should reach QUEUED/goal v2: phase=${p3wDetail.phase} goal=${p3wDetail.goalVersion}"
        }
        ensure(p3wDetail.approvals.first { it.approvalId == p3wApprovalId }.state == "SUPERSEDED") {
            "P3 should supersede the pending CORRECTION approval: ${p3wDetail.approvals}"
        }
        val p3wRun2Claim = claimStartRun(p3wTaskId, (p3wRevise as GoalRevisionResult.Success).outcome.accepted.commandId)
        val p3wRun2 = p3wRun2Claim.str("runId")
        val p3wEpoch2 = p3wRun2Claim.str("epoch")
        ensure(p3wRun2 != p3wRunId && p3wEpoch2 == "2") {
            "P3 from WAITING_DECISION should start run-2/epoch-2: run=$p3wRun2 epoch=$p3wEpoch2"
        }
        controller.refreshDetail(p3wTaskId)
        p3wDetail = assertNotNull(controller.state.value.taskDetail)
        ensure(
            p3wDetail.phase == "RUNNING" &&
                p3wDetail.goalVersion == "2" &&
                p3wDetail.currentRunId == p3wRun2 &&
                p3wDetail.currentRunEpoch == p3wEpoch2,
        ) {
            "authoritative task after P3-from-WAITING_DECISION run-2 mismatch: ${p3wDetail.phase} goal=${p3wDetail.goalVersion} run=${p3wDetail.currentRunId}/${p3wDetail.currentRunEpoch}"
        }
        ensure(p3wDetail.currentRunNodeId == nodeId) { "P3-waiting currentRunNodeId mismatch: ${p3wDetail.currentRunNodeId}" }
        val p3wHandoffState = HandoffParser.decode(p3wDetail)
        ensure(p3wHandoffState is HandoffState.Available) { "P3-waiting run-2 should expose Q1 latestHandoff: $p3wHandoffState" }
        val p3wHandoff = (p3wHandoffState as HandoffState.Available).handoff
        ensure(p3wHandoff.fromRunId == p3wRunId && p3wHandoff.toRunId == p3wRun2 && p3wHandoff.fromGoalVersion == "1" && p3wHandoff.toGoalVersion == "2") {
            "P3-waiting handoff run/goal mismatch: $p3wHandoff"
        }
        ensure(p3wHandoff.priorWorkspaceRev == "W0") { "P3-waiting handoff should preserve approval bound workspaceRev W0: ${p3wHandoff.priorWorkspaceRev}" }
        ensure(p3wHandoff.priorApprovalCount == 1 && p3wHandoff.priorApprovals.single().approvalId == p3wApprovalId && p3wHandoff.priorApprovals.single().kind == "CORRECTION" && p3wHandoff.priorApprovals.single().state == "SUPERSEDED" && p3wHandoff.priorApprovals.single().choice == "—") {
            "P3-waiting handoff prior approval mismatch: ${p3wHandoff.priorApprovals}"
        }
        ensure(p3wHandoff.manifestCount == 0 && p3wHandoff.manifestDigests.isEmpty()) { "P3-waiting handoff should have no prior manifests: ${p3wHandoff.manifests}" }
        ensure(p3wHandoff.instructionRefs.new.contains("Android live revised goal from WAITING_DECISION") && p3wHandoff.instructionRefs.prior != p3wHandoff.instructionRefs.new) {
            "P3-waiting handoff instruction refs mismatch: ${p3wHandoff.instructionRefs}"
        }
        ensure(!p3wHandoff.truncated && p3wHandoff.warnings.isEmpty()) { "P3-waiting handoff warnings: ${p3wHandoff.warnings}" }
        println("PASS live P3 from WAITING_DECISION: task=$p3wTaskId superseded approval=$p3wApprovalId run=$p3wRunId/epoch=$p3wEpoch -> run=$p3wRun2/epoch=$p3wEpoch2")
        println(
            "PASS live run handoff: P3 task=$p3TaskId $p3RunId->$run2Id goal=1->2 manifests=1; " +
                "P3-waiting task=$p3wTaskId $p3wRunId->$p3wRun2 priorApprovals=1 SUPERSEDED priorWorkspaceRev=W0; " +
                "null while QUEUED; currentRunNodeId=$nodeId",
        )

        // 13. Approval workspace preview (A1/A2 + E2/FINAL/A2): bounded advisory
        //     summary/files/diff rendered client-side; decision gating unchanged.
        val (previewTaskId, previewRunId, previewEpoch) = createRunningTask(controller, "preview-a1")
        val previewPayload = workspacePreviewObject("W0")
        val previewApprovalId = openCorrectionApproval(previewTaskId, previewRunId, previewEpoch, api, preview = previewPayload)
        controller.refreshDetail(previewTaskId)
        var previewDetail = assertNotNull(controller.state.value.taskDetail)
        ensure(previewDetail.phase == "WAITING_DECISION") { "preview A1 seed phase ${previewDetail.phase} != WAITING_DECISION" }
        val previewApproval = previewDetail.approvals.first { it.approvalId == previewApprovalId }
        val a1Decoded = WorkspacePreviewParser.decode(previewApproval)
        ensure(a1Decoded is ApprovalPreview.Available) { "A1 boundFacts.preview should decode as Available: $a1Decoded" }
        val a1Preview = (a1Decoded as ApprovalPreview.Available).preview
        val a2Approval = api.fetchApproval(previewApprovalId)
        val a2Decoded = WorkspacePreviewParser.decode(a2Approval)
        ensure(a2Decoded is ApprovalPreview.Available) { "A2 approval read should include the bound preview: $a2Decoded" }
        val a2Preview = (a2Decoded as ApprovalPreview.Available).preview
        val expectedPreviewDigest = previewPayload.str("previewDigest")
        ensure(a1Preview.workspaceRev == "W0" && a2Preview.workspaceRev == "W0") { "preview workspaceRev mismatch: A1=${a1Preview.workspaceRev} A2=${a2Preview.workspaceRev}" }
        ensure(a1Preview.previewDigest == expectedPreviewDigest && a2Preview.previewDigest == expectedPreviewDigest) {
            "previewDigest lost between A1 and A2: expected=$expectedPreviewDigest A1=${a1Preview.previewDigest} A2=${a2Preview.previewDigest}"
        }
        ensure(a1Preview.fileCount == 3 && a1Preview.displayedFileCount == 3) { "preview file count mismatch: $a1Preview" }
        ensure(a1Preview.additions == 12 && a1Preview.deletions == 24) { "preview +/- mismatch: +${a1Preview.additions}/-${a1Preview.deletions}" }
        ensure(a1Preview.redactions == 1 && a1Preview.protectedCount == 1 && a1Preview.outsideAllowCount == 1 && a1Preview.warningFileCount == 1) {
            "preview counts mismatch: redactions=${a1Preview.redactions} protected=${a1Preview.protectedCount} outside=${a1Preview.outsideAllowCount}"
        }
        ensure(a1Preview.baselineDigest == "sha256:baseline-live" && a1Preview.generatedAt == "2026-12-23T09:30:00Z") {
            "preview metadata mismatch: baseline=${a1Preview.baselineDigest} generatedAt=${a1Preview.generatedAt}"
        }
        ensure(a1Preview.truncated && a1Preview.files.any { it.truncated }) { "file-level truncation should mark the preview truncated" }
        val previewFirst = a1Preview.files.first { it.path == "web/index.html" }
        ensure(previewFirst.status == "MODIFIED" && previewFirst.additions == 12 && previewFirst.deletions == 4) { "first preview file mismatch: $previewFirst" }
        ensure(previewFirst.diffText.contains("+<title>New timeline</title>") && !previewFirst.diffTruncated) { "bounded diff excerpt mismatch: ${previewFirst.diffText}" }
        val previewBinary = a1Preview.files.first { it.path == "assets/report.bin" }
        ensure(previewBinary.binary && WorkspacePreviewParser.fileHint(previewBinary)!!.contains("Binary file")) { "binary preview file mismatch: $previewBinary" }
        val previewDeleted = a1Preview.files.first { it.path == "ac/store.py" }
        ensure(previewDeleted.protected && previewDeleted.outsideAllow && previewDeleted.truncated) { "flagged preview file mismatch: $previewDeleted" }
        ensure(a1Preview.warnings.any { it.contains("1 credential-like value(s) were redacted") }) { "redaction notice missing: ${a1Preview.warnings}" }
        ensure(a1Preview.warnings.any { it.contains("1 protected file(s), 1 outsideAllow file(s)") }) { "advisory flag notice missing: ${a1Preview.warnings}" }
        val previewRendered = listOf(
            a1Preview.toString(),
            a1Preview.warnings.joinToString("\n"),
            WorkspacePreviewParser.summaryRows(a1Preview).joinToString("\n"),
            WorkspacePreviewParser.badges(a1Preview).joinToString("\n"),
            ApprovalPreviewText.fileBadges(previewFirst).joinToString("\n"),
        ).joinToString("\n")
        for (forbidden in listOf("session-cookie", "Bearer", "cookie=", "authorization:")) {
            ensure(!previewRendered.contains(forbidden)) { "preview render leaked '$forbidden': $previewRendered" }
        }
        val previewBoundFacts = TaskPresentation.boundFacts(previewApproval)
        ensure(previewBoundFacts.none { it.label == "preview" }) { "preview must not be dumped into generic bound facts: ${previewBoundFacts.map { it.label }}" }
        ensure(previewBoundFacts.none { it.value.contains("New timeline") || it.value.contains("ac/store.py") }) {
            "raw preview content leaked into bound facts: $previewBoundFacts"
        }
        ensure(ApprovalPlanner.options(previewApproval).map { it.choice } == listOf("CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL")) {
            "preview must not alter CORRECTION choices: ${ApprovalPlanner.options(previewApproval)}"
        }
        // A3 decision with a preview-bound digest succeeds; preview does not change the decision path.
        controller.decide(previewApproval, "REQUEST_REVISION", "android live preview decision")
        var previewState = controller.state.value
        ensure(previewState.decisionBanner?.title == "Revision requested") { "preview decision banner mismatch: ${previewState.decisionBanner}" }
        previewDetail = assertNotNull(previewState.taskDetail)
        ensure(previewDetail.phase == "WAITING_DECISION") { "preview decision changed phase unexpectedly: ${previewDetail.phase}" }
        val decidedPreviewApproval = previewDetail.approvals.first { it.approvalId == previewApprovalId }
        ensure(decidedPreviewApproval.state == "DECIDED" && decidedPreviewApproval.choice == "REQUEST_REVISION") {
            "preview-bound approval was not decided: ${decidedPreviewApproval.state}/${decidedPreviewApproval.choice}"
        }
        ensure(decidedPreviewApproval.boundDigest == previewApproval.boundDigest) { "preview decision altered boundDigest" }

        val (previewFinalTaskId, previewFinalRunId, _) = createRunningTask(controller, "preview-final")
        val finalPreviewPayload = workspacePreviewObject("W1")
        val finalPreviewApprovalId = openFinalApproval(previewFinalTaskId, previewFinalRunId, api, preview = finalPreviewPayload)
        controller.refreshDetail(previewFinalTaskId)
        var finalPreviewDetail = assertNotNull(controller.state.value.taskDetail)
        ensure(finalPreviewDetail.phase == "AWAITING_ACCEPTANCE") { "preview FINAL seed phase ${finalPreviewDetail.phase} != AWAITING_ACCEPTANCE" }
        val finalPreviewApproval = finalPreviewDetail.approvals.first { it.approvalId == finalPreviewApprovalId }
        val finalDecoded = WorkspacePreviewParser.decode(finalPreviewApproval)
        ensure(finalDecoded is ApprovalPreview.Available) { "E2/FINAL preview should decode as Available: $finalDecoded" }
        val finalPreview = (finalDecoded as ApprovalPreview.Available).preview
        ensure(finalPreview.workspaceRev == "W1" && finalPreview.previewDigest == finalPreviewPayload.str("previewDigest")) {
            "FINAL preview metadata mismatch: rev=${finalPreview.workspaceRev} digest=${finalPreview.previewDigest}"
        }
        ensure(finalPreview.warnings.none { it.contains("previewDigest is missing") }) { "FINAL preview should include a digest: ${finalPreview.warnings}" }
        val finalA2 = WorkspacePreviewParser.decode(api.fetchApproval(finalPreviewApprovalId))
        ensure(finalA2 is ApprovalPreview.Available && (finalA2 as ApprovalPreview.Available).preview.previewDigest == finalPreview.previewDigest) {
            "FINAL A2 read lost the preview: $finalA2"
        }
        ensure(ApprovalPlanner.options(finalPreviewApproval).map { it.choice } == listOf("ACCEPT", "RETURN")) {
            "preview must not alter FINAL choices: ${ApprovalPlanner.options(finalPreviewApproval)}"
        }
        controller.decide(finalPreviewApproval, "ACCEPT", "android live preview accept")
        val finalState = controller.state.value
        ensure(finalState.decisionBanner?.title == "Accepted — task DONE") { "FINAL preview decision banner mismatch: ${finalState.decisionBanner}" }
        finalPreviewDetail = assertNotNull(finalState.taskDetail)
        ensure(finalPreviewDetail.phase == "DONE") { "FINAL with preview should reach DONE, got ${finalPreviewDetail.phase}" }
        println(
            "PASS live approval preview: task=$previewTaskId approval=$previewApprovalId files=3 additions=12 deletions=24 redactions=1; " +
                "FINAL/E2 task=$previewFinalTaskId approval=$finalPreviewApprovalId decision=ACCEPT phase=DONE",
        )

        // 14. P4 STEER_RUN lifecycle: 202 queued only, single in-flight, soft
        //     record-only receipts APPLIED / REJECTED (F10 stale) / UNSUPPORTED.
        val (steerTaskId, steerRunId, steerEpoch) = createRunningTask(controller, "steer")
        var steerDetail = assertNotNull(controller.state.value.taskDetail)
        val steerRevBefore = steerDetail.rev
        val steerRawInstruction = "  focus on the failing test\nand keep the header  "
        val steerTrimmed = "focus on the failing test\nand keep the header"
        val firstSteerResult = controller.requestSteer(steerDetail, steerRawInstruction)
        ensure(firstSteerResult is SteerResult.Success) { "first steer failed: $firstSteerResult" }
        val firstOutcome = (firstSteerResult as SteerResult.Success).outcome
        ensure(firstOutcome.title == "Steer queued" && firstOutcome.status == "PENDING" && firstOutcome.taskPhase == "RUNNING" && firstOutcome.taskRev == steerRevBefore) {
            "steer queued outcome mismatch: $firstOutcome"
        }
        ensure(firstOutcome.message.contains("NOT delivered yet") && !firstOutcome.message.contains("Steer delivered")) {
            "queued steer outcome must not claim delivery: ${firstOutcome.message}"
        }
        var steerState = controller.state.value
        ensure(steerState.steerBanner == firstOutcome && steerState.actionError == null) { "steer banner/error mismatch: ${steerState.steerBanner} / ${steerState.actionError}" }
        steerDetail = assertNotNull(steerState.taskDetail)
        ensure(steerDetail.phase == "RUNNING" && steerDetail.rev == steerRevBefore) { "steer queueing changed task phase/rev: ${steerDetail.phase}/${steerDetail.rev}" }
        ensure(steerDetail.currentRunId == steerRunId && steerDetail.currentRunEpoch == steerEpoch) { "steer queueing changed run/epoch" }
        ensure(steerDetail.approvals.isEmpty()) { "steer must not supersede approvals: ${steerDetail.approvals}" }
        val firstSteer = assertNotNull(steerDetail.latestControlCommand)
        ensure(firstSteer.kind == "STEER_RUN" && firstSteer.status == "PENDING" && firstSteer.instruction == steerTrimmed) {
            "latestControlCommand steer mismatch: $firstSteer"
        }
        ensure(firstSteer.expectedPhase == "RUNNING" && firstSteer.runId == steerRunId && firstSteer.epoch == steerEpoch) {
            "steer binding mismatch: $firstSteer"
        }
        val pendingEval = SteerPlanner.evaluate(steerDetail)
        ensure(pendingEval.steerInFlight && !pendingEval.inputAvailable && pendingEval.stopCancelAvailableWhileSteerPending) {
            "pending steer gating mismatch: $pendingEval"
        }
        ensure(TaskPresentation.controlSummary(steerDetail)?.headline?.contains("Steer queued") == true) {
            "pending steer summary mismatch: ${TaskPresentation.controlSummary(steerDetail)}"
        }
        // Server enforces one in-flight steer per run (raw probe); the client also gates locally.
        val secondRawSteer = rawSteer(steerDetail, "second focus", "android live second steer")
        ensure(secondRawSteer.first == 409 && secondRawSteer.second.str("code") == "STEER_IN_PROGRESS") {
            "second steer while pending should be STEER_IN_PROGRESS: HTTP ${secondRawSteer.first} ${secondRawSteer.second}"
        }
        ensure(secondRawSteer.second.str("message").contains(firstSteer.commandId)) { "STEER_IN_PROGRESS should name the in-flight command: ${secondRawSteer.second}" }
        val localSecondSteer = controller.requestSteer(steerDetail, "second focus")
        ensure(
            localSecondSteer is SteerResult.Failure &&
                localSecondSteer.failure.code == "STEER_IN_PROGRESS" &&
                !localSecondSteer.failure.shouldRefresh,
        ) {
            "local steer gating should reject while PENDING: $localSecondSteer"
        }
        ensure(controller.state.value.steerBanner == firstOutcome) { "local rejected steer must not clear the queued banner" }

        // APPLIED receipt: delivery is now confirmed from the refreshed projection; task unchanged.
        claimControl(steerTaskId, steerRunId, steerEpoch, firstSteer.commandId, "APPLIED", "delivered to active turn")
        controller.refreshDetail(steerTaskId)
        steerDetail = assertNotNull(controller.state.value.taskDetail)
        ensure(steerDetail.phase == "RUNNING" && steerDetail.rev == steerRevBefore && steerDetail.currentRunId == steerRunId && steerDetail.currentRunEpoch == steerEpoch) {
            "APPLIED steer receipt must be record-only: phase=${steerDetail.phase} rev=${steerDetail.rev} run=${steerDetail.currentRunId}/${steerDetail.currentRunEpoch}"
        }
        val appliedSteer = assertNotNull(steerDetail.latestControlCommand)
        ensure(appliedSteer.commandId == firstSteer.commandId && appliedSteer.status == "APPLIED") { "APPLIED steer mismatch: $appliedSteer" }
        ensure(appliedSteer.nativeReceipt?.reason == "delivered to active turn") { "APPLIED steer reason missing: ${appliedSteer.nativeReceipt}" }
        val appliedEval = SteerPlanner.evaluate(steerDetail)
        ensure(appliedEval.status != null && appliedEval.status!!.delivered && appliedEval.status!!.tone == PresentationTone.SUCCESS) {
            "APPLIED steer status view mismatch: ${appliedEval.status}"
        }
        ensure(appliedEval.status!!.detail.contains("not goal approval or execution proof")) { "APPLIED steer must stay advisory: ${appliedEval.status!!.detail}" }
        ensure(appliedEval.inputAvailable) { "a terminal steer should allow the next steer" }
        ensure(controller.state.value.steerBanner == firstOutcome) { "the queued banner must not be rewritten into a delivery claim" }

        // Second steer after the terminal receipt: allowed, then REJECTED as F10 stale.
        val secondSteerResult = controller.requestSteer(steerDetail, "avoid changing the public API")
        ensure(secondSteerResult is SteerResult.Success) { "second steer after terminal APPLIED failed: $secondSteerResult" }
        val secondCommandId = (secondSteerResult as SteerResult.Success).outcome.commandId
        ensure(secondCommandId != firstSteer.commandId) { "second steer should create a new command (fresh key): $secondCommandId" }
        steerDetail = assertNotNull(controller.state.value.taskDetail)
        ensure(steerDetail.latestControlCommand?.commandId == secondCommandId && steerDetail.latestControlCommand?.status == "PENDING") {
            "second steer PENDING mismatch: ${steerDetail.latestControlCommand}"
        }
        claimControl(steerTaskId, steerRunId, steerEpoch, secondCommandId, "REJECTED", "F10 stale: turn ended before delivery")
        controller.refreshDetail(steerTaskId)
        steerDetail = assertNotNull(controller.state.value.taskDetail)
        val rejectedSteer = assertNotNull(steerDetail.latestControlCommand)
        ensure(rejectedSteer.commandId == secondCommandId && rejectedSteer.status == "REJECTED") { "REJECTED steer mismatch: $rejectedSteer" }
        ensure(rejectedSteer.nativeReceipt?.reason == "F10 stale: turn ended before delivery") { "REJECTED steer reason missing: ${rejectedSteer.nativeReceipt}" }
        val rejectedEval = SteerPlanner.evaluate(steerDetail)
        ensure(rejectedEval.status != null && !rejectedEval.status!!.delivered && rejectedEval.status!!.tone == PresentationTone.ERROR) {
            "REJECTED steer status view mismatch: ${rejectedEval.status}"
        }
        ensure(rejectedEval.status!!.detail.contains("not applied to the active turn")) { "REJECTED steer detail mismatch: ${rejectedEval.status!!.detail}" }
        ensure(steerDetail.phase == "RUNNING" && steerDetail.rev == steerRevBefore) { "REJECTED steer receipt must be record-only" }

        // Third steer: UNSUPPORTED (non-native harness path); still record-only.
        val thirdSteerResult = controller.requestSteer(steerDetail, "summarize the failing test output")
        ensure(thirdSteerResult is SteerResult.Success) { "third steer failed: $thirdSteerResult" }
        val thirdCommandId = (thirdSteerResult as SteerResult.Success).outcome.commandId
        ensure(thirdCommandId != secondCommandId) { "third steer should create a new command" }
        claimControl(steerTaskId, steerRunId, steerEpoch, thirdCommandId, "UNSUPPORTED", "native active-turn steer unsupported")
        controller.refreshDetail(steerTaskId)
        steerDetail = assertNotNull(controller.state.value.taskDetail)
        val unsupportedSteer = assertNotNull(steerDetail.latestControlCommand)
        ensure(unsupportedSteer.commandId == thirdCommandId && unsupportedSteer.status == "UNSUPPORTED") { "UNSUPPORTED steer mismatch: $unsupportedSteer" }
        ensure(unsupportedSteer.nativeReceipt?.reason == "native active-turn steer unsupported") { "UNSUPPORTED steer reason missing: ${unsupportedSteer.nativeReceipt}" }
        val unsupportedEval = SteerPlanner.evaluate(steerDetail)
        ensure(unsupportedEval.status != null && !unsupportedEval.status!!.delivered && unsupportedEval.status!!.tone == PresentationTone.WARNING) {
            "UNSUPPORTED steer status view mismatch: ${unsupportedEval.status}"
        }
        ensure(unsupportedEval.status!!.detail.contains("no instruction was delivered")) { "UNSUPPORTED steer detail mismatch: ${unsupportedEval.status!!.detail}" }
        ensure(steerDetail.phase == "RUNNING" && steerDetail.rev == steerRevBefore && steerDetail.currentRunId == steerRunId && steerDetail.currentRunEpoch == steerEpoch) {
            "UNSUPPORTED steer receipt must be record-only: ${steerDetail.phase} rev=${steerDetail.rev}"
        }
        controller.dismissSteerBanner()
        ensure(controller.state.value.steerBanner == null) { "steer banner should dismiss cleanly" }
        println(
            "PASS live P4 steer lifecycle: task=$steerTaskId APPLIED=${firstSteer.commandId} REJECTED=$secondCommandId UNSUPPORTED=$thirdCommandId " +
                "phase=RUNNING rev=$steerRevBefore unchanged",
        )

        // 15. P4 STEER_RUN errors + stop/cancel while a steer is pending.
        val (steerConflictTaskId, steerConflictRunId, steerConflictEpoch) = createRunningTask(controller, "steer-conflict")
        var conflictDetail = assertNotNull(controller.state.value.taskDetail)
        val conflictRev = conflictDetail.rev
        val staleSteer = rawSteer(conflictDetail, "focus", "android live stale steer", expectedRev = (conflictRev.toInt() - 1).toString())
        ensure(staleSteer.first == 409 && staleSteer.second.str("code") == "REV_CONFLICT") {
            "stale steer should be REV_CONFLICT: HTTP ${staleSteer.first} ${staleSteer.second}"
        }
        val wrongRunSteer = rawSteer(conflictDetail, "focus", "android live wrong run", runId = "run-does-not-exist")
        ensure(wrongRunSteer.first == 409 && wrongRunSteer.second.str("code") == "RUN_CONFLICT") {
            "wrong-run steer should be RUN_CONFLICT: HTTP ${wrongRunSteer.first} ${wrongRunSteer.second}"
        }
        val staleEpochSteer = rawSteer(conflictDetail, "focus", "android live stale epoch", epoch = "99")
        ensure(staleEpochSteer.first == 412 && staleEpochSteer.second.str("code") == "EPOCH_STALE") {
            "stale-epoch steer should be HTTP 412 EPOCH_STALE: HTTP ${staleEpochSteer.first} ${staleEpochSteer.second}"
        }
        // Note: P4 FORBIDDEN/other-actor authorization is hermetic-only here. The disposable
        // dev stack runs TaskService(store) with device-scope enforcement off, so another
        // dev actor is not denied.

        // Reused Idempotency-Key with a changed instruction → KEY_REUSED; first payload queued.
        val steerKey = nextKey("raw-steer-idem")
        val firstReplaySteer = rawSteer(conflictDetail, "first instruction", "android live key steer", key = steerKey)
        ensure(firstReplaySteer.first == 202 && firstReplaySteer.second.str("kind") == "STEER_RUN") {
            "first idempotent steer should queue: HTTP ${firstReplaySteer.first} ${firstReplaySteer.second}"
        }
        val pendingSteerCommandId = firstReplaySteer.second.str("commandId")
        val reusedSteer = rawSteer(conflictDetail, "changed instruction", "android live key steer", key = steerKey)
        ensure(reusedSteer.first == 409 && reusedSteer.second.str("code") == "KEY_REUSED") {
            "changed instruction with the same key should be KEY_REUSED: HTTP ${reusedSteer.first} ${reusedSteer.second}"
        }

        // Stop remains available while the steer is pending; the newer stop becomes latest control.
        controller.refreshDetail(steerConflictTaskId)
        conflictDetail = assertNotNull(controller.state.value.taskDetail)
        ensure(conflictDetail.latestControlCommand?.commandId == pendingSteerCommandId && conflictDetail.latestControlCommand?.status == "PENDING") {
            "pending steer projection mismatch: ${conflictDetail.latestControlCommand}"
        }
        ensure(ControlPlanner.options(conflictDetail).map { it.kind } == listOf(ControlKind.REQUEST_STOP, ControlKind.CANCEL_RUN)) {
            "stop/cancel must remain available while a steer is pending: ${ControlPlanner.options(conflictDetail).map { it.kind }}"
        }
        ensure(SteerPlanner.evaluate(conflictDetail).stopCancelAvailableWhileSteerPending) { "steer state should report stop/cancel availability" }
        val conflictRevBeforeStop = conflictDetail.rev
        controller.requestControl(conflictDetail, ControlKind.REQUEST_STOP)
        var conflictState = controller.state.value
        ensure(conflictState.controlBanner?.title == "Stop requested") { "stop during steer banner mismatch: ${conflictState.controlBanner}" }
        conflictDetail = assertNotNull(conflictState.taskDetail)
        ensure(conflictDetail.phase == "STOPPING" && conflictDetail.rev.toInt() == conflictRevBeforeStop.toInt() + 1) {
            "stop during steer phase/rev mismatch: ${conflictDetail.phase}/${conflictDetail.rev} (was ${conflictRevBeforeStop})"
        }
        val stopDuringSteer = assertNotNull(conflictDetail.latestControlCommand)
        ensure(stopDuringSteer.kind == "REQUEST_STOP" && stopDuringSteer.status == "PENDING") {
            "newer stop should be latest control: $stopDuringSteer"
        }
        ensure(!SteerPlanner.evaluate(conflictDetail).visible && !SteerPlanner.evaluate(conflictDetail).inputAvailable) {
            "steer card should hide input while STOPPING"
        }
        // Late steer receipt while STOPPING is record-only: task stays STOPPING, latest stays the stop.
        claimControl(steerConflictTaskId, steerConflictRunId, steerConflictEpoch, pendingSteerCommandId, "APPLIED", "android live steer delivered before stop")
        controller.refreshDetail(steerConflictTaskId)
        conflictDetail = assertNotNull(controller.state.value.taskDetail)
        ensure(conflictDetail.phase == "STOPPING" && conflictDetail.latestControlCommand?.commandId == stopDuringSteer.commandId && conflictDetail.latestControlCommand?.status == "PENDING") {
            "late steer receipt must not overwrite the newer stop control: phase=${conflictDetail.phase} latest=${conflictDetail.latestControlCommand}"
        }
        val steerCommandAfterStop = getCommand(pendingSteerCommandId)
        ensure(steerCommandAfterStop.str("kind") == "STEER_RUN" && steerCommandAfterStop.str("status") == "APPLIED") {
            "steer command should remain readable via GET command: $steerCommandAfterStop"
        }
        ensure(steerCommandAfterStop.str("instruction") == "first instruction") { "steer command instruction mismatch: $steerCommandAfterStop" }
        // Control APPLIED confirms CANCELLED; the steer does not block stop retry or confirmation.
        claimControl(steerConflictTaskId, steerConflictRunId, steerConflictEpoch, stopDuringSteer.commandId, "APPLIED", "android live stop applied after steer")
        controller.refreshDetail(steerConflictTaskId)
        conflictDetail = assertNotNull(controller.state.value.taskDetail)
        ensure(conflictDetail.phase == "CANCELLED" && conflictDetail.latestControlCommand?.status == "APPLIED") {
            "stop APPLIED after steer should confirm CANCELLED: ${conflictDetail.phase}/${conflictDetail.latestControlCommand}"
        }
        val lateSteer = controller.requestSteer(conflictDetail, "too late")
        ensure(
            lateSteer is SteerResult.Failure &&
                lateSteer.failure.code == "INVALID_TASK_STATE" &&
                !lateSteer.failure.shouldRefresh,
        ) {
            "steer after CANCELLED should be locally rejected: $lateSteer"
        }
        println(
            "PASS live P4 steer conflicts/stop: task=$steerConflictTaskId REV_CONFLICT/RUN_CONFLICT/EPOCH_STALE/KEY_REUSED; " +
                "steer=$pendingSteerCommandId record-only while STOPPING; stop=${stopDuringSteer.commandId}/APPLIED phase=CANCELLED",
        )

        // 17. P6 same-node run takeover: safe-phase gating, 202 queued (not
        //     complete), refreshed QUEUED state, replay/error probes, new run
        //     claim and Q1 latestHandoff from the closed run.
        val (tkTaskId, tkRunId, tkEpoch) = createRunningTask(controller, "takeover-waiting")
        var tkDetail = assertNotNull(controller.state.value.taskDetail)
        ensure(tkDetail.currentRunNodeId == nodeId) { "Q1 currentRunNodeId should name the run node: ${tkDetail.currentRunNodeId}" }
        ensure(tkDetail.latestHandoff == null && HandoffParser.decode(tkDetail) == HandoffState.Absent) {
            "first run must not expose a handoff: ${tkDetail.latestHandoff}"
        }
        val tkManifest = storeManifest(tkRunId, "1", 321, "sha256:p0-tk-run-1")
        val tkApprovalId = openCorrectionApproval(tkTaskId, tkRunId, tkEpoch, api)
        controller.refreshDetail(tkTaskId)
        tkDetail = assertNotNull(controller.state.value.taskDetail)
        ensure(tkDetail.phase == "WAITING_DECISION") { "takeover seed phase ${tkDetail.phase} != WAITING_DECISION" }
        val tkApproval = tkDetail.approvals.first { it.approvalId == tkApprovalId }
        ensure(tkApproval.state == "PENDING" && tkApproval.isExecutable) { "takeover seed approval mismatch: $tkApproval" }
        val tkRevBefore = tkDetail.rev
        val tkGoalBefore = tkDetail.goalVersion
        val tkEval = TakeoverPlanner.evaluate(tkDetail)
        ensure(tkEval.visible && tkEval.safePhase && tkEval.available && !tkEval.queuedPending) {
            "safe-phase takeover should be available: $tkEval"
        }
        ensure(
            GoalRevisionPlanner.canRevise(tkDetail) &&
                ControlPlanner.options(tkDetail).isNotEmpty() &&
                ApprovalPlanner.options(tkApproval).isNotEmpty(),
        ) {
            "takeover availability must not disable P3/P4/approval controls"
        }

        // Server-side probes in WAITING_DECISION (all must fail without mutating the task).
        val tkStaleRev = rawTakeover(tkDetail, "android live takeover stale rev", expectedRev = (tkRevBefore.toInt() - 1).toString())
        ensure(tkStaleRev.first == 409 && tkStaleRev.second.str("code") == "REV_CONFLICT") {
            "stale-rev takeover should be REV_CONFLICT: HTTP ${tkStaleRev.first} ${tkStaleRev.second}"
        }
        val tkWrongRun = rawTakeover(tkDetail, "android live takeover wrong run", runId = "run-does-not-exist")
        ensure(tkWrongRun.first == 409 && tkWrongRun.second.str("code") == "RUN_CONFLICT") {
            "wrong-run takeover should be RUN_CONFLICT: HTTP ${tkWrongRun.first} ${tkWrongRun.second}"
        }
        val tkStaleEpoch = rawTakeover(tkDetail, "android live takeover stale epoch", epoch = "99")
        ensure(tkStaleEpoch.first == 412 && tkStaleEpoch.second.str("code") == "EPOCH_STALE") {
            "stale-epoch takeover should be HTTP 412 EPOCH_STALE: HTTP ${tkStaleEpoch.first} ${tkStaleEpoch.second}"
        }
        val tkOtherActor = rawTakeoverAs("actor:U8", tkTaskId, tkRevBefore, tkRunId, tkEpoch, "android live takeover other actor")
        ensure(tkOtherActor.first == 403 && tkOtherActor.second.str("code") == "FORBIDDEN") {
            "other-actor takeover should be 403 FORBIDDEN: HTTP ${tkOtherActor.first} ${tkOtherActor.second}"
        }
        val tkNodeHeader = rawTakeoverWithNodeHeader(tkTaskId, tkRevBefore, tkRunId, tkEpoch, "android live takeover node header")
        ensure(tkNodeHeader.first == 403 && tkNodeHeader.second.str("code") == "NODE_FORBIDDEN") {
            "node-marked takeover should be 403 NODE_FORBIDDEN: HTTP ${tkNodeHeader.first} ${tkNodeHeader.second}"
        }
        val tkBadReason = rawTakeover(tkDetail, "   ")
        ensure(tkBadReason.first == 400 && tkBadReason.second.str("code") == "INVALID_REQUEST") {
            "whitespace-only reason should be 400 INVALID_REQUEST: HTTP ${tkBadReason.first} ${tkBadReason.second}"
        }
        controller.refreshDetail(tkTaskId)
        tkDetail = assertNotNull(controller.state.value.taskDetail)
        ensure(
            tkDetail.phase == "WAITING_DECISION" && tkDetail.rev == tkRevBefore &&
                tkDetail.approvals.first { it.approvalId == tkApprovalId }.state == "PENDING" && tkDetail.currentRunId == tkRunId,
        ) {
            "failed takeover probes must not mutate the task: phase=${tkDetail.phase} rev=${tkDetail.rev} approvals=${tkDetail.approvals.map { it.state }}"
        }

        // Valid client takeover: exact same-node body, deterministic key, 202 queued only.
        val takeoverReason = "android live same-node takeover"
        val takeoverKey = TakeoverPlanner.idempotencyKey(tkDetail, takeoverReason)
        val tkTakeover = controller.requestTakeover(tkDetail, "  $takeoverReason  ")
        ensure(tkTakeover is TakeoverResult.Success) { "same-node takeover should queue: $tkTakeover" }
        val tkOutcome = (tkTakeover as TakeoverResult.Success).outcome
        ensure(
            tkOutcome.title == "Takeover queued" && tkOutcome.phase == "QUEUED" &&
                tkOutcome.fromRunId == tkRunId && tkOutcome.targetNodeId == nodeId &&
                tkOutcome.taskRev == (tkRevBefore.toInt() + 1).toString() &&
                tkOutcome.goalVersion == tkGoalBefore && tkOutcome.reason == takeoverReason,
        ) {
            "takeover outcome mismatch: $tkOutcome"
        }
        ensure(
            tkOutcome.message.contains("task is QUEUED at rev ${tkOutcome.taskRev}") &&
                tkOutcome.message.contains("goal v$tkGoalBefore unchanged") &&
                tkOutcome.message.contains("Awaiting new START_RUN on node $nodeId") &&
                tkOutcome.message.contains("new run/thread from $tkRunId; command ${tkOutcome.commandId}") &&
                tkOutcome.message.contains("This is not complete") &&
                tkOutcome.message.contains("run handoff card appears after the node claims the new run"),
        ) {
            "takeover queued wording mismatch: ${tkOutcome.message}"
        }
        ensure(!tkOutcome.message.contains("cancelled") && !tkOutcome.message.contains("approved") && !tkOutcome.message.contains("Takeover complete")) {
            "takeover 202 must not claim completion/cancellation/approval: ${tkOutcome.message}"
        }
        var tkState = controller.state.value
        ensure(
            tkState.takeoverBanner == tkOutcome && tkState.takeoverQueued == tkOutcome &&
                tkState.actionError == null && !tkState.takeoverInFlight && !tkState.isWriteInFlight,
        ) {
            "takeover state mismatch: banner=${tkState.takeoverBanner} queued=${tkState.takeoverQueued} error=${tkState.actionError}"
        }
        tkDetail = assertNotNull(tkState.taskDetail)
        ensure(
            tkDetail.phase == "QUEUED" && tkDetail.rev == tkOutcome.taskRev && tkDetail.goalVersion == tkGoalBefore &&
                tkDetail.currentRunId == null && tkDetail.currentRunEpoch == null && tkDetail.currentRunNodeId == null,
        ) {
            "authoritative task after takeover mismatch: phase=${tkDetail.phase} rev=${tkDetail.rev} goal=${tkDetail.goalVersion} run=${tkDetail.currentRunId}/${tkDetail.currentRunEpoch} node=${tkDetail.currentRunNodeId}"
        }
        ensure(tkDetail.latestHandoff == null && HandoffParser.decode(tkDetail) == HandoffState.Absent) {
            "latestHandoff must be null while QUEUED after takeover: ${tkDetail.latestHandoff}"
        }
        val tkSuperseded = tkDetail.approvals.first { it.approvalId == tkApprovalId }
        ensure(
            tkSuperseded.state == "SUPERSEDED" && tkSuperseded.approvalRev == (tkApproval.approvalRev.toInt() + 1).toString() &&
                tkSuperseded.choice == null && !tkSuperseded.isExecutable,
        ) {
            "takeover should supersede the pending approval: $tkSuperseded"
        }
        ensure(tkState.tasks.first { it.taskId == tkTaskId }.phase == "QUEUED") { "list should show task QUEUED after takeover" }
        val tkQueuedEval = TakeoverPlanner.evaluate(tkDetail, queued = tkState.takeoverQueued)
        ensure(
            tkQueuedEval.visible && tkQueuedEval.queuedPending && !tkQueuedEval.available &&
                tkQueuedEval.stateText!!.contains("Takeover queued — awaiting new START_RUN on node $nodeId") &&
                tkQueuedEval.stateText!!.contains("This is not complete yet"),
        ) {
            "queued takeover card state mismatch: $tkQueuedEval"
        }
        val tkQueuedCommand = getCommand(tkOutcome.commandId)
        ensure(
            tkQueuedCommand.str("kind") == "START_RUN" && tkQueuedCommand.str("status") == "PENDING" &&
                tkQueuedCommand.str("takeoverFromRunId") == tkRunId && tkQueuedCommand.str("targetNodeId") == nodeId &&
                tkQueuedCommand.str("expectedPhase") == "QUEUED",
        ) {
            "queued takeover START_RUN mismatch: $tkQueuedCommand"
        }

        // Replay/error semantics after QUEUED: cached 202, KEY_REUSED, repeat INVALID_TASK_STATE.
        val tkReplay = rawTakeover(
            taskId = tkTaskId,
            expectedRev = tkRevBefore,
            runId = tkRunId,
            epoch = tkEpoch,
            reason = takeoverReason,
            key = takeoverKey,
        )
        ensure(tkReplay.first == 202) { "same-key takeover replay should return cached 202: HTTP ${tkReplay.first} ${tkReplay.second}" }
        ensure(
            tkReplay.second.str("commandId") == tkOutcome.commandId && tkReplay.second.str("taskRev") == tkOutcome.taskRev &&
                tkReplay.second.str("fromRunId") == tkRunId && tkReplay.second.str("targetNodeId") == nodeId &&
                tkReplay.second.str("phase") == "QUEUED" && tkReplay.second.str("goalVersion") == tkGoalBefore &&
                tkReplay.second.str("reason") == takeoverReason,
        ) {
            "takeover replay payload mismatch: ${tkReplay.second}"
        }
        val tkKeyReused = rawTakeover(
            taskId = tkTaskId,
            expectedRev = tkRevBefore,
            runId = tkRunId,
            epoch = tkEpoch,
            reason = "different reason with same key",
            key = takeoverKey,
        )
        ensure(tkKeyReused.first == 409 && tkKeyReused.second.str("code") == "KEY_REUSED") {
            "changed takeover body with same key should be KEY_REUSED: HTTP ${tkKeyReused.first} ${tkKeyReused.second}"
        }
        for (queuedRev in listOf(tkRevBefore, tkOutcome.taskRev)) {
            val tkRepeat = rawTakeover(
                taskId = tkTaskId,
                expectedRev = queuedRev,
                runId = tkRunId,
                epoch = tkEpoch,
                reason = "android live repeat takeover while queued",
                key = nextKey("raw-takeover-queued"),
            )
            ensure(tkRepeat.first == 409 && tkRepeat.second.str("code") == "INVALID_TASK_STATE") {
                "repeat takeover while QUEUED (rev $queuedRev) should be INVALID_TASK_STATE: HTTP ${tkRepeat.first} ${tkRepeat.second}"
            }
        }
        val tkLocalRepeat = controller.requestTakeover(tkDetail, "android live local repeat")
        ensure(
            tkLocalRepeat is TakeoverResult.Failure &&
                tkLocalRepeat.failure.message.contains("already queued") &&
                !tkLocalRepeat.failure.shouldRefresh,
        ) {
            "local repeat takeover while queued should be rejected without a POST: $tkLocalRepeat"
        }

        // The node claims the takeover START_RUN: run-2/epoch-2 + handoff from closed run-1.
        val tkRun2Claim = claimStartRun(tkTaskId, tkOutcome.commandId)
        val tkRun2Id = tkRun2Claim.str("runId")
        val tkRun2Epoch = tkRun2Claim.str("epoch")
        ensure(tkRun2Id != tkRunId && tkRun2Epoch == (tkEpoch.toInt() + 1).toString()) {
            "takeover should start run-2/epoch-2: run=$tkRun2Id epoch=$tkRun2Epoch (run1=$tkRunId)"
        }
        val tkClaimedCommand = getCommand(tkOutcome.commandId)
        ensure(tkClaimedCommand.str("status") == "APPLIED" && tkClaimedCommand.str("takeoverFromRunId") == tkRunId) {
            "claimed takeover command mismatch: $tkClaimedCommand"
        }
        controller.refreshAll()
        tkState = controller.state.value
        tkDetail = assertNotNull(tkState.taskDetail)
        ensure(tkState.takeoverQueued == null && tkState.takeoverBanner?.title == "Takeover queued") {
            "new run should clear queued state while the 202 notice remains dismissible: queued=${tkState.takeoverQueued} banner=${tkState.takeoverBanner}"
        }
        ensure(
            tkDetail.phase == "RUNNING" && tkDetail.rev.toInt() == tkRevBefore.toInt() + 3 &&
                tkDetail.goalVersion == tkGoalBefore && tkDetail.currentRunId == tkRun2Id &&
                tkDetail.currentRunEpoch == tkRun2Epoch && tkDetail.currentRunNodeId == nodeId,
        ) {
            "authoritative task after takeover run-2 mismatch: phase=${tkDetail.phase} rev=${tkDetail.rev} goal=${tkDetail.goalVersion} run=${tkDetail.currentRunId}/${tkDetail.currentRunEpoch} node=${tkDetail.currentRunNodeId}"
        }
        ensure(!TakeoverPlanner.evaluate(tkDetail, queued = tkState.takeoverQueued).visible) {
            "takeover card should hide in the new RUNNING run and queued state must be cleared"
        }
        controller.dismissTakeoverBanner()
        ensure(controller.state.value.takeoverBanner == null) { "takeover banner should dismiss cleanly" }
        val tkHandoffState = HandoffParser.decode(tkDetail)
        ensure(tkHandoffState is HandoffState.Available) { "takeover run-2 should expose Q1 latestHandoff: $tkHandoffState" }
        val tkHandoff = (tkHandoffState as HandoffState.Available).handoff
        ensure(tkHandoff.fromRunId == tkRunId && tkHandoff.fromEpoch == tkEpoch && tkHandoff.fromGoalVersion == tkGoalBefore) {
            "takeover handoff prior run mismatch: $tkHandoff"
        }
        ensure(tkHandoff.toRunId == tkRun2Id && tkHandoff.toEpoch == tkRun2Epoch && tkHandoff.toGoalVersion == tkGoalBefore) {
            "takeover handoff new run mismatch: $tkHandoff"
        }
        ensure(tkHandoff.priorWorkspaceRev == "W0") { "takeover handoff should preserve approval bound workspaceRev W0: ${tkHandoff.priorWorkspaceRev}" }
        ensure(
            tkHandoff.priorApprovalCount == 1 && tkHandoff.priorApprovals.single().approvalId == tkApprovalId &&
                tkHandoff.priorApprovals.single().kind == "CORRECTION" && tkHandoff.priorApprovals.single().state == "SUPERSEDED" &&
                tkHandoff.priorApprovals.single().choice == "—",
        ) {
            "takeover handoff prior approval mismatch: ${tkHandoff.priorApprovals}"
        }
        ensure(tkHandoff.manifestCount == 1 && tkHandoff.manifestDigests == listOf(tkManifest.str("manifestDigest"))) {
            "takeover handoff prior manifest mismatch: count=${tkHandoff.manifestCount} digests=${tkHandoff.manifestDigests}"
        }
        ensure(tkHandoff.instructionRefs.prior == tkHandoff.instructionRefs.new && tkHandoff.instructionRefs.prior.isNotBlank()) {
            "takeover keeps the goal version and instruction ref unchanged: ${tkHandoff.instructionRefs}"
        }
        ensure(tkHandoff.unresolvedEffects.isEmpty() && !tkHandoff.truncated && tkHandoff.warnings.isEmpty()) {
            "takeover handoff unexpected effects/truncation/warnings: effects=${tkHandoff.unresolvedEffects} truncated=${tkHandoff.truncated} warnings=${tkHandoff.warnings}"
        }
        ensure(
            tkHandoff.handoffId.startsWith("handoff-") && tkHandoff.createdAt.isNotBlank() &&
                tkHandoff.handoffDigest.matches(Regex("^sha256:[0-9a-f]{64}$")),
        ) {
            "takeover handoff identity/digest mismatch: ${tkHandoff.handoffId}/${tkHandoff.createdAt}/${tkHandoff.handoffDigest}"
        }
        ensure(HandoffParser.badges(tkHandoff).map { it.text } == listOf("$tkRunId → $tkRun2Id", "approvals: 1", "manifests: 1")) {
            "takeover handoff badges mismatch: ${HandoffParser.badges(tkHandoff).map { it.text }}"
        }
        val tkHandoffRendered = (
            tkHandoff.toString() + "\n" +
                HandoffParser.summaryRows(tkHandoff).joinToString("\n") + "\n" +
                tkHandoff.warnings.joinToString("\n")
            )
        for (forbidden in listOf("goal:web/index.html", "constraint:allow", "history:1", "summary:1", "sha256:goal", "session-cookie", "Bearer", "boundFacts")) {
            ensure(!tkHandoffRendered.contains(forbidden)) { "takeover handoff render leaked raw evidence/secret '$forbidden': $tkHandoffRendered" }
        }
        println(
            "PASS live P6 takeover WAITING_DECISION: task=$tkTaskId superseded approval=$tkApprovalId; " +
                "run=$tkRunId/epoch=$tkEpoch -> run=$tkRun2Id/epoch=$tkRun2Epoch goal=$tkGoalBefore unchanged " +
                "rev=$tkRevBefore->${tkOutcome.taskRev}->${tkDetail.rev}; command=${tkOutcome.commandId}; " +
                "handoff priorApprovals=1 SUPERSEDED manifests=1 priorWorkspaceRev=W0",
        )
        println(
            "PASS live P6 takeover errors/replay: task=$tkTaskId REV_CONFLICT/RUN_CONFLICT/EPOCH_STALE/KEY_REUSED/FORBIDDEN/NODE_FORBIDDEN/INVALID_REQUEST; " +
                "cached 202 replay; INVALID_TASK_STATE on repeat while QUEUED; latestHandoff null while QUEUED",
        )

        // Pending-steer task: the UI guard is stricter than the server, which
        // allows takeover in a safe phase and expires in-flight controls.
        val (tkSteerTaskId, tkSteerRunId, tkSteerEpoch) = createRunningTask(controller, "takeover-steer")
        var tkSteerDetail = assertNotNull(controller.state.value.taskDetail)
        ensure(tkSteerDetail.phase == "RUNNING") { "pending-steer takeover seed phase ${tkSteerDetail.phase} != RUNNING" }
        val tkActiveRaw = rawTakeover(tkSteerDetail, "android live takeover while RUNNING", expectedRev = (tkSteerDetail.rev.toInt() - 1).toString())
        ensure(
            tkActiveRaw.first == 409 && tkActiveRaw.second.str("code") == "INVALID_TASK_STATE" &&
                tkActiveRaw.second.str("message").contains("cancel/stop before takeover"),
        ) {
            "active-turn takeover should be rejected before rev: HTTP ${tkActiveRaw.first} ${tkActiveRaw.second}"
        }
        val tkActiveLocal = controller.requestTakeover(tkSteerDetail, "android live active probe")
        ensure(
            tkActiveLocal is TakeoverResult.Failure && tkActiveLocal.failure.code == "INVALID_TASK_STATE" &&
                tkActiveLocal.failure.message.contains("cancel/stop before takeover") && !tkActiveLocal.failure.shouldRefresh,
        ) {
            "local active-phase takeover should be rejected: $tkActiveLocal"
        }
        ensure(controller.state.value.takeoverBanner == null && controller.state.value.takeoverQueued == null) {
            "rejected active-phase takeover must not set queued/banner state"
        }
        val tkSteerResult = controller.requestSteer(tkSteerDetail, "focus before takeover")
        ensure(tkSteerResult is SteerResult.Success) { "seed steer before takeover failed: $tkSteerResult" }
        val tkSteerCommandId = (tkSteerResult as SteerResult.Success).outcome.commandId
        holdTask(tkSteerTaskId, api)
        controller.refreshDetail(tkSteerTaskId)
        tkSteerDetail = assertNotNull(controller.state.value.taskDetail)
        ensure(
            tkSteerDetail.phase == "HOLDING" && tkSteerDetail.latestControlCommand?.commandId == tkSteerCommandId &&
                tkSteerDetail.latestControlCommand?.status == "PENDING",
        ) {
            "pending steer before takeover mismatch: phase=${tkSteerDetail.phase} latest=${tkSteerDetail.latestControlCommand}"
        }
        val tkSteerEval = TakeoverPlanner.evaluate(tkSteerDetail)
        ensure(
            tkSteerEval.visible && tkSteerEval.anyBusy != null && !tkSteerEval.available &&
                tkSteerEval.stateText!!.contains("Steer active turn command $tkSteerCommandId (PENDING) is in flight"),
        ) {
            "pending-steer takeover gating mismatch: $tkSteerEval"
        }
        val tkSteerLocal = controller.requestTakeover(tkSteerDetail, "android live pending steer probe")
        ensure(
            tkSteerLocal is TakeoverResult.Failure && tkSteerLocal.failure.code == "CONTROL_IN_PROGRESS" &&
                !tkSteerLocal.failure.shouldRefresh && controller.state.value.takeoverBanner == null,
        ) {
            "local takeover with pending steer should be rejected: $tkSteerLocal"
        }
        val tkSteerRaw = rawTakeover(tkSteerDetail, "android live takeover with pending steer")
        ensure(tkSteerRaw.first == 202 && tkSteerRaw.second.str("phase") == "QUEUED") {
            "raw takeover in HOLDING with pending steer should queue: HTTP ${tkSteerRaw.first} ${tkSteerRaw.second}"
        }
        val tkSteerTakeoverCommandId = tkSteerRaw.second.str("commandId")
        val tkSteerTakeoverRev = tkSteerRaw.second.str("taskRev")
        controller.refreshDetail(tkSteerTaskId)
        tkSteerDetail = assertNotNull(controller.state.value.taskDetail)
        ensure(
            tkSteerDetail.phase == "QUEUED" && tkSteerDetail.rev == tkSteerTakeoverRev &&
                tkSteerDetail.currentRunId == null && tkSteerDetail.latestHandoff == null,
        ) {
            "raw takeover with pending steer should reach QUEUED: phase=${tkSteerDetail.phase} rev=${tkSteerDetail.rev}"
        }
        val tkExpiredSteer = assertNotNull(tkSteerDetail.latestControlCommand)
        ensure(tkExpiredSteer.commandId == tkSteerCommandId && tkExpiredSteer.kind == "STEER_RUN" && tkExpiredSteer.status == "EXPIRED") {
            "takeover should expire the in-flight steer: $tkExpiredSteer"
        }
        ensure(tkSteerDetail.approvals.isEmpty()) { "takeover with pending steer should not create/supersede approvals: ${tkSteerDetail.approvals}" }
        val tkSteerRun2Claim = claimStartRun(tkSteerTaskId, tkSteerTakeoverCommandId)
        val tkSteerRun2Id = tkSteerRun2Claim.str("runId")
        val tkSteerRun2Epoch = tkSteerRun2Claim.str("epoch")
        ensure(tkSteerRun2Id != tkSteerRunId && tkSteerRun2Epoch == "2") {
            "pending-steer takeover should start run-2/epoch-2: run=$tkSteerRun2Id epoch=$tkSteerRun2Epoch"
        }
        controller.refreshAll()
        tkSteerDetail = assertNotNull(controller.state.value.taskDetail)
        ensure(
            tkSteerDetail.phase == "RUNNING" && tkSteerDetail.currentRunId == tkSteerRun2Id &&
                tkSteerDetail.currentRunEpoch == tkSteerRun2Epoch && tkSteerDetail.currentRunNodeId == nodeId,
        ) {
            "task after pending-steer takeover run-2 mismatch: phase=${tkSteerDetail.phase} run=${tkSteerDetail.currentRunId}/${tkSteerDetail.currentRunEpoch}"
        }
        ensure(tkSteerDetail.latestControlCommand?.commandId == tkSteerCommandId && tkSteerDetail.latestControlCommand?.status == "EXPIRED") {
            "old expired steer should remain the latest control until new controls: ${tkSteerDetail.latestControlCommand}"
        }
        val tkSteerHandoffState = HandoffParser.decode(tkSteerDetail)
        ensure(tkSteerHandoffState is HandoffState.Available) { "pending-steer takeover should expose a handoff: $tkSteerHandoffState" }
        val tkSteerHandoff = (tkSteerHandoffState as HandoffState.Available).handoff
        ensure(
            tkSteerHandoff.fromRunId == tkSteerRunId && tkSteerHandoff.toRunId == tkSteerRun2Id &&
                tkSteerHandoff.fromGoalVersion == "1" && tkSteerHandoff.toGoalVersion == "1",
        ) {
            "pending-steer handoff run/goal mismatch: $tkSteerHandoff"
        }
        ensure(
            tkSteerHandoff.priorApprovals.isEmpty() && tkSteerHandoff.priorApprovalCount == 0 &&
                tkSteerHandoff.manifestCount == 0 && tkSteerHandoff.priorWorkspaceRev == "—" &&
                tkSteerHandoff.unresolvedEffects.isEmpty() && !tkSteerHandoff.truncated &&
                tkSteerHandoff.warnings.isEmpty(),
        ) {
            "pending-steer handoff should be minimal: priorWorkspaceRev=${tkSteerHandoff.priorWorkspaceRev} approvals=${tkSteerHandoff.priorApprovals} manifests=${tkSteerHandoff.manifests} warnings=${tkSteerHandoff.warnings}"
        }
        ensure(tkSteerHandoff.instructionRefs.prior == tkSteerHandoff.instructionRefs.new) {
            "pending-steer handoff instruction refs should match (goal unchanged): ${tkSteerHandoff.instructionRefs}"
        }
        println(
            "PASS live P6 takeover pending-steer: task=$tkSteerTaskId UI guard CONTROL_IN_PROGRESS; raw takeover=202; " +
                "steer=$tkSteerCommandId EXPIRED; run=$tkSteerRunId/epoch=$tkSteerEpoch -> run=$tkSteerRun2Id/epoch=$tkSteerRun2Epoch; " +
                "handoff priorApprovals=0 manifests=0",
        )

        liveCrossNodeTakeoverScenario(api, controller)

        // 19. Auto-refresh tick runs silently against the live stack.
        ensure(controller.autoRefreshTick()) { "auto-refresh tick should run when enabled and idle" }
        ensure(controller.state.value.tasksError == null) { "auto-refresh produced an error: ${controller.state.value.tasksError}" }
        println("PASS live auto-refresh tick")
    }

    /**
     * P6 cross-node takeover scenario (kept in its own method so the main live
     * scenario method stays below the JVM method-bytecode limit): P1 nodes
     * online/lastSeen/current exclusion, target validation, EXPORT_PENDING →
     * READY → CLAIMED relay with export/download/claim + handoff, and an
     * export-failure FAILED+BLOCKED path.
     */
    private suspend fun liveCrossNodeTakeoverScenario(api: NodeClientApi, controller: ClientController) {
        // 18. P6 cross-node run takeover: node picker data (online/lastSeen,
        //     current exclusion), target validation (unknown/foreign/offline),
        //     cross-node 202 EXPORT_PENDING, export claim/receipt, bundle
        //     upload/download relay, READY → target claim CLAIMED, run-2 +
        //     handoff, and export-failure FAILED+BLOCKED fail-closed.
        val crossTarget = secondNodeId
        val crossForeign = foreignNodeId
        val crossOffline = offlineNodeId
        ensure(project != "P8") { "live project must not be P8 for the foreign-node probe" }
        heartbeat(null, nodeId = crossTarget, projectId = project)
        heartbeat(null, nodeId = crossForeign, projectId = "P8")
        heartbeat(null, nodeId = crossOffline, projectId = project)

        val (xkTaskId, xkRunId, xkEpoch) = createRunningTask(controller, "cross-node-takeover")
        var xkDetail = assertNotNull(controller.state.value.taskDetail)
        ensure(xkDetail.currentRunNodeId == nodeId) { "cross seed currentRunNodeId mismatch: ${xkDetail.currentRunNodeId}" }
        val xkManifest = storeManifest(xkRunId, "1", 333, "sha256:p0-xk-run-1")
        val xkApprovalId = openCorrectionApproval(xkTaskId, xkRunId, xkEpoch, api)
        controller.refreshDetail(xkTaskId)
        xkDetail = assertNotNull(controller.state.value.taskDetail)
        ensure(xkDetail.phase == "WAITING_DECISION" && xkDetail.currentRunNodeId == nodeId) {
            "cross takeover seed mismatch: phase=${xkDetail.phase} node=${xkDetail.currentRunNodeId}"
        }
        val xkApproval = xkDetail.approvals.first { it.approvalId == xkApprovalId }
        val xkRevBefore = xkDetail.rev
        val xkGoalBefore = xkDetail.goalVersion

        // P1 nodes for the task project: N3/N4 online, N6 offline after the
        // online window; the foreign N5 (P8) is not in P9's directory.
        controller.loadNodes(xkDetail.projectId)
        var xkNodes = controller.state.value.nodes
        ensure(controller.state.value.nodesProjectId == xkDetail.projectId) {
            "loaded nodes project mismatch: ${controller.state.value.nodesProjectId}"
        }
        ensure(xkNodes.any { it.nodeId == nodeId }) { "current node missing from project nodes: ${xkNodes.map { it.nodeId }}" }
        ensure(xkNodes.any { it.nodeId == crossTarget && it.online == true }) {
            "second node should be online in P1: ${xkNodes.map { it.nodeId to it.online }}"
        }
        ensure(xkNodes.none { it.nodeId == crossForeign }) { "foreign node must not be in project P9 nodes: ${xkNodes.map { it.nodeId }}" }
        val initialPicker = TakeoverTargetPicker.build(xkDetail, xkNodes, false, null, "", null, safePhase = true)
        ensure(initialPicker.sourceNodeId == nodeId) { "picker source mismatch: ${initialPicker.sourceNodeId}" }
        ensure(initialPicker.options.first().nodeId == "" && initialPicker.options.first().enabled) {
            "same-node must be the default enabled option: ${initialPicker.options.map { it.nodeId to it.enabled }}"
        }
        ensure(initialPicker.options.none { it.nodeId == nodeId }) { "current node must be excluded from cross-node targets" }
        ensure(initialPicker.options.any { it.nodeId == crossTarget && it.enabled && it.online == true }) {
            "online target node should be selectable: ${initialPicker.options.map { it.label }}"
        }
        ensure(initialPicker.options.none { it.nodeId == crossForeign }) { "foreign node must not be offered" }
        val crossPicker = TakeoverTargetPicker.build(xkDetail, xkNodes, false, null, crossTarget, null, safePhase = true)
        ensure(crossPicker.selectedTargetNodeId == crossTarget && crossPicker.infoText.contains("Cross-node takeover selected")) {
            "cross-node selection info mismatch: ${crossPicker.infoText}"
        }

        // Server target validation probes: unknown and foreign targets fail
        // before any task side effects.
        val xkUnknown = rawTakeover(xkDetail, "android live cross unknown target", targetNodeId = "N-target-missing")
        ensure(xkUnknown.first == 409 && xkUnknown.second.str("code") == "TARGET_NODE_UNAVAILABLE") {
            "unknown cross target should be TARGET_NODE_UNAVAILABLE: HTTP ${xkUnknown.first} ${xkUnknown.second}"
        }
        val xkForeign = rawTakeover(xkDetail, "android live cross foreign target", targetNodeId = crossForeign)
        ensure(xkForeign.first == 409 && xkForeign.second.str("code") == "TARGET_NODE_UNAVAILABLE") {
            "foreign cross target should be TARGET_NODE_UNAVAILABLE: HTTP ${xkForeign.first} ${xkForeign.second}"
        }
        // Offline target: let the offline node's heartbeat age past the
        // coordinator's online window (short in the live stack), then refresh
        // the online target and re-check both the node list and the server.
        var offlineProbed = false
        if (onlineWindowSeconds in 1..30) {
            delay(onlineWindowSeconds * 1000L + 1500L)
            heartbeat(null, nodeId = crossTarget, projectId = project)
            controller.loadNodes(xkDetail.projectId)
            xkNodes = controller.state.value.nodes
            ensure(xkNodes.any { it.nodeId == crossOffline && it.online == false }) {
                "offline node should report online=false after the window: ${xkNodes.map { it.nodeId to it.online }}"
            }
            val offlinePicker = TakeoverTargetPicker.build(xkDetail, xkNodes, false, null, "", null, safePhase = true)
            ensure(offlinePicker.options.any { it.nodeId == crossOffline && !it.enabled && it.online == false }) {
                "offline node must be shown disabled: ${offlinePicker.options.map { it.label }}"
            }
            val xkOffline = rawTakeover(xkDetail, "android live cross offline target", targetNodeId = crossOffline)
            ensure(xkOffline.first == 409 && xkOffline.second.str("code") == "TARGET_NODE_UNAVAILABLE" && xkOffline.second.str("message").contains("offline")) {
                "offline cross target should be TARGET_NODE_UNAVAILABLE(offline): HTTP ${xkOffline.first} ${xkOffline.second}"
            }
            offlineProbed = true
        }
        controller.refreshDetail(xkTaskId)
        xkDetail = assertNotNull(controller.state.value.taskDetail)
        ensure(xkDetail.phase == "WAITING_DECISION" && xkDetail.rev == xkRevBefore && xkDetail.currentRunId == xkRunId) {
            "failed cross-target probes must not mutate the task: phase=${xkDetail.phase} rev=${xkDetail.rev}"
        }
        ensure(xkDetail.approvals.first { it.approvalId == xkApprovalId }.state == "PENDING") {
            "failed cross-target probes must not supersede the approval"
        }

        // Local offline target is rejected before any POST; a foreign/unknown
        // target that passes local checks surfaces the server error, refreshes
        // task/list/nodes and leaves the confirmation snapshot intact.
        if (offlineProbed) {
            val localOffline = controller.requestTakeover(xkDetail, "android live local offline target", crossOffline)
            ensure(
                localOffline is TakeoverResult.Failure &&
                    localOffline.failure.code == "TARGET_NODE_UNAVAILABLE" &&
                    localOffline.failure.message.contains("offline") &&
                    !localOffline.failure.shouldRefresh,
            ) {
                "local offline target should be rejected without a POST: $localOffline"
            }
            ensure(controller.state.value.actionError == null && controller.state.value.takeoverBanner == null) {
                "local offline rejection must not set actionError/banner"
            }
        }
        val foreignViaClient = controller.requestTakeover(xkDetail, "android live cross foreign via client", crossForeign)
        ensure(
            foreignViaClient is TakeoverResult.Failure &&
                foreignViaClient.failure.code == "TARGET_NODE_UNAVAILABLE" &&
                foreignViaClient.failure.shouldRefresh &&
                foreignViaClient.failure.message.contains("Choose an online target node in the same project or same-node takeover"),
        ) {
            "foreign target via client should refresh and map TARGET_NODE_UNAVAILABLE: $foreignViaClient"
        }
        ensure(controller.state.value.actionError?.message?.contains("TARGET_NODE_UNAVAILABLE") == true) {
            "foreign target failure should surface in the action error: ${controller.state.value.actionError}"
        }
        xkDetail = assertNotNull(controller.state.value.taskDetail)
        ensure(xkDetail.phase == "WAITING_DECISION" && xkDetail.rev == xkRevBefore) {
            "foreign target failure must not mutate the task: phase=${xkDetail.phase} rev=${xkDetail.rev}"
        }
        ensure(controller.state.value.nodesProjectId == xkDetail.projectId) {
            "TARGET_NODE_UNAVAILABLE should refresh project nodes: ${controller.state.value.nodesProjectId}"
        }

        // Valid cross-node takeover: targetNodeId in the body/key, 202 with
        // takeoverId + state EXPORT_PENDING; task QUEUED, latestHandoff null.
        val xkReason = "android live cross-node takeover"
        val xkKey = TakeoverPlanner.idempotencyKey(xkDetail, xkReason, crossTarget)
        val xkSameKey = TakeoverPlanner.idempotencyKey(xkDetail, xkReason)
        ensure(xkKey != xkSameKey && xkKey.contains(":$crossTarget:")) { "cross key should include target: $xkKey" }
        heartbeat(null, nodeId = crossTarget, projectId = project)
        controller.loadNodes(xkDetail.projectId)
        val xkTakeover = controller.requestTakeover(xkDetail, "  $xkReason  ", crossTarget)
        ensure(xkTakeover is TakeoverResult.Success) { "cross-node takeover should queue: $xkTakeover" }
        val xkOutcome = (xkTakeover as TakeoverResult.Success).outcome
        ensure(
            xkOutcome.crossNode && xkOutcome.takeoverId?.startsWith("takeover-") == true &&
                xkOutcome.state == "EXPORT_PENDING" && xkOutcome.sourceNodeId == nodeId &&
                xkOutcome.targetNodeId == crossTarget && xkOutcome.commandId.isNotBlank() &&
                xkOutcome.exportCommandId == xkOutcome.commandId,
        ) {
            "cross takeover outcome mismatch: $xkOutcome"
        }
        ensure(
            xkOutcome.message.contains("Cross-node takeover ${xkOutcome.takeoverId} is EXPORT_PENDING") &&
                xkOutcome.message.contains("source node $nodeId") &&
                xkOutcome.message.contains("target node $crossTarget") &&
                xkOutcome.message.contains("export command ${xkOutcome.commandId}") &&
                xkOutcome.message.contains("This is not complete yet") &&
                xkOutcome.message.contains("awaiting workspace export/relay and the target node's new START_RUN"),
        ) {
            "cross queued wording mismatch: ${xkOutcome.message}"
        }
        ensure(!xkOutcome.message.contains("cancelled") && !xkOutcome.message.contains("approved") && !xkOutcome.message.contains("Takeover complete")) {
            "cross 202 must not claim completion/cancellation/approval: ${xkOutcome.message}"
        }
        val xkTakeoverId = xkOutcome.takeoverId!!
        var xkState = controller.state.value
        ensure(
            xkState.takeoverBanner == xkOutcome && xkState.takeoverQueued == null &&
                xkState.actionError == null && !xkState.takeoverInFlight,
        ) {
            "cross takeover state mismatch: banner=${xkState.takeoverBanner} queued=${xkState.takeoverQueued} error=${xkState.actionError}"
        }
        xkDetail = assertNotNull(xkState.taskDetail)
        ensure(
            xkDetail.phase == "QUEUED" && xkDetail.rev == (xkRevBefore.toInt() + 1).toString() &&
                xkDetail.goalVersion == xkGoalBefore && xkDetail.currentRunId == null &&
                xkDetail.currentRunNodeId == null && xkDetail.latestHandoff == null,
        ) {
            "authoritative task after cross 202 mismatch: phase=${xkDetail.phase} rev=${xkDetail.rev} run=${xkDetail.currentRunId} node=${xkDetail.currentRunNodeId}"
        }
        ensure(xkDetail.approvals.first { it.approvalId == xkApprovalId }.state == "SUPERSEDED") {
            "cross takeover should supersede the pending approval: ${xkDetail.approvals}"
        }
        val xkPendingRecordState = TakeoverRecordParser.decode(xkDetail)
        ensure(xkPendingRecordState is TakeoverRecordState.Available) {
            "Q1 latestTakeover should be EXPORT_PENDING after cross 202: $xkPendingRecordState"
        }
        val xkPendingRecord = (xkPendingRecordState as TakeoverRecordState.Available).record
        ensure(
            xkPendingRecord.state == "EXPORT_PENDING" && xkPendingRecord.takeoverId == xkTakeoverId &&
                xkPendingRecord.sourceNodeId == nodeId && xkPendingRecord.targetNodeId == crossTarget &&
                xkPendingRecord.exportCommandId == xkOutcome.commandId && xkPendingRecord.startCommandId == "—" &&
                xkPendingRecord.toRunId == "—" && xkPendingRecord.bundleDigest == "—" &&
                xkPendingRecord.bundleSize == "—" && xkPendingRecord.error == "—",
        ) {
            "EXPORT_PENDING latestTakeover mismatch: $xkPendingRecord"
        }
        val xkPendingEval = TakeoverPlanner.evaluate(xkDetail)
        ensure(
            xkPendingEval.visible && xkPendingEval.hasLatestTakeover && xkPendingEval.takeoverInProgress &&
                !xkPendingEval.available && xkPendingEval.latestTakeoverState == "EXPORT_PENDING" &&
                xkPendingEval.stateText!!.contains("Takeover in progress (EXPORT_PENDING) — exporting workspace from node $nodeId to node $crossTarget; task is QUEUED.") &&
                xkPendingEval.stateText!!.contains("This is not complete yet"),
        ) {
            "EXPORT_PENDING gating/text mismatch: $xkPendingEval"
        }
        val xkExportCommandId = xkOutcome.commandId
        val xkExportPendingCommand = getCommand(xkExportCommandId)
        ensure(
            xkExportPendingCommand.str("kind") == "EXPORT_WORKSPACE" &&
                xkExportPendingCommand.str("status") == "PENDING" &&
                xkExportPendingCommand.str("targetNodeId") == nodeId &&
                xkExportPendingCommand.str("takeoverId") == xkTakeoverId &&
                xkExportPendingCommand.str("runId") == xkRunId &&
                xkExportPendingCommand.str("expectedPhase") == "QUEUED",
        ) {
            "queued EXPORT_WORKSPACE command mismatch: $xkExportPendingCommand"
        }
        val xkRepeat = controller.requestTakeover(xkDetail, "android live repeat cross", crossTarget)
        ensure(
            xkRepeat is TakeoverResult.Failure && xkRepeat.failure.message.contains("already in progress") &&
                !xkRepeat.failure.shouldRefresh,
        ) {
            "local repeat while EXPORT_PENDING should be rejected: $xkRepeat"
        }
        println(
            "PASS live P6 cross-node request/validation: task=$xkTaskId nodes online/lastSeen current-excluded; " +
                "TARGET_NODE_UNAVAILABLE unknown/foreign" + (if (offlineProbed) "/offline" else " (offline skipped: window=$onlineWindowSeconds)") +
                "; local offline no POST; takeover=$xkTakeoverId target=$crossTarget state=EXPORT_PENDING " +
                "rev=$xkRevBefore->${xkDetail.rev} goal=$xkGoalBefore unchanged; latestHandoff null",
        )

        // Source node claims EXPORT_WORKSPACE without a lease and confirms
        // APPLIED (record-only); it then uploads the workspace bundle.
        val xkExportClaim = claimCommand(xkExportCommandId)
        ensure(xkExportClaim.str("runId") == xkRunId && xkExportClaim.str("epoch") == xkEpoch) {
            "export claim binding mismatch: $xkExportClaim"
        }
        ensure(xkExportClaim["lease"] is JsonNull && xkExportClaim["expiresAt"] is JsonNull) {
            "export claim should be lease-less: $xkExportClaim"
        }
        submitReceipt(xkExportClaim, "APPLIED", "android live workspace exported")
        controller.refreshDetail(xkTaskId)
        var xkAfterExport = assertNotNull(controller.state.value.taskDetail)
        ensure(
            xkAfterExport.phase == "QUEUED" && xkAfterExport.rev == (xkRevBefore.toInt() + 1).toString() &&
                xkAfterExport.currentRunId == null && xkAfterExport.latestHandoff == null,
        ) {
            "export APPLIED receipt must be record-only: phase=${xkAfterExport.phase} rev=${xkAfterExport.rev}"
        }
        val xkExportDone = getCommand(xkExportCommandId)
        ensure(xkExportDone.str("status") == "APPLIED" && xkExportDone.str("takeoverId") == xkTakeoverId) {
            "export command after APPLIED mismatch: $xkExportDone"
        }
        val xkArchive = "android-live-workspace-bundle-v1".toByteArray(Charsets.UTF_8)
        val xkDigest = "sha256:" + sha256Hex(xkArchive)
        val xkUpload = uploadBundle(xkTakeoverId, xkArchive, xkDigest, nodeId = nodeId)
        ensure(xkUpload.first == 200) { "bundle upload should succeed: HTTP ${xkUpload.first} ${xkUpload.second}" }
        val xkUploaded = xkUpload.second
        val xkStartCommandId = xkUploaded.str("startCommandId")
        ensure(
            xkUploaded.str("state") == "READY" && xkUploaded.str("targetNodeId") == crossTarget &&
                xkUploaded.str("bundleDigest") == xkDigest &&
                xkUploaded["bundleSize"]?.jsonPrimitive?.content == xkArchive.size.toString(),
        ) {
            "bundle upload response mismatch: $xkUploaded"
        }
        controller.refreshDetail(xkTaskId)
        xkState = controller.state.value
        ensure(xkState.takeoverBanner == null && xkState.takeoverQueued == null) {
            "READY progress should retire the local queued banner: banner=${xkState.takeoverBanner}"
        }
        xkAfterExport = assertNotNull(xkState.taskDetail)
        ensure(xkAfterExport.phase == "QUEUED" && xkAfterExport.currentRunId == null) {
            "READY should keep the task QUEUED with no run yet: ${xkAfterExport.phase}/${xkAfterExport.currentRunId}"
        }
        val xkReadyRecordState = TakeoverRecordParser.decode(xkAfterExport)
        ensure(xkReadyRecordState is TakeoverRecordState.Available) { "READY latestTakeover should decode: $xkReadyRecordState" }
        val xkReadyRecord = (xkReadyRecordState as TakeoverRecordState.Available).record
        ensure(
            xkReadyRecord.state == "READY" && xkReadyRecord.startCommandId == xkStartCommandId &&
                xkReadyRecord.bundleDigest == xkDigest && xkReadyRecord.bundleSize == xkArchive.size.toString() &&
                xkReadyRecord.toRunId == "—" && xkReadyRecord.error == "—",
        ) {
            "READY latestTakeover mismatch: $xkReadyRecord"
        }
        val xkReadyEval = TakeoverPlanner.evaluate(xkAfterExport)
        ensure(
            xkReadyEval.visible && xkReadyEval.takeoverInProgress && !xkReadyEval.available &&
                xkReadyEval.latestTakeoverState == "READY" &&
                xkReadyEval.stateText!!.contains("Takeover in progress (READY) — workspace bundle ready and awaiting target node $crossTarget to claim the new START_RUN.") &&
                xkReadyEval.stateText!!.contains("Task is QUEUED; this is not complete yet; the run handoff card appears after the new run starts."),
        ) {
            "READY gating/text mismatch: $xkReadyEval"
        }
        ensure(
            TakeoverRecordParser.stateDetail(xkReadyRecord, "QUEUED").contains("size ${xkArchive.size} bytes") &&
                TakeoverRecordParser.stateDetail(xkReadyRecord, "QUEUED").contains("not complete yet"),
        ) {
            "READY progress text mismatch: ${TakeoverRecordParser.stateDetail(xkReadyRecord, "QUEUED")}"
        }

        // Download auth: only the target node can fetch the bundle; the source
        // node, user/no header and archive-cleared states are rejected.
        val xkUserDownload = coordinatorRequest("GET", "/v1/takeovers/$xkTakeoverId/workspace-bundle")
        ensure(xkUserDownload.first == 401) { "user/no-header bundle download should be 401: HTTP ${xkUserDownload.first} ${xkUserDownload.second}" }
        val xkSourceDownload = downloadBundle(xkTakeoverId, nodeId = nodeId)
        ensure(xkSourceDownload.first == 403 && xkSourceDownload.second.str("code") == "NODE_FORBIDDEN") {
            "source-node bundle download should be 403 NODE_FORBIDDEN: HTTP ${xkSourceDownload.first} ${xkSourceDownload.second}"
        }
        val xkTargetDownload = downloadBundle(xkTakeoverId, nodeId = crossTarget)
        ensure(xkTargetDownload.first == 200) { "target bundle download should succeed: HTTP ${xkTargetDownload.first} ${xkTargetDownload.second}" }
        ensure(
            xkTargetDownload.second.str("format") == "tar.gz" && xkTargetDownload.second.str("digest") == xkDigest &&
                xkTargetDownload.second["size"]?.jsonPrimitive?.content == xkArchive.size.toString() &&
                Base64.getDecoder().decode(xkTargetDownload.second.str("archiveBase64")).contentEquals(xkArchive),
        ) {
            "target bundle download payload mismatch: ${xkTargetDownload.second}"
        }

        // Target node N4 claims the queued START_RUN: run-2/epoch-2, takeover
        // CLAIMED + toRunId, and a handoff from the closed run-1.
        val xkTargetClaim = claimCommand(xkStartCommandId, nodeId = crossTarget)
        val xkRun2Id = xkTargetClaim.str("runId")
        val xkRun2Epoch = xkTargetClaim.str("epoch")
        ensure(xkRun2Id != xkRunId && xkRun2Epoch == (xkEpoch.toInt() + 1).toString()) {
            "target node should claim run-2/epoch-2: run=$xkRun2Id epoch=$xkRun2Epoch (run1=$xkRunId)"
        }
        val xkClaimedStart = getCommand(xkStartCommandId)
        ensure(
            xkClaimedStart.str("status") == "ACCEPTED" && xkClaimedStart.str("takeoverId") == xkTakeoverId &&
                xkClaimedStart.str("takeoverFromRunId") == xkRunId && xkClaimedStart.str("targetNodeId") == crossTarget,
        ) {
            "claimed target START_RUN mismatch: $xkClaimedStart"
        }
        submitReceipt(xkTargetClaim, "APPLIED", "android live target claimed run")
        val xkStartAfterReceipt = getCommand(xkStartCommandId)
        ensure(xkStartAfterReceipt.str("status") == "APPLIED") {
            "target START_RUN receipt should be APPLIED: $xkStartAfterReceipt"
        }
        controller.refreshAll()
        xkState = controller.state.value
        xkDetail = assertNotNull(xkState.taskDetail)
        ensure(xkState.takeoverBanner == null && xkState.takeoverQueued == null) {
            "CLAIMED progress should not leave a queued banner: banner=${xkState.takeoverBanner}"
        }
        ensure(
            xkDetail.phase == "RUNNING" && xkDetail.rev.toInt() == xkRevBefore.toInt() + 3 &&
                xkDetail.goalVersion == xkGoalBefore && xkDetail.currentRunId == xkRun2Id &&
                xkDetail.currentRunEpoch == xkRun2Epoch && xkDetail.currentRunNodeId == crossTarget,
        ) {
            "authoritative task after target claim mismatch: phase=${xkDetail.phase} rev=${xkDetail.rev} goal=${xkDetail.goalVersion} run=${xkDetail.currentRunId}/${xkDetail.currentRunEpoch} node=${xkDetail.currentRunNodeId}"
        }
        val xkClaimedRecordState = TakeoverRecordParser.decode(xkDetail)
        ensure(xkClaimedRecordState is TakeoverRecordState.Available) { "CLAIMED latestTakeover should decode: $xkClaimedRecordState" }
        val xkClaimedRecord = (xkClaimedRecordState as TakeoverRecordState.Available).record
        ensure(
            xkClaimedRecord.state == "CLAIMED" && xkClaimedRecord.toRunId == xkRun2Id &&
                xkClaimedRecord.startCommandId == xkStartCommandId && xkClaimedRecord.sourceNodeId == nodeId &&
                xkClaimedRecord.targetNodeId == crossTarget && xkClaimedRecord.bundleDigest == xkDigest &&
                xkClaimedRecord.bundleSize == xkArchive.size.toString() && xkClaimedRecord.error == "—",
        ) {
            "CLAIMED latestTakeover mismatch: $xkClaimedRecord"
        }
        // Progress metadata never contains archive bytes or unknown raw fields.
        val xkRawProgressKeys = (xkDetail.latestTakeover as? JsonObject)?.keys ?: emptySet()
        ensure("archive" !in xkRawProgressKeys && "archiveBase64" !in xkRawProgressKeys) {
            "latestTakeover must not expose archive bytes: $xkRawProgressKeys"
        }
        val xkArchiveBase64 = Base64.getEncoder().encodeToString(xkArchive)
        ensure(
            !xkDetail.latestTakeover.toString().contains(xkArchiveBase64) &&
                !xkDetail.latestTakeover.toString().contains("android-live-workspace-bundle-v1") &&
                !xkClaimedRecord.toString().contains(xkArchiveBase64),
        ) {
            "latestTakeover must never contain archive bytes"
        }
        val xkHandoffState = HandoffParser.decode(xkDetail)
        ensure(xkHandoffState is HandoffState.Available) { "target-claimed run-2 should expose latestHandoff: $xkHandoffState" }
        val xkHandoff = (xkHandoffState as HandoffState.Available).handoff
        ensure(
            xkHandoff.fromRunId == xkRunId && xkHandoff.toRunId == xkRun2Id &&
                xkHandoff.fromGoalVersion == "1" && xkHandoff.toGoalVersion == "1" &&
                xkHandoff.priorWorkspaceRev == "W0" && xkHandoff.priorApprovalCount == 1 &&
                xkHandoff.priorApprovals.single().state == "SUPERSEDED" &&
                xkHandoff.manifestCount == 1 && xkHandoff.manifestDigests == listOf(xkManifest.str("manifestDigest")) &&
                xkHandoff.instructionRefs.prior == xkHandoff.instructionRefs.new &&
                xkHandoff.unresolvedEffects.isEmpty() && !xkHandoff.truncated && xkHandoff.warnings.isEmpty(),
        ) {
            "cross-node handoff mismatch: from=${xkHandoff.fromRunId}->${xkHandoff.toRunId} goal=${xkHandoff.fromGoalVersion}->${xkHandoff.toGoalVersion} priorApprovals=${xkHandoff.priorApprovals} manifests=${xkHandoff.manifests} warnings=${xkHandoff.warnings}"
        }
        ensure(HandoffParser.badges(xkHandoff).map { it.text } == listOf("$xkRunId → $xkRun2Id", "approvals: 1", "manifests: 1")) {
            "cross handoff badges mismatch: ${HandoffParser.badges(xkHandoff).map { it.text }}"
        }
        val xkClaimedEval = TakeoverPlanner.evaluate(xkDetail)
        ensure(
            xkClaimedEval.visible && !xkClaimedEval.takeoverInProgress && !xkClaimedEval.available &&
                xkClaimedEval.latestTakeoverState == "CLAIMED" &&
                xkClaimedEval.stateText!!.contains("Latest takeover CLAIMED by target node $crossTarget — new run $xkRun2Id is RUNNING.") &&
                xkClaimedEval.stateText!!.contains("not task completion or approval"),
        ) {
            "CLAIMED gating/text mismatch: $xkClaimedEval"
        }
        // Terminal START_RUN receipt clears the stored archive; the target
        // download now fails closed with bundle-unavailable while metadata stays.
        val xkClearedDownload = downloadBundle(xkTakeoverId, nodeId = crossTarget)
        ensure(
            xkClearedDownload.first == 409 &&
                xkClearedDownload.second.str("code") == "TAKEOVER_BUNDLE_UNAVAILABLE",
        ) {
            "bundle download after terminal receipt should be TAKEOVER_BUNDLE_UNAVAILABLE: HTTP ${xkClearedDownload.first} ${xkClearedDownload.second}"
        }
        // Historical CLAIMED stays visible but does not block a new takeover
        // once the new run returns to a safe phase.
        holdTask(xkTaskId, api)
        controller.refreshDetail(xkTaskId)
        val xkSafeAgain = assertNotNull(controller.state.value.taskDetail)
        ensure(xkSafeAgain.phase == "HOLDING" && xkSafeAgain.currentRunId == xkRun2Id && xkSafeAgain.currentRunNodeId == crossTarget) {
            "new run should hold on the target node: phase=${xkSafeAgain.phase} run=${xkSafeAgain.currentRunId} node=${xkSafeAgain.currentRunNodeId}"
        }
        val xkSafeEval = TakeoverPlanner.evaluate(xkSafeAgain)
        ensure(
            xkSafeEval.visible && xkSafeEval.available && !xkSafeEval.takeoverInProgress &&
                xkSafeEval.latestTakeoverState == "CLAIMED" &&
                xkSafeEval.stateText!!.contains("Active phase HOLDING — same-node takeover is available."),
        ) {
            "historical CLAIMED should not block takeover in a safe phase: $xkSafeEval"
        }
        ensure(HandoffParser.decode(xkSafeAgain) is HandoffState.Available) {
            "handoff should remain current-run-only and available after holding run-2"
        }
        println(
            "PASS live P6 cross-node relay/progress: task=$xkTaskId takeover=$xkTakeoverId target=$crossTarget; " +
                "export=$xkExportCommandId APPLIED; upload READY digest=$xkDigest size=${xkArchive.size}; download target-only; " +
                "target claimed run=$xkRunId/epoch=$xkEpoch -> run=$xkRun2Id/epoch=$xkRun2Epoch; CLAIMED + handoff from run-1 " +
                "priorWorkspaceRev=W0 priorApprovals=1 manifests=1; archive cleared; historical CLAIMED non-blocking in HOLDING",
        )

        // 18b. Cross-node export failure: EXPORT_WORKSPACE REJECTED marks the
        //      takeover FAILED and the task BLOCKED fail-closed, with no run.
        // The offline-target probe also expired the original worker. A new
        // task requires a fresh observation of that worker in this project.
        heartbeat(null, nodeId = nodeId, projectId = project)
        controller.loadNodes(project)
        ensure(controller.state.value.nodes.any { it.nodeId == nodeId && it.online == true }) {
            "the source worker must be online for the next task"
        }
        val (xfTaskId, xfRunId, xfEpoch) = createRunningTask(controller, "cross-node-failure")
        var xfDetail = assertNotNull(controller.state.value.taskDetail)
        val xfRevBefore = xfDetail.rev
        holdTask(xfTaskId, api)
        controller.refreshDetail(xfTaskId)
        xfDetail = assertNotNull(controller.state.value.taskDetail)
        ensure(xfDetail.phase == "HOLDING" && xfDetail.currentRunNodeId == nodeId) {
            "cross failure seed mismatch: phase=${xfDetail.phase} node=${xfDetail.currentRunNodeId}"
        }
        heartbeat(null, nodeId = crossTarget, projectId = project)
        controller.loadNodes(xfDetail.projectId)
        val xfTakeover = controller.requestTakeover(xfDetail, "android live cross failure", crossTarget)
        ensure(xfTakeover is TakeoverResult.Success) { "cross failure seed takeover should queue: $xfTakeover" }
        val xfOutcome = (xfTakeover as TakeoverResult.Success).outcome
        val xfTakeoverId = xfOutcome.takeoverId ?: error("cross failure seed missing takeoverId: $xfOutcome")
        val xfExportCommandId = xfOutcome.commandId
        val xfExportClaim = claimCommand(xfExportCommandId)
        ensure(xfExportClaim.str("runId") == xfRunId && xfExportClaim.str("epoch") == xfEpoch) {
            "failure export claim binding mismatch: $xfExportClaim"
        }
        submitReceipt(xfExportClaim, "REJECTED", "android live export unsupported")
        controller.refreshAll()
        xfDetail = assertNotNull(controller.state.value.taskDetail)
        ensure(
            xfDetail.phase == "BLOCKED" && xfDetail.rev.toInt() == xfRevBefore.toInt() + 3 &&
                xfDetail.goalVersion == "1" && xfDetail.currentRunId == null &&
                xfDetail.currentRunNodeId == null && xfDetail.latestHandoff == null,
        ) {
            "export REJECTED should fail closed to BLOCKED: phase=${xfDetail.phase} rev=${xfDetail.rev} run=${xfDetail.currentRunId} handoff=${xfDetail.latestHandoff}"
        }
        ensure(controller.state.value.takeoverBanner == null && controller.state.value.takeoverQueued == null) {
            "FAILED+BLOCKED progress should clear queued banner/tracking: banner=${controller.state.value.takeoverBanner}"
        }
        val xfRecordState = TakeoverRecordParser.decode(xfDetail)
        ensure(xfRecordState is TakeoverRecordState.Available) { "FAILED latestTakeover should decode: $xfRecordState" }
        val xfRecord = (xfRecordState as TakeoverRecordState.Available).record
        ensure(
            xfRecord.state == "FAILED" && xfRecord.error.contains("android live export unsupported") &&
                xfRecord.exportCommandId == xfExportCommandId && xfRecord.startCommandId == "—" &&
                xfRecord.toRunId == "—" && xfRecord.bundleDigest == "—",
        ) {
            "FAILED latestTakeover mismatch: $xfRecord"
        }
        val xfFailedEval = TakeoverPlanner.evaluate(xfDetail)
        ensure(
            xfFailedEval.visible && !xfFailedEval.takeoverInProgress && !xfFailedEval.available &&
                xfFailedEval.latestTakeoverState == "FAILED" &&
                xfFailedEval.stateText == "Latest takeover FAILED — task is BLOCKED (BLOCKED, fail-closed); action is unavailable. See failure details below.",
        ) {
            "FAILED+BLOCKED gating/text mismatch: $xfFailedEval"
        }
        val xfProgressText = TakeoverRecordParser.stateDetail(xfRecord, "BLOCKED")
        ensure(
            xfProgressText.contains("android live export unsupported") &&
                xfProgressText.contains("(BLOCKED, fail-closed)") &&
                xfProgressText.contains("no new run was started and the workspace bundle relay did not complete"),
        ) {
            "FAILED+BLOCKED progress text mismatch: $xfProgressText"
        }
        val xfExportAfter = getCommand(xfExportCommandId)
        ensure(xfExportAfter.str("status") == "REJECTED" && xfExportAfter.str("takeoverId") == xfTakeoverId) {
            "failed export command mismatch: $xfExportAfter"
        }
        val (xfPullStatus, xfPull) = coordinatorRequest("GET", "/v1/nodes/$crossTarget/commands?afterCursor=0")
        ensure(xfPullStatus == 200) { "pull target commands after failure failed: HTTP $xfPullStatus $xfPull" }
        val xfTargetCommands = xfPull["commands"] as? JsonArray ?: JsonArray(emptyList())
        ensure(
            xfTargetCommands.none { item ->
                val command = item.jsonObject
                command["taskId"]?.jsonPrimitive?.content == xfTaskId &&
                    command["kind"]?.jsonPrimitive?.content == "START_RUN"
            },
        ) {
            "failed export must not queue a target START_RUN: ${xfTargetCommands.map { it.jsonObject["commandId"]?.jsonPrimitive?.content }}"
        }
        println(
            "PASS live P6 cross-node failure: task=$xfTaskId export=$xfExportCommandId REJECTED takeover=$xfTakeoverId state=FAILED " +
                "task=BLOCKED fail-closed; no target START_RUN; latestHandoff null; error=${xfRecord.error}",
        )
    }

}
