package com.agentconsistency.nodeclient.core

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.api.HttpRequest
import com.agentconsistency.nodeclient.core.api.JsonSupport
import com.agentconsistency.nodeclient.core.logic.PresentationTone
import com.agentconsistency.nodeclient.core.logic.TakeoverPlanner
import com.agentconsistency.nodeclient.core.logic.TakeoverRecordParser
import com.agentconsistency.nodeclient.core.logic.TakeoverTargetPicker
import com.agentconsistency.nodeclient.core.logic.TaskQueryService
import com.agentconsistency.nodeclient.core.models.NodeInfo
import com.agentconsistency.nodeclient.core.models.TakeoverAccepted
import com.agentconsistency.nodeclient.core.models.TakeoverOutcome
import com.agentconsistency.nodeclient.core.models.TakeoverRecordState
import com.agentconsistency.nodeclient.core.models.TakeoverRequest
import com.agentconsistency.nodeclient.core.models.TakeoverResult
import com.agentconsistency.nodeclient.core.models.TaskDetail
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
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

// MARK: - Shared cross-node fixtures

private fun jsonElement(raw: String): JsonElement = Json.parseToJsonElement(raw)

private fun node(
    nodeId: String = "N4",
    online: Boolean? = true,
    lastSeen: String = "2026-12-23T09:00:00Z",
    capabilityRef: String = "K1",
    harness: String? = "codex",
): NodeInfo = NodeInfo(
    nodeId = nodeId,
    capabilityRef = capabilityRef,
    lastSeen = lastSeen,
    online = online,
    availableActions = listOf("write", "read"),
    environment = harness?.let { NodeEnvironmentInfoFixture(it) },
)

// NodeEnvironmentInfo is a tiny serializable model; construct via reflection-free copy through decoding
// to avoid depending on its constructor ordering in tests.
private fun NodeEnvironmentInfoFixture(harness: String): com.agentconsistency.nodeclient.core.models.NodeEnvironmentInfo =
    JsonSupport.json.decodeFromString(com.agentconsistency.nodeclient.core.models.NodeEnvironmentInfo.serializer(), """{"harness":"$harness"}""")

private val DEFAULT_NODES: List<NodeInfo> = listOf(
    node(nodeId = "N3", online = true, lastSeen = "2026-12-23T09:00:00Z"),
    node(nodeId = "N4", online = true, lastSeen = "2026-12-23T09:00:05Z"),
    node(nodeId = "N5", online = false, lastSeen = "2026-12-23T08:00:00Z"),
    node(nodeId = "N6", online = null, lastSeen = "2026-12-23T08:30:00Z"),
)

private fun crossTask(
    taskId: String = "task-1",
    phase: String = "HOLDING",
    rev: String = "5",
    runId: String? = "run-1",
    epoch: String? = "1",
    nodeId: String? = "N3",
    goalVersion: String = "1",
    latestTakeover: JsonElement? = null,
    latestHandoff: JsonElement? = null,
): TaskDetail = taskDetail(
    taskId = taskId,
    phase = phase,
    rev = rev,
    runId = runId,
    epoch = epoch,
    currentNodeId = nodeId,
    goalVersion = goalVersion,
    latestTakeover = latestTakeover,
    latestHandoff = latestHandoff,
)

private fun expPendingRecord(
    taskId: String = "task-1",
    takeoverId: String = "takeover-1",
    state: String = "EXPORT_PENDING",
    targetNodeId: String = "N4",
    sourceNodeId: String = "N3",
    exportCommandId: String? = "cmd-export-1",
    startCommandId: String? = null,
    toRunId: String? = null,
    bundleDigest: String? = null,
    bundleSize: Int? = null,
    error: String? = null,
): JsonElement = jsonElement(
    takeoverRecordJson(
        takeoverId = takeoverId,
        taskId = taskId,
        state = state,
        fromRunId = "run-1",
        fromEpoch = "1",
        fromGoalVersion = "1",
        sourceNodeId = sourceNodeId,
        targetNodeId = targetNodeId,
        exportCommandId = exportCommandId,
        startCommandId = startCommandId,
        toRunId = toRunId,
        bundleDigest = bundleDigest,
        bundleSize = bundleSize,
        error = error,
        reason = "operator takeover",
    ),
)

private fun availableRecord(raw: JsonElement): com.agentconsistency.nodeclient.core.models.TakeoverRecord {
    val state = TakeoverRecordParser.parse(raw)
    assertTrue(state is TakeoverRecordState.Available, "expected Available progress, got $state")
    return (state as TakeoverRecordState.Available).record
}

// MARK: - Target picker

class TakeoverTargetPickerTests {
    @Test
    fun sameNodeDefaultAndOtherNodesWithOnlineLastSeenAndExclusions() {
        val task = crossTask()
        val picker = TakeoverTargetPicker.build(
            task = task,
            nodes = DEFAULT_NODES + listOf(
                node(nodeId = "N4", online = true), // duplicate id
                node(nodeId = "  ", online = true), // blank id
            ),
            loading = false,
            error = null,
            requestedTarget = "",
            safePhase = true,
            projectIdFallback = "P9",
        )
        assertEquals("N3", picker.sourceNodeId)
        assertEquals("N3", picker.sourceNodeLabel)
        assertEquals("P9", picker.projectId)
        assertEquals(listOf("", "N4", "N5", "N6"), picker.options.map { it.nodeId })
        assertEquals("Same node — fork workspace", picker.options.first().label)
        assertTrue(picker.options.first().isSameNode)
        assertTrue(picker.options.first().enabled)
        assertEquals("", picker.selectedTargetNodeId)
        assertFalse(picker.selectedIsCrossNode)
        assertEquals(3, picker.otherNodeCount)

        val n4 = picker.options.first { it.nodeId == "N4" }
        assertEquals(
            "Target node N4 — workspace bundle transfer · online · last seen 2026-12-23T09:00:05Z",
            n4.label,
        )
        assertEquals(true, n4.online)
        assertTrue(n4.enabled)
        val n5 = picker.options.first { it.nodeId == "N5" }
        assertTrue(n5.label.contains("offline"))
        assertEquals(false, n5.online)
        assertFalse(n5.enabled, "offline nodes are shown but disabled")
        val n6 = picker.options.first { it.nodeId == "N6" }
        assertTrue(n6.label.contains("online status unknown"))
        assertEquals(null, n6.online)
        assertTrue(n6.enabled, "unknown/absent online stays selectable best-effort")

        assertTrue(picker.infoText.startsWith("Same-node takeover selected: node N3 forks the workspace via handoff (no bundle relay)."))
        assertTrue(picker.infoText.contains("3 other project node(s) available for cross-node takeover."))
        assertFalse(picker.loading)
        assertNull(picker.error)
        // The current node is never offered as a cross-node target.
        assertTrue(picker.options.none { it.nodeId == "N3" })
    }

    @Test
    fun sourceNodeFallbackLatestTakeoverAndQueued() {
        val queuedOutcome = TakeoverOutcome(
            taskId = "task-1",
            fromRunId = "run-1",
            targetNodeId = "N4",
            commandId = "cmd-export-1",
            phase = "QUEUED",
            taskRev = "6",
            goalVersion = "1",
            reason = "operator",
            tone = PresentationTone.PENDING,
            title = "Takeover queued",
            message = "queued",
            crossNode = true,
            takeoverId = "takeover-1",
            state = "EXPORT_PENDING",
            sourceNodeId = "N7",
            exportCommandId = "cmd-export-1",
        )
        // currentRunNodeId wins.
        val withCurrent = crossTask(nodeId = "N9", latestTakeover = expPendingRecord(sourceNodeId = "N3"))
        assertEquals("N9", TakeoverTargetPicker.sourceNodeId(withCurrent, queuedOutcome))

        // Run-less task falls back to latestTakeover.sourceNodeId, then queued source.
        val queuedTask = crossTask(phase = "QUEUED", runId = null, epoch = null, nodeId = null)
        assertEquals("N7", TakeoverTargetPicker.sourceNodeId(queuedTask, queuedOutcome))
        val withLatest = queuedTask.copy(latestTakeover = expPendingRecord(sourceNodeId = "N3"))
        assertEquals("N3", TakeoverTargetPicker.sourceNodeId(withLatest, queuedOutcome))
        assertEquals("", TakeoverTargetPicker.sourceNodeId(queuedTask, queued = null))

        val picker = TakeoverTargetPicker.build(
            task = withLatest,
            nodes = DEFAULT_NODES,
            loading = false,
            error = null,
            requestedTarget = "",
            queued = queuedOutcome,
            safePhase = false,
        )
        // N3 excluded via latestTakeover fallback on a run-less task.
        assertEquals(listOf("", "N4", "N5", "N6"), picker.options.map { it.nodeId })
        assertEquals("N3", picker.sourceNodeId)
        assertTrue(picker.infoText.contains("Source node: N3 · target node: N4."))
    }

    @Test
    fun selectionRulesForCrossOfflineUnknownNonSafeAndProgress() {
        val task = crossTask()
        val online = TakeoverTargetPicker.build(task, DEFAULT_NODES, false, null, "N4", safePhase = true)
        assertEquals("N4", online.selectedTargetNodeId)
        assertEquals("N4", online.selectedTargetNode?.nodeId)
        assertTrue(online.selectedIsCrossNode)
        assertTrue(
            online.infoText.startsWith(
                "Cross-node takeover selected: source node N3 exports the workspace as a bundle → coordinator relay → target node N4 imports it before starting the new run/thread.",
            ),
        )
        assertTrue(online.infoText.contains("Target status: online; last seen 2026-12-23T09:00:05Z."))

        val unknownOnline = TakeoverTargetPicker.build(task, DEFAULT_NODES, false, null, "N6", safePhase = true)
        assertEquals("N6", unknownOnline.selectedTargetNodeId)
        assertTrue(unknownOnline.infoText.contains("Target status: online status unknown"))

        // Offline, current-node and unknown selections fall back to same-node.
        for (bad in listOf("N5", "N3", "N-missing", " ")) {
            val state = TakeoverTargetPicker.build(task, DEFAULT_NODES, false, null, bad, safePhase = true)
            assertEquals("", state.selectedTargetNodeId, "selection $bad should resolve to same-node")
            assertFalse(state.selectedIsCrossNode)
        }

        // Non-safe phases show the progress target when it is in the node list.
        val progress = TakeoverTargetPicker.build(
            task = crossTask(phase = "QUEUED", runId = null, epoch = null, nodeId = null),
            nodes = DEFAULT_NODES,
            loading = false,
            error = null,
            requestedTarget = "",
            safePhase = false,
        )
        assertEquals("", progress.selectedTargetNodeId, "no progress target without latestTakeover")
        assertTrue(progress.infoText.contains("Source node: — · target node: —."))

        val nonSafeProgress = TakeoverTargetPicker.build(
            task = crossTask(phase = "QUEUED", runId = null, epoch = null, nodeId = null, latestTakeover = expPendingRecord()),
            nodes = DEFAULT_NODES,
            loading = false,
            error = null,
            requestedTarget = "N4",
            safePhase = false,
        )
        assertEquals("N4", nonSafeProgress.selectedTargetNodeId)
        assertTrue(nonSafeProgress.infoText.contains("Source node: N3 · target node: N4."))
        // Non-safe options are disabled.
        assertTrue(nonSafeProgress.options.all { !it.enabled })

        // Historical progress does not override the selectable safe-phase choice.
        val safeWithHistory = TakeoverTargetPicker.build(
            task = crossTask(phase = "HOLDING", nodeId = "N4", latestTakeover = expPendingRecord(state = "CLAIMED", toRunId = "run-2")),
            nodes = listOf(node("N4", true), node("N3", true)),
            loading = false,
            error = null,
            requestedTarget = "",
            safePhase = true,
        )
        assertEquals("", safeWithHistory.selectedTargetNodeId)
        assertEquals("N4", safeWithHistory.sourceNodeId)
        assertEquals(listOf("", "N3"), safeWithHistory.options.map { it.nodeId })
    }

    @Test
    fun loadingErrorNoNodesCurrentOnlyAndStatusLabels() {
        val task = crossTask()
        val loading = TakeoverTargetPicker.build(task, emptyList(), true, null, "", safePhase = true)
        assertTrue(loading.loading)
        assertTrue(loading.infoText.contains("Loading project nodes…"))
        assertEquals(listOf(""), loading.options.map { it.nodeId })

        val errored = TakeoverTargetPicker.build(task, emptyList(), false, "HTTP 503 UNAVAILABLE", "", safePhase = true)
        assertEquals("HTTP 503 UNAVAILABLE", errored.error)
        assertTrue(errored.infoText.contains("Same-node takeover selected: node N3 forks the workspace via handoff (no bundle relay)."))
        assertTrue(errored.infoText.contains("Project nodes unavailable; only same-node is offered until Refresh nodes succeeds."))
        assertEquals(listOf(""), errored.options.map { it.nodeId })

        val empty = TakeoverTargetPicker.build(task, emptyList(), false, null, "", safePhase = true)
        assertTrue(empty.infoText.contains("No other project nodes are available for cross-node takeover (current node: N3)."))
        val emptyNoSource = TakeoverTargetPicker.build(crossTask(nodeId = null), emptyList(), false, null, "", safePhase = true)
        assertTrue(emptyNoSource.infoText.contains("No project nodes are available for cross-node takeover."))

        val currentOnly = TakeoverTargetPicker.build(task, listOf(node("N3", true)), false, null, "", safePhase = true)
        assertTrue(currentOnly.infoText.contains("No other project nodes are available for cross-node takeover (current node: N3)."))
        assertEquals(listOf(""), currentOnly.options.map { it.nodeId })

        assertEquals("online", TakeoverTargetPicker.statusLabel(true))
        assertEquals("offline", TakeoverTargetPicker.statusLabel(false))
        assertEquals("online status unknown", TakeoverTargetPicker.statusLabel(null))
        assertEquals("—", TakeoverTargetPicker.bundleBytesLabel("—"))
        assertEquals("4096 bytes", TakeoverTargetPicker.bundleBytesLabel("4096"))

        val bounded = TakeoverTargetPicker.build(
            task = task,
            nodes = listOf(
                node(nodeId = "N4", online = true, lastSeen = "  " + "t".repeat(200)),
                node(nodeId = "N5", online = true, lastSeen = "2026-12-23T09:00:00Z", capabilityRef = "K".repeat(200)),
                node(nodeId = "N6", online = true, lastSeen = "ok"),
            ),
            loading = false,
            error = null,
            requestedTarget = "",
            safePhase = true,
        )
        assertTrue(bounded.options.first { it.nodeId == "N4" }.lastSeen.length <= 64)
        assertTrue(bounded.options.first { it.nodeId == "N4" }.lastSeen.endsWith("…"))
        assertTrue(bounded.otherNodes.first { it.nodeId == "N5" }.capabilityRef.length <= 128)
        assertEquals("N4", TakeoverTargetPicker.targetNodeFor(DEFAULT_NODES, " N4 ")?.nodeId)
        assertNull(TakeoverTargetPicker.targetNodeFor(DEFAULT_NODES, null))
        assertNull(TakeoverTargetPicker.targetNodeFor(DEFAULT_NODES, "missing"))
        // Missing/blank lastSeen displays a dash rather than an empty suffix.
        val blankSeen = TakeoverTargetPicker.build(task, listOf(node("N8", true, lastSeen = "")), false, null, "", safePhase = true)
        assertTrue(blankSeen.options.first { it.nodeId == "N8" }.label.endsWith("last seen —"))
        // Duplicate/blank ids are normalized away.
        val trimmed = TakeoverTargetPicker.otherNodes(
            task,
            listOf(node(" N4 "), node("N4"), node("  "), node("N3")),
        )
        assertEquals(listOf("N4"), trimmed.map { it.nodeId })
    }
}

// MARK: - Cross-node planner / progress

class CrossNodeTakeoverPlannerTests {
    @Test
    fun sameNodeRequestAndKeyRemainUnchanged() {
        val task = crossTask()
        val plain = TakeoverPlanner.prepare(task, "operator takeover")
        assertNull(plain.targetNodeId)
        assertFalse(plain.crossNode)
        assertEquals("N3", plain.sourceNodeId)
        assertNull(plain.request.targetNodeId)
        val encoded = JsonSupport.json.encodeToString(plain.request)
        assertEquals(setOf("expectedTaskRev", "runId", "epoch", "reason"), Json.parseToJsonElement(encoded).jsonObject.keys)
        val expectedKey = TakeoverPlanner.idempotencyKey(task, "operator takeover")
        assertEquals(expectedKey, plain.idempotencyKey)
        assertTrue(expectedKey.startsWith("androidclient-takeover:task-1:5:run-1:1:none:"))
        assertFalse(encoded.contains("targetNodeId"))

        // A target equal to the current run node is normalized to same-node (no targetNodeId).
        val sameTarget = TakeoverPlanner.prepare(task, "operator takeover", targetNodeId = "N3", targetNode = node("N3", true))
        assertNull(sameTarget.targetNodeId)
        assertFalse(sameTarget.crossNode)
        assertNull(sameTarget.request.targetNodeId)
        assertEquals(expectedKey, sameTarget.idempotencyKey)
        assertEquals(encoded, JsonSupport.json.encodeToString(sameTarget.request))
        val blankTarget = TakeoverPlanner.prepare(task, "operator takeover", targetNodeId = "   ")
        assertNull(blankTarget.targetNodeId)
        assertEquals(expectedKey, blankTarget.idempotencyKey)
    }

    @Test
    fun crossNodeBodyKeyAndTargetSensitivity() {
        val task = crossTask()
        val plan = TakeoverPlanner.prepare(
            task,
            "  operator takeover  ",
            targetNodeId = " N4 ",
            targetNode = node("N4", online = true),
        )
        assertEquals("N4", plan.targetNodeId)
        assertEquals("N3", plan.sourceNodeId)
        assertTrue(plan.crossNode)
        assertEquals("N4", plan.request.targetNodeId)
        val encoded = JsonSupport.json.encodeToString(plan.request)
        val body = Json.parseToJsonElement(encoded).jsonObject
        assertEquals(setOf("expectedTaskRev", "runId", "epoch", "reason", "targetNodeId"), body.keys)
        assertEquals("5", body["expectedTaskRev"]!!.jsonPrimitive.content)
        assertEquals("run-1", body["runId"]!!.jsonPrimitive.content)
        assertEquals("1", body["epoch"]!!.jsonPrimitive.content)
        assertEquals("operator takeover", body["reason"]!!.jsonPrimitive.content)
        assertEquals("N4", body["targetNodeId"]!!.jsonPrimitive.content)
        assertTrue(plan.idempotencyKey.startsWith("androidclient-takeover:task-1:5:run-1:1:N4:none:"))
        assertEquals(plan.idempotencyKey, TakeoverPlanner.idempotencyKey(task, "operator takeover", "N4"))

        val sameKey = TakeoverPlanner.idempotencyKey(task, "operator takeover")
        assertTrue(plan.idempotencyKey != sameKey, "cross key must differ from same-node key")
        val n5Plan = TakeoverPlanner.prepare(task, "operator takeover", targetNodeId = "N5", targetNode = node("N5", online = true))
        assertTrue(n5Plan.idempotencyKey != plan.idempotencyKey, "target node participates in the key")
        assertTrue(plan.idempotencyKey != TakeoverPlanner.idempotencyKey(task, "different reason", "N4"))
        assertTrue(plan.idempotencyKey != TakeoverPlanner.idempotencyKey(task.copy(rev = "6"), "operator takeover", "N4"))
        assertTrue(plan.idempotencyKey != TakeoverPlanner.idempotencyKey(task.copy(currentRunId = "run-2"), "operator takeover", "N4"))
        assertTrue(plan.idempotencyKey != TakeoverPlanner.idempotencyKey(task.copy(currentRunEpoch = "2"), "operator takeover", "N4"))

        // Unknown targets are sent (coordinator authoritative); only known offline targets are rejected locally.
        val unknown = TakeoverPlanner.prepare(task, "operator takeover", targetNodeId = "N99", targetNode = null)
        assertEquals("N99", unknown.targetNodeId)
        assertTrue(unknown.crossNode)
        val mismatchNode = TakeoverPlanner.prepare(task, "operator takeover", targetNodeId = "N4", targetNode = node("N5", online = false))
        assertTrue(mismatchNode.crossNode, "a node entry for another id is not treated as the target's offline proof")
    }

    @Test
    fun crossNodeLocalGatingOfflineAndPhaseGuards() {
        val task = crossTask()
        val offline = assertFailsWith<ClientError> {
            TakeoverPlanner.prepare(task, "operator takeover", targetNodeId = "N5", targetNode = node("N5", online = false))
        }
        assertEquals("TARGET_NODE_UNAVAILABLE", offline.code)
        assertEquals(ClientError.Kind.CONFLICT, offline.kind)
        assertTrue(offline.message.contains("offline"))
        assertTrue(offline.message.contains("online target node in the same project or same-node takeover"))
        val localFailure = TakeoverPlanner.localFailure(offline)
        assertFalse(localFailure.shouldRefresh)
        assertEquals("TARGET_NODE_UNAVAILABLE", localFailure.code)

        val nulTarget = assertFailsWith<ClientError> {
            TakeoverPlanner.prepare(task, "operator takeover", targetNodeId = "N4\u0000bad")
        }
        assertEquals(ClientError.Kind.INVALID_REQUEST, nulTarget.kind)
        assertTrue(nulTarget.message.contains("targetNodeId must not contain NUL"))

        val active = assertFailsWith<ClientError> {
            TakeoverPlanner.prepare(crossTask(phase = "RUNNING", rev = "3"), "operator takeover", targetNodeId = "N4")
        }
        assertEquals("INVALID_TASK_STATE", active.code)
        assertTrue(active.message.contains("cancel/stop before takeover"))
        val queued = assertFailsWith<ClientError> {
            TakeoverPlanner.prepare(crossTask(phase = "QUEUED", runId = null, epoch = null), "operator takeover", targetNodeId = "N4")
        }
        assertEquals("INVALID_TASK_STATE", queued.code)
        val noRun = assertFailsWith<ClientError> {
            TakeoverPlanner.prepare(crossTask(runId = null, epoch = null), "operator takeover", targetNodeId = "N4")
        }
        assertEquals("NO_ACTIVE_RUN", noRun.code)
        val acceptedPlan = TakeoverPlanner.prepare(
            crossTask(),
            "operator takeover",
            targetNodeId = "N4",
            targetNode = node("N4", true),
        )
        // Sanity: no in-flight command in this task, so the plan is accepted.
        assertEquals("N4", acceptedPlan.targetNodeId)
        val pendingSteer = crossTask().copy(
            latestControlCommand = controlCommand(
                commandId = "cmd-steer-1",
                kind = "STEER_RUN",
                status = "PENDING",
                expectedPhase = "RUNNING",
            ),
        )
        val busyCross = assertFailsWith<ClientError> {
            TakeoverPlanner.prepare(pendingSteer, "operator takeover", targetNodeId = "N4")
        }
        assertEquals("CONTROL_IN_PROGRESS", busyCross.code)
    }

    @Test
    fun crossNodeOutcomeWordingAndSameNodeUnchanged() {
        val task = crossTask()
        val sameAccepted = TakeoverAccepted(
            taskId = "task-1",
            fromRunId = "run-1",
            targetNodeId = "N3",
            commandId = "cmd-start-2",
            phase = "QUEUED",
            taskRev = "6",
            goalVersion = "1",
            reason = "operator",
        )
        val same = TakeoverPlanner.outcome(sameAccepted, task)
        assertFalse(same.crossNode)
        assertNull(same.takeoverId)
        assertNull(same.state)
        assertEquals("N3", same.sourceNodeId)
        assertTrue(same.message.contains("Awaiting new START_RUN on node N3"))
        assertTrue(same.message.contains("This is not complete"))
        assertFalse(same.message.contains("EXPORT_PENDING"))

        val crossAccepted = TakeoverAccepted(
            taskId = "task-1",
            fromRunId = "run-1",
            targetNodeId = "N4",
            commandId = "cmd-export-1",
            phase = "QUEUED",
            taskRev = "6",
            goalVersion = "1",
            reason = "operator",
            takeoverId = "takeover-1",
            state = "EXPORT_PENDING",
        )
        val cross = TakeoverPlanner.outcome(crossAccepted, task)
        assertTrue(cross.crossNode)
        assertEquals("takeover-1", cross.takeoverId)
        assertEquals("EXPORT_PENDING", cross.state)
        assertEquals("N3", cross.sourceNodeId)
        assertEquals("N4", cross.targetNodeId)
        assertEquals("cmd-export-1", cross.commandId)
        assertEquals("cmd-export-1", cross.exportCommandId)
        assertEquals("QUEUED", cross.phase)
        assertEquals("6", cross.taskRev)
        assertEquals("Takeover queued", cross.title)
        assertEquals(PresentationTone.PENDING, cross.tone)
        assertTrue(cross.message.contains("Cross-node takeover takeover-1 is EXPORT_PENDING"))
        assertTrue(cross.message.contains("source node N3"))
        assertTrue(cross.message.contains("target node N4"))
        assertTrue(cross.message.contains("export command cmd-export-1"))
        assertTrue(cross.message.contains("This is not complete yet"))
        assertTrue(cross.message.contains("awaiting workspace export/relay and the target node's new START_RUN"))
        assertTrue(cross.message.contains("run handoff card appears after the target node claims it"))
        assertFalse(cross.message.contains("cancelled"))
        assertFalse(cross.message.contains("approved"))
        assertFalse(cross.message.contains("Takeover complete"))

        // Cross detection via target != source and source hint when currentRunNodeId is absent.
        val noNodeTask = crossTask(nodeId = null)
        val inferred = TakeoverPlanner.outcome(
            crossAccepted.copy(takeoverId = null, state = null),
            noNodeTask,
            sourceNodeIdHint = "N3",
        )
        assertTrue(inferred.crossNode)
        assertEquals("N3", inferred.sourceNodeId)
        assertEquals("EXPORT_PENDING", inferred.state)
        assertTrue(inferred.message.contains("(pending id)"))
    }

    @Test
    fun progressGatingAndStateTextsForEveryLatestTakeoverState() {
        // EXPORT_PENDING while QUEUED: visible, not complete, unavailable, in progress.
        val expTask = crossTask(
            phase = "QUEUED",
            rev = "6",
            runId = null,
            epoch = null,
            nodeId = null,
            latestTakeover = expPendingRecord(state = "EXPORT_PENDING"),
        )
        val exp = TakeoverPlanner.evaluate(expTask)
        assertTrue(exp.visible)
        assertTrue(exp.hasLatestTakeover)
        assertTrue(exp.takeoverInProgress)
        assertFalse(exp.safePhase)
        assertFalse(exp.available)
        assertEquals("EXPORT_PENDING", exp.latestTakeoverState)
        assertEquals(PresentationTone.PENDING, exp.stateTone)
        assertTrue(exp.stateText!!.contains("Takeover in progress (EXPORT_PENDING) — exporting workspace from node N3 to node N4; task is QUEUED."))
        assertTrue(exp.stateText!!.contains("This is not complete yet; the run handoff card appears after the target node claims the new run."))

        // READY: bundle ready, awaiting target START_RUN, still not complete.
        val readyTask = expTask.copy(
            latestTakeover = expPendingRecord(
                state = "READY",
                startCommandId = "cmd-start-2",
                bundleDigest = "sha256:" + "d".repeat(64),
                bundleSize = 4096,
            ),
        )
        val ready = TakeoverPlanner.evaluate(readyTask)
        assertTrue(ready.visible)
        assertTrue(ready.takeoverInProgress)
        assertFalse(ready.available)
        assertEquals("READY", ready.latestTakeoverState)
        assertTrue(ready.stateText!!.contains("Takeover in progress (READY) — workspace bundle ready and awaiting target node N4 to claim the new START_RUN."))
        assertTrue(ready.stateText!!.contains("Task is QUEUED; this is not complete yet; the run handoff card appears after the new run starts."))
        assertFalse(ready.stateText!!.contains("Takeover complete"))

        // CLAIMED without a current run still counts as in progress.
        val claimedInFlight = expTask.copy(latestTakeover = expPendingRecord(state = "CLAIMED", toRunId = "run-2"))
        val claimedPending = TakeoverPlanner.evaluate(claimedInFlight)
        assertTrue(claimedPending.takeoverInProgress)
        assertFalse(claimedPending.available)
        assertTrue(claimedPending.stateText!!.contains("Latest takeover CLAIMED by target node N4 — new run run-2 is QUEUED."))
        assertTrue(claimedPending.stateText!!.contains("This is takeover progress, not task completion or approval; see the handoff card."))

        // CLAIMED with the new run: historical/visible, not blocking; no completion/approval claim.
        val runningTask = crossTask(
            phase = "RUNNING",
            rev = "8",
            runId = "run-2",
            epoch = "2",
            nodeId = "N4",
            latestTakeover = expPendingRecord(state = "CLAIMED", toRunId = "run-2", startCommandId = "cmd-start-2"),
        )
        val running = TakeoverPlanner.evaluate(runningTask)
        assertTrue(running.visible)
        assertFalse(running.takeoverInProgress)
        assertFalse(running.safePhase)
        assertFalse(running.available)
        assertEquals("CLAIMED", running.latestTakeoverState)
        assertTrue(running.stateText!!.contains("Latest takeover CLAIMED by target node N4 — new run run-2 is RUNNING."))
        assertTrue(running.stateText!!.contains("not task completion or approval"))

        // Historical CLAIMED does not block once the task is safe again with a current run.
        val safeAgain = runningTask.copy(phase = "HOLDING", rev = "9")
        val safeEval = TakeoverPlanner.evaluate(safeAgain)
        assertTrue(safeEval.visible)
        assertTrue(safeEval.available)
        assertFalse(safeEval.takeoverInProgress)
        assertEquals("CLAIMED", safeEval.latestTakeoverState)
        assertTrue(safeEval.stateText!!.contains("Active phase HOLDING — same-node takeover is available."))
        assertTrue(safeEval.stateText!!.contains("Choose an online target node for cross-node bundle relay, or keep the same-node fork."))

        // FAILED + BLOCKED: visible, unavailable, fail-closed wording, error tone.
        val blockedTask = crossTask(
            phase = "BLOCKED",
            rev = "7",
            runId = null,
            epoch = null,
            nodeId = null,
            latestTakeover = expPendingRecord(
                state = "FAILED",
                startCommandId = null,
                error = "EXPORT_WORKSPACE receipt REJECTED: export unsupported",
            ),
        )
        val failed = TakeoverPlanner.evaluate(blockedTask)
        assertTrue(failed.visible)
        assertFalse(failed.safePhase)
        assertFalse(failed.available)
        assertFalse(failed.takeoverInProgress)
        assertEquals("FAILED", failed.latestTakeoverState)
        assertEquals(PresentationTone.ERROR, failed.stateTone)
        assertTrue(failed.stateText!!.contains("Latest takeover FAILED — task is BLOCKED (BLOCKED, fail-closed); action is unavailable."))
        assertTrue(failed.stateText!!.contains("See failure details below."))

        // Historical FAILED on a recovered safe task no longer blocks a new takeover.
        val recovered = crossTask(
            phase = "HOLDING",
            rev = "9",
            runId = "run-3",
            epoch = "3",
            nodeId = "N4",
            latestTakeover = expPendingRecord(state = "FAILED", error = "earlier failure"),
        )
        val recoveredEval = TakeoverPlanner.evaluate(recovered)
        assertTrue(recoveredEval.visible)
        assertTrue(recoveredEval.available)
        assertFalse(recoveredEval.takeoverInProgress)
        assertTrue(recoveredEval.stateText!!.contains("Active phase HOLDING — same-node takeover is available."))
    }

    @Test
    fun malformedUnknownQueuedFallbackAndEffectiveQueued() {
        val holdingMalformed = crossTask(latestTakeover = jsonElement("\"not-an-object\""))
        val malformed = TakeoverPlanner.evaluate(holdingMalformed)
        assertTrue(malformed.visible)
        assertTrue(malformed.hasLatestTakeover)
        assertTrue(malformed.latestTakeoverMalformed)
        assertTrue(malformed.available, "malformed progress does not block a safe-phase takeover")
        assertEquals("MALFORMED", malformed.latestTakeoverState)
        assertEquals(PresentationTone.WARNING, malformed.stateTone)
        assertEquals(
            "Takeover progress unavailable (malformed latestTakeover data); task is HOLDING; no completion is assumed.",
            malformed.stateText,
        )
        assertEquals(TakeoverRecordState.Malformed("takeover progress is not an object"), TakeoverRecordParser.decode(holdingMalformed))

        val queuedMalformed = crossTask(phase = "QUEUED", runId = null, epoch = null, nodeId = null, latestTakeover = jsonElement("\"bad\""))
        val qm = TakeoverPlanner.evaluate(queuedMalformed)
        assertTrue(qm.visible)
        assertFalse(qm.available)
        assertTrue(qm.stateText!!.contains("malformed latestTakeover data"))

        val unknown = TakeoverPlanner.evaluate(
            crossTask(latestTakeover = expPendingRecord(state = "WEIRD_STATE")),
        )
        assertTrue(unknown.visible)
        assertTrue(unknown.available)
        assertFalse(unknown.takeoverInProgress)
        assertEquals("WEIRD_STATE", unknown.latestTakeoverState)
        assertTrue(unknown.stateText!!.contains("Active phase HOLDING — same-node takeover is available."))

        // Cross-node queued fallback (202 tracked before Q1 progress arrives).
        val original = crossTask()
        val queuedOutcome = TakeoverPlanner.outcome(
            TakeoverAccepted(
                taskId = "task-1",
                fromRunId = "run-1",
                targetNodeId = "N4",
                commandId = "cmd-export-1",
                phase = "QUEUED",
                taskRev = "6",
                goalVersion = "1",
                reason = "operator",
                takeoverId = "takeover-1",
                state = "EXPORT_PENDING",
            ),
            original,
        )
        val queuedTask = crossTask(phase = "QUEUED", rev = "6", runId = null, epoch = null, nodeId = null)
        val fallback = TakeoverPlanner.evaluate(queuedTask, queued = queuedOutcome)
        assertTrue(fallback.visible)
        assertTrue(fallback.queuedPending)
        assertFalse(fallback.available)
        assertTrue(fallback.stateText!!.contains("Takeover queued — cross-node EXPORT_PENDING from node N3 to target node N4;"))
        assertTrue(fallback.stateText!!.contains("awaiting workspace export/relay and the target node's new START_RUN (takeover takeover-1, export command cmd-export-1)."))
        assertTrue(fallback.stateText!!.contains("This is not complete yet"))

        // Q1 progress (matching takeover id) and new runs/FAILED supersede local queued tracking.
        assertNull(TakeoverPlanner.effectiveQueued(queuedTask.copy(latestTakeover = expPendingRecord()), queuedOutcome))
        assertNull(
            TakeoverPlanner.effectiveQueued(
                queuedTask.copy(latestTakeover = expPendingRecord(state = "FAILED", error = "failed")),
                queuedOutcome,
            ),
        )
        assertNotNull(TakeoverPlanner.effectiveQueued(queuedTask, queuedOutcome))
        assertNull(
            TakeoverPlanner.effectiveQueued(
                crossTask(phase = "RUNNING", rev = "8", runId = "run-2", epoch = "2", nodeId = "N4"),
                queuedOutcome,
            ),
        )
        val mismatchedProgress = queuedTask.copy(latestTakeover = expPendingRecord(takeoverId = "takeover-other"))
        assertNotNull(
            TakeoverPlanner.effectiveQueued(mismatchedProgress, queuedOutcome),
            "a different takeover id does not clear a fresh queued 202 before refresh",
        )

        // Queued + Q1 EXPORT_PENDING with the matching id uses progress text, not stale queued text.
        val withProgress = TakeoverPlanner.evaluate(queuedTask.copy(latestTakeover = expPendingRecord()), queued = queuedOutcome)
        assertFalse(withProgress.queuedPending)
        assertTrue(withProgress.takeoverInProgress)
        assertTrue(withProgress.stateText!!.contains("Takeover in progress (EXPORT_PENDING)"))
    }
}

// MARK: - Cross-node API / service

class CrossNodeTakeoverApiTests {
    private val crossRequest = TakeoverRequest(
        expectedTaskRev = "5",
        runId = "run-1",
        epoch = "1",
        reason = "operator takeover",
        targetNodeId = "N4",
    )
    private val sameRequest = TakeoverRequest(
        expectedTaskRev = "5",
        runId = "run-1",
        epoch = "1",
        reason = "operator takeover",
    )

    @Test
    fun crossRequestSendsTargetNodeIdAndSameRequestOmitsIt() = runBlocking {
        val crossTransport = MockTransport {
            jsonResponse(
                takeoverAcceptedJson(
                    taskId = "task-9",
                    fromRunId = "run-1",
                    targetNodeId = "N4",
                    commandId = "cmd-export-1",
                    taskRev = "6",
                    reason = "operator takeover",
                    takeoverId = "takeover-1",
                    state = "EXPORT_PENDING",
                ),
                status = 202,
            )
        }
        val accepted = devApi(crossTransport).requestTakeover("task-9", crossRequest, "androidclient-takeover:cross")
        assertEquals("task-9", accepted.taskId)
        assertEquals("run-1", accepted.fromRunId)
        assertEquals("N4", accepted.targetNodeId)
        assertEquals("cmd-export-1", accepted.commandId)
        assertEquals("QUEUED", accepted.phase)
        assertEquals("6", accepted.taskRev)
        assertEquals("takeover-1", accepted.takeoverId)
        assertEquals("EXPORT_PENDING", accepted.state)

        val recorded = crossTransport.last()
        assertEquals("POST", recorded.method)
        assertEquals("/api/v1/tasks/task-9/takeover", URI(recorded.url).path)
        assertEquals("actor:U7", recorded.headers["X-Actor"])
        assertEquals("android", recorded.headers["X-Client-Kind"])
        assertEquals("0.1.0", recorded.headers["X-Client-Version"])
        assertNull(recorded.headers["X-Node-Id"])
        assertNull(recorded.headers["X-Node-Token"])
        assertEquals("androidclient-takeover:cross", recorded.headers["Idempotency-Key"])
        val body = Json.parseToJsonElement(crossTransport.lastBody()).jsonObject
        assertEquals(setOf("expectedTaskRev", "runId", "epoch", "reason", "targetNodeId"), body.keys)
        assertEquals("N4", body["targetNodeId"]!!.jsonPrimitive.content)
        assertEquals("operator takeover", body["reason"]!!.jsonPrimitive.content)

        val sameTransport = MockTransport {
            jsonResponse(
                takeoverAcceptedJson(taskId = "task-9", fromRunId = "run-1", targetNodeId = "N3", commandId = "cmd-start-2", taskRev = "6"),
                status = 202,
            )
        }
        val sameAccepted = devApi(sameTransport).requestTakeover("task-9", sameRequest, "androidclient-takeover:same")
        assertEquals("N3", sameAccepted.targetNodeId)
        assertNull(sameAccepted.takeoverId)
        assertNull(sameAccepted.state)
        val sameBody = Json.parseToJsonElement(sameTransport.lastBody()).jsonObject
        assertEquals(setOf("expectedTaskRev", "runId", "epoch", "reason"), sameBody.keys)
        assertFalse(sameTransport.lastBody().contains("targetNodeId"))
    }

    @Test
    fun crossRequestTrustedModeUsesCookieOnly() = runBlocking {
        val transport = MockTransport {
            jsonResponse(takeoverAcceptedJson(taskId = "task-9", targetNodeId = "N4", takeoverId = "takeover-1", state = "EXPORT_PENDING"), status = 202)
        }
        trustedApi(transport, cookie = "__Host-sinan_sso=session-cookie-value")
            .requestTakeover("task-9", crossRequest, "k-cross")
        val recorded = transport.last()
        assertEquals("__Host-sinan_sso=session-cookie-value", recorded.headers["Cookie"])
        assertNull(recorded.headers["X-Actor"])
        assertEquals("android", recorded.headers["X-Client-Kind"])
        assertEquals("0.1.0", recorded.headers["X-Client-Version"])
        assertNull(recorded.headers["X-Node-Id"])
        assertNull(recorded.headers["X-Node-Token"])
        assertEquals("k-cross", recorded.headers["Idempotency-Key"])
        assertEquals("N4", Json.parseToJsonElement(transport.lastBody()).jsonObject["targetNodeId"]!!.jsonPrimitive.content)
    }

    @Test
    fun targetNodeIdValidationBeforeNetwork() = runBlocking {
        val transport = MockTransport()
        val api = devApi(transport)
        val blank = assertFailsWith<ClientError> { api.requestTakeover("task-9", crossRequest.copy(targetNodeId = "   "), "k") }
        assertTrue(blank.message.contains("targetNodeId must not be empty"))
        val nul = assertFailsWith<ClientError> { api.requestTakeover("task-9", crossRequest.copy(targetNodeId = "N4\u0000bad"), "k") }
        assertTrue(nul.message.contains("targetNodeId must not contain NUL"))
        assertTrue(transport.requests.isEmpty())
        // Direct API layer does not know the source node: target equal to a node is still sent.
        val equalTransport = MockTransport { jsonResponse(takeoverAcceptedJson(targetNodeId = "N3"), status = 202) }
        devApi(equalTransport).requestTakeover("task-9", sameRequest.copy(targetNodeId = "N3"), "k")
        assertEquals("N3", Json.parseToJsonElement(equalTransport.lastBody()).jsonObject["targetNodeId"]!!.jsonPrimitive.content)
    }

    @Test
    fun targetUnavailableErrorMapsToRefreshAndHint() = runBlocking {
        val transport = MockTransport { errorResponse(409, "TARGET_NODE_UNAVAILABLE", "target node is offline") }
        val error = assertFailsWith<ClientError> { devApi(transport).requestTakeover("task-9", crossRequest, "k") }
        assertEquals("TARGET_NODE_UNAVAILABLE", error.code)
        assertEquals(ClientError.Kind.CONFLICT, error.kind)
        val failure = TakeoverPlanner.failure(error)
        assertTrue(failure.shouldRefresh)
        assertTrue(failure.message.contains("target node is offline"))
        assertTrue(failure.message.contains("Choose an online target node in the same project or same-node takeover"))
        assertTrue(failure.message.contains("node list have been refreshed"))
        assertTrue(failure.hint!!.contains("online target node in the same project"))
    }

    @Test
    fun fetchNodesDecodesOnlineAndLastSeen() = runBlocking {
        val transport = MockTransport {
            jsonResponse(
                nodesJson(
                    listOf(
                        nodeJson(nodeId = "N3", online = true, lastSeen = "2026-12-23T09:00:00Z"),
                        nodeJson(nodeId = "N4", online = false, lastSeen = "2026-12-23T08:00:00Z"),
                        nodeJson(nodeId = "N5", online = null, lastSeen = "2026-12-23T07:00:00Z"),
                    ),
                ),
            )
        }
        val nodes = devApi(transport).fetchNodes()
        assertEquals(listOf("N3", "N4", "N5"), nodes.map { it.nodeId })
        assertEquals(true, nodes[0].online)
        assertEquals(false, nodes[1].online)
        assertNull(nodes[2].online)
        assertEquals("2026-12-23T08:00:00Z", nodes[1].lastSeen)
        assertEquals("/api/v1/projects/P9/nodes", URI(transport.last().url).path)
        assertEquals("actor:U7", transport.last().headers["X-Actor"])
        assertNull(transport.last().headers["X-Node-Id"])
        assertNull(transport.last().headers["X-Node-Token"])
    }
}

class CrossNodeTakeoverServiceTests {
    @Test
    fun crossRequestSendsTargetKeyAndReturnsProgressOutcome() = runBlocking {
        val transport = MockTransport {
            jsonResponse(
                takeoverAcceptedJson(
                    taskId = "task-9",
                    fromRunId = "run-1",
                    targetNodeId = "N4",
                    commandId = "cmd-export-1",
                    taskRev = "6",
                    goalVersion = "1",
                    reason = "operator takeover",
                    takeoverId = "takeover-1",
                    state = "EXPORT_PENDING",
                ),
                status = 202,
            )
        }
        val task = crossTask(taskId = "task-9")
        val service = TaskQueryService(devApi(transport))
        val outcome = service.requestTakeover(task, "  operator takeover  ", "N4", node("N4", true))
        assertTrue(outcome.crossNode)
        assertEquals("takeover-1", outcome.takeoverId)
        assertEquals("EXPORT_PENDING", outcome.state)
        assertEquals("N3", outcome.sourceNodeId)
        assertEquals("N4", outcome.targetNodeId)
        assertEquals("cmd-export-1", outcome.commandId)
        assertEquals("cmd-export-1", outcome.exportCommandId)
        assertTrue(outcome.message.contains("Cross-node takeover takeover-1 is EXPORT_PENDING"))
        assertTrue(outcome.message.contains("This is not complete yet"))

        val recorded = transport.last()
        assertEquals("/api/v1/tasks/task-9/takeover", URI(recorded.url).path)
        assertEquals(TakeoverPlanner.idempotencyKey(task, "operator takeover", "N4"), recorded.headers["Idempotency-Key"])
        assertEquals("actor:U7", recorded.headers["X-Actor"])
        assertNull(recorded.headers["X-Node-Id"])
        assertNull(recorded.headers["X-Node-Token"])
        val body = Json.parseToJsonElement(transport.lastBody()).jsonObject
        assertEquals(setOf("expectedTaskRev", "runId", "epoch", "reason", "targetNodeId"), body.keys)
        assertEquals("N4", body["targetNodeId"]!!.jsonPrimitive.content)
    }

    @Test
    fun offlineTargetRejectedLocallyWithoutNetwork() = runBlocking {
        val transport = MockTransport()
        val service = TaskQueryService(devApi(transport))
        val error = assertFailsWith<ClientError> {
            service.requestTakeover(crossTask(), "operator takeover", "N5", node("N5", online = false))
        }
        assertEquals("TARGET_NODE_UNAVAILABLE", error.code)
        assertTrue(error.message.contains("offline"))
        assertTrue(transport.requests.isEmpty())
    }

    @Test
    fun sameNodeRequestThroughServiceOmitsTarget() = runBlocking {
        val transport = MockTransport {
            jsonResponse(takeoverAcceptedJson(taskId = "task-9", targetNodeId = "N3", commandId = "cmd-start-2"), status = 202)
        }
        val task = crossTask(taskId = "task-9")
        val outcome = TaskQueryService(devApi(transport)).requestTakeover(task, "operator takeover")
        assertFalse(outcome.crossNode)
        assertNull(outcome.takeoverId)
        assertEquals(TakeoverPlanner.idempotencyKey(task, "operator takeover"), transport.last().headers["Idempotency-Key"])
        val body = Json.parseToJsonElement(transport.lastBody()).jsonObject
        assertEquals(setOf("expectedTaskRev", "runId", "epoch", "reason"), body.keys)
        assertFalse(transport.lastBody().contains("targetNodeId"))
        // A target equal to the source node is normalized to same-node by the planner.
        val transport2 = MockTransport {
            jsonResponse(takeoverAcceptedJson(taskId = "task-9", targetNodeId = "N3", commandId = "cmd-start-2"), status = 202)
        }
        val same = TaskQueryService(devApi(transport2)).requestTakeover(task, "operator takeover", "N3", node("N3", true))
        assertFalse(same.crossNode)
        assertFalse(transport2.lastBody().contains("targetNodeId"))
        assertEquals(TakeoverPlanner.idempotencyKey(task, "operator takeover"), transport2.last().headers["Idempotency-Key"])
    }

    @Test
    fun serverTargetUnavailablePropagates() = runBlocking {
        for (message in listOf("target node is offline", "target node is unavailable for this project", "target node not found")) {
            val transport = MockTransport { errorResponse(409, "TARGET_NODE_UNAVAILABLE", message) }
            val error = assertFailsWith<ClientError> {
                TaskQueryService(devApi(transport)).requestTakeover(crossTask(), "operator takeover", "N4", node("N4", true))
            }
            assertEquals("TARGET_NODE_UNAVAILABLE", error.code)
            val failure = TakeoverPlanner.failure(error)
            assertTrue(failure.shouldRefresh)
            assertTrue(failure.message.contains(message))
        }
    }

    @Test
    fun progressRecordDecodesFromTaskDetail() = runBlocking {
        val transport = MockTransport {
            jsonResponse(
                taskDetailJson(
                    taskId = "task-1",
                    phase = "RUNNING",
                    rev = "8",
                    currentRunId = "run-2",
                    currentRunEpoch = "2",
                    currentRunNodeId = "N4",
                    latestTakeover = takeoverRecordJson(
                        state = "CLAIMED",
                        fromGoalVersion = "1",
                        toRunId = "run-2",
                        startCommandId = "cmd-start-2",
                    ),
                ),
            )
        }
        val detail = TaskQueryService(devApi(transport)).loadTaskDetail("task-1")
        assertEquals("N4", detail.currentRunNodeId)
        val record = availableRecord(detail.latestTakeover!!)
        assertEquals("CLAIMED", record.state)
        assertEquals("run-2", record.toRunId)
        assertEquals("N4", record.targetNodeId)
        assertEquals("N3", record.sourceNodeId)
        assertEquals("4096 bytes", TakeoverRecordParser.bundleSizeText(record))
        assertTrue(TakeoverRecordParser.stateDetail(record, detail.phase).contains("claimed new run run-2"))
    }
}
