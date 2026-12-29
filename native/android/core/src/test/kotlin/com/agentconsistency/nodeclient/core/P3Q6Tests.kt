package com.agentconsistency.nodeclient.core

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.api.HttpRequest
import com.agentconsistency.nodeclient.core.api.JsonSupport
import com.agentconsistency.nodeclient.core.logic.ContextAudit
import com.agentconsistency.nodeclient.core.logic.GoalRevisionDraft
import com.agentconsistency.nodeclient.core.logic.GoalRevisionOutcome
import com.agentconsistency.nodeclient.core.logic.GoalRevisionPlanner
import com.agentconsistency.nodeclient.core.logic.MutationSupport
import com.agentconsistency.nodeclient.core.logic.TaskQueryService
import com.agentconsistency.nodeclient.core.models.Approval
import com.agentconsistency.nodeclient.core.models.ContextManifestPage
import com.agentconsistency.nodeclient.core.models.ContextManifestSummary
import com.agentconsistency.nodeclient.core.models.Goal
import com.agentconsistency.nodeclient.core.models.GoalRevisionAccepted
import com.agentconsistency.nodeclient.core.models.GoalRevisionRequest
import com.agentconsistency.nodeclient.core.models.GoalText
import com.agentconsistency.nodeclient.core.models.TaskDetail
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import java.net.URI
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

private fun queryOf(request: HttpRequest): Map<String, String> {
    val raw = URI(request.url).rawQuery ?: return emptyMap()
    return raw.split("&").filter { it.isNotEmpty() }.associate { part ->
        val index = part.indexOf('=')
        if (index < 0) part to "" else part.substring(0, index) to part.substring(index + 1)
    }
}

class MutationSupportTests {
    @Test
    fun fnv1a64MatchesKnownVectors() {
        assertEquals("cbf29ce484222325", MutationSupport.fnv1a64Hex(""))
        assertEquals("af63dc4c8601ec8c", MutationSupport.fnv1a64Hex("a"))
        assertEquals("85944171f73967e8", MutationSupport.fnv1a64Hex("foobar"))
    }

    @Test
    fun canonicalJsonSortsObjectKeysRecursivelyAndKeepsArrayOrder() {
        val first = Json.parseToJsonElement("""{"b":1,"a":{"z":[2,1],"y":"x"},"c":true}""")
        val second = Json.parseToJsonElement("""{"c":true,"a":{"y":"x","z":[2,1]},"b":1}""")
        assertEquals("""{"a":{"y":"x","z":[2,1]},"b":1,"c":true}""", MutationSupport.canonicalJson(first))
        assertEquals(MutationSupport.canonicalJson(first), MutationSupport.canonicalJson(second))
        assertTrue(MutationSupport.canonicalJson(first) != MutationSupport.canonicalJson(Json.parseToJsonElement("""{"b":1,"a":{"z":[1,2],"y":"x"},"c":true}""")))
    }

    @Test
    fun validationHelpersMatchPolicy() {
        assertEquals("x", MutationSupport.trimmed("  x  "))
        assertTrue(MutationSupport.isNonNegativeInteger("0"))
        assertTrue(MutationSupport.isNonNegativeInteger(" 12 "))
        assertFalse(MutationSupport.isNonNegativeInteger("-1"))
        assertFalse(MutationSupport.isNonNegativeInteger("1.5"))
        assertFalse(MutationSupport.isNonNegativeInteger(""))
        assertTrue(MutationSupport.containsControlCharacters("bad\u0007reason"))
        assertFalse(MutationSupport.containsControlCharacters("line1\nline2\tok", allowNewlines = true))
        assertTrue(MutationSupport.containsControlCharacters("line1\nline2", allowNewlines = false))
    }
}

class GoalRevisionPlannerTests {
    private fun holdingTask(
        rev: String = "5",
        goalVersion: String = "2",
        phase: String = "HOLDING",
        approvals: List<Approval> = emptyList(),
        goal: Goal? = null,
    ): TaskDetail = taskDetail(
        taskId = "task-9",
        phase = phase,
        rev = rev,
        runId = "run-1",
        epoch = "1",
        approvals = approvals,
        goalVersion = goalVersion,
        goal = goal,
    )

    private fun draft(
        task: TaskDetail,
        rev: String? = null,
        parent: String? = null,
        reason: String = "tighten scope for review",
        goalText: String? = null,
    ): GoalRevisionDraft = GoalRevisionDraft(
        taskId = task.taskId,
        expectedTaskRev = rev ?: task.rev,
        parentGoalVersion = parent ?: task.goalVersion,
        reason = reason,
        goalText = goalText ?: GoalText.prettyJson(task.goal ?: GoalText.sample()),
    )

    @Test
    fun draftPrefillsSnapshotGoalAndSuggestedReason() {
        val goal = GoalText.sample().copy(instructionRef = "Updated instruction", digest = "sha256:old-digest")
        val task = holdingTask(rev = "7", goalVersion = "3", goal = goal)
        val fromTask = GoalRevisionDraft.fromTask(task)
        assertEquals("task-9", fromTask.taskId)
        assertEquals("7", fromTask.expectedTaskRev)
        assertEquals("3", fromTask.parentGoalVersion)
        assertEquals("", fromTask.reason)
        assertTrue(GoalRevisionPlanner.canRevise(task))
        val parsed = GoalText.parse(fromTask.goalText)
        assertEquals("Updated instruction", parsed.instructionRef)
        assertNull(parsed.digest, "the old goal digest must be stripped from the prefilled replacement")
        assertFalse(fromTask.goalText.contains("old-digest"))

        // No goal in projection -> sample goal; reason suggestions from decisions.
        val noGoal = holdingTask(goal = null)
        assertEquals(GoalText.sample(), GoalText.parse(GoalRevisionDraft.fromTask(noGoal).goalText))

        val replanDecided = holdingTask(
            phase = "WAITING_DECISION",
            approvals = listOf(approval(state = "DECIDED").copy(choice = "REPLAN")),
        )
        assertEquals("Replan requested via correction approval", GoalRevisionDraft.fromTask(replanDecided).reason)
        val revisionDecided = holdingTask(
            phase = "WAITING_DECISION",
            approvals = listOf(approval(state = "DECIDED").copy(choice = "REQUEST_REVISION")),
        )
        assertEquals("Revision requested via correction approval", GoalRevisionDraft.fromTask(revisionDecided).reason)
        val pending = holdingTask(phase = "WAITING_DECISION", approvals = listOf(approval(state = "PENDING")))
        assertEquals("", GoalRevisionDraft.fromTask(pending).reason)
        val corrected = holdingTask(
            phase = "HOLDING",
            approvals = listOf(approval(state = "DECIDED").copy(choice = "CORRECT")),
        )
        assertEquals("", GoalRevisionDraft.fromTask(corrected).reason)
        assertTrue(GoalRevisionPlanner.unavailableReason(holdingTask(phase = "RUNNING"))!!.contains("HOLDING or WAITING_DECISION"))
    }

    @Test
    fun eligibilityMatchesOnlyHoldingAndWaitingDecision() {
        for (phase in listOf("HOLDING", "WAITING_DECISION")) {
            assertTrue(GoalRevisionPlanner.canRevise(holdingTask(phase = phase)), phase)
            assertNull(GoalRevisionPlanner.unavailableReason(holdingTask(phase = phase)), phase)
        }
        for (phase in listOf("QUEUED", "PREPARING", "RUNNING", "CORRECTING", "VERIFYING", "AWAITING_ACCEPTANCE", "DONE", "STOPPING", "CANCELLED", "BLOCKED", "FAILED")) {
            val task = holdingTask(phase = phase)
            assertFalse(GoalRevisionPlanner.canRevise(task), phase)
            assertTrue(GoalRevisionPlanner.unavailableReason(task)!!.contains("HOLDING or WAITING_DECISION"), phase)
        }
    }

    @Test
    fun validateAcceptsCompleteDraftInBothRevisionPhases() {
        for (phase in listOf("HOLDING", "WAITING_DECISION")) {
            val task = holdingTask(phase = phase)
            assertEquals(emptyList(), GoalRevisionPlanner.validate(task, draft(task)), phase)
        }
    }

    @Test
    fun validateReportsPhaseSnapshotReasonAndGoalIssues() {
        val running = holdingTask(phase = "RUNNING")
        assertTrue(GoalRevisionPlanner.validate(running, draft(running)).any { it.contains("HOLDING or WAITING_DECISION") })

        val task = holdingTask()
        assertTrue(GoalRevisionPlanner.validate(task, draft(task, rev = "-1")).any { it.contains("Expected task rev must be a non-negative integer") })
        assertTrue(GoalRevisionPlanner.validate(task, draft(task, rev = "  ")).any { it.contains("Expected task rev must be a non-negative integer") })
        assertTrue(GoalRevisionPlanner.validate(task, draft(task, parent = "  ")).any { it.contains("Parent goal version is required") })
        assertTrue(GoalRevisionPlanner.validate(task, draft(task, parent = "v\u0007x")).any { it.contains("Parent goal version must not contain control characters") })
        assertTrue(GoalRevisionPlanner.validate(task, draft(task, reason = "  ")).any { it.contains("A reason is required") })
        assertTrue(GoalRevisionPlanner.validate(task, draft(task, reason = "bad\u0007reason")).any { it.contains("Reason must not contain control characters") })
        assertTrue(GoalRevisionPlanner.validate(task, draft(task, goalText = "{bad")).any { it.contains("Goal JSON is invalid") })
        val invalidGoal = GoalRevisionPlanner.validate(
            task,
            draft(task, goalText = """{"instructionRef":"x","allow":[],"deny":[],"acceptanceRefs":[],"sourceRefs":[]}"""),
        )
        assertTrue(invalidGoal.isNotEmpty())
        var mismatched = draft(task)
        mismatched = mismatched.copy(taskId = "task-other")
        assertTrue(GoalRevisionPlanner.validate(task, mismatched).any { it.contains("does not match the loaded task") })

        val all = GoalRevisionPlanner.validate(running, mismatched.copy(expectedTaskRev = "", parentGoalVersion = " ", reason = "", goalText = " "))
        assertTrue(all.size >= 5, "validation should collect all issues at once: $all")
    }

    @Test
    fun validateAllowsStaleSnapshotForServerConflictNotices() {
        val task = holdingTask(rev = "5", goalVersion = "2")
        val stale = draft(task, rev = "4", parent = "1")
        assertEquals(emptyList(), GoalRevisionPlanner.validate(task, stale))
        val preparation = GoalRevisionPlanner.prepare(task, stale)
        assertEquals("4", preparation.request.expectedTaskRev)
        assertEquals("1", preparation.request.parentGoalVersion)
    }

    @Test
    fun prepareBuildsFullRequestAndDeterministicKey() {
        val task = holdingTask(rev = "5", goalVersion = "2")
        val revisedGoal = GoalText.sample().let { sample ->
            sample.copy(
                instructionRef = "A revised instruction with a narrowed allow list",
                allow = sample.allow.take(1),
            )
        }
        val revisionDraft = draft(task, reason = "  narrow the scope  ", goalText = GoalText.prettyJson(revisedGoal))
        val first = GoalRevisionPlanner.prepare(task, revisionDraft)
        val second = GoalRevisionPlanner.prepare(task, revisionDraft)
        assertEquals(first, second)
        assertEquals("task-9", first.taskId)
        assertEquals("5", first.request.expectedTaskRev)
        assertEquals("2", first.request.parentGoalVersion)
        assertEquals("narrow the scope", first.request.reason)
        assertEquals(revisedGoal, first.request.goal)
        assertTrue(first.idempotencyKey.startsWith("androidclient-goal:task-9:5:2:"), first.idempotencyKey)
        assertEquals(first.idempotencyKey, GoalRevisionPlanner.idempotencyKey("task-9", first.request))

        assertTrue(GoalRevisionPlanner.prepare(task, revisionDraft.copy(reason = "different reason")).idempotencyKey != first.idempotencyKey)
        assertTrue(GoalRevisionPlanner.prepare(task, revisionDraft.copy(expectedTaskRev = "6")).idempotencyKey != first.idempotencyKey)
        assertTrue(GoalRevisionPlanner.prepare(task, revisionDraft.copy(parentGoalVersion = "3")).idempotencyKey != first.idempotencyKey)
        val changedGoal = revisedGoal.copy(instructionRef = "another instruction")
        assertTrue(
            GoalRevisionPlanner.prepare(task, revisionDraft.copy(goalText = GoalText.prettyJson(changedGoal))).idempotencyKey !=
                first.idempotencyKey,
        )
        // Whitespace-only differences around trimmed fields do not change the payload/key.
        assertEquals(
            first.idempotencyKey,
            GoalRevisionPlanner.prepare(
                task,
                revisionDraft.copy(reason = "  narrow the scope  ", expectedTaskRev = " 5 ", parentGoalVersion = " 2 "),
            ).idempotencyKey,
        )
    }

    @Test
    fun prepareThrowsInvalidRequestForInvalidDraft() {
        val task = holdingTask()
        val error = assertFailsWith<ClientError> { GoalRevisionPlanner.prepare(task, draft(task, reason = "")) }
        assertEquals(ClientError.Kind.INVALID_REQUEST, error.kind)
        assertTrue(error.message.contains("A reason is required"))

        val running = holdingTask(phase = "RUNNING")
        val phaseError = assertFailsWith<ClientError> { GoalRevisionPlanner.prepare(running, draft(running)) }
        assertTrue(phaseError.message.contains("HOLDING or WAITING_DECISION"))
    }

    @Test
    fun outcomeReportsQueuedRevisionWithoutClaimingRunStarted() {
        val accepted = GoalRevisionAccepted(
            taskId = "task-9",
            goalVersion = "3",
            previousGoalVersion = "2",
            phase = "QUEUED",
            taskRev = "6",
            commandId = "cmd-start-2",
        )
        val outcome: GoalRevisionOutcome = GoalRevisionPlanner.outcome(accepted)
        assertEquals(com.agentconsistency.nodeclient.core.logic.PresentationTone.SUCCESS, outcome.tone)
        assertEquals("Goal revised to v3", outcome.title)
        assertEquals("2", outcome.previousGoalVersion)
        assertTrue(outcome.message.contains("phase QUEUED"))
        assertTrue(outcome.message.contains("START_RUN command cmd-start-2 queued"))
        assertTrue(outcome.message.contains("Previous goal v2"))
        assertTrue(outcome.message.contains("superseded"))
        assertTrue(outcome.message.contains("in-flight commands expired"))
        assertTrue(outcome.message.contains("only after the node claims START_RUN"))
        assertFalse(outcome.message.lowercase().contains("run started"))

        val otherPhase = GoalRevisionPlanner.outcome(accepted.copy(phase = "RUNNING"))
        assertTrue(otherPhase.message.contains("no run is marked started"))
        assertFalse(otherPhase.message.lowercase().contains("run started"))
    }

    @Test
    fun failureMappingCoversConflictsForbiddenAndRunErrors() {
        fun failure(code: String, status: Int = 409, message: String = "server message"): com.agentconsistency.nodeclient.core.logic.MutationFailure {
            val kind = when (status) {
                403 -> ClientError.Kind.FORBIDDEN
                in 500..599 -> ClientError.Kind.SERVER
                else -> ClientError.Kind.CONFLICT
            }
            return GoalRevisionPlanner.failure(ClientError(kind = kind, status = status, code = code, message = message))
        }

        val rev = failure("REV_CONFLICT")
        assertTrue(rev.message.contains("REV_CONFLICT") && rev.message.contains("refreshed"))
        assertTrue(rev.shouldRefresh)
        val goalVersion = failure("GOAL_VERSION_CONFLICT")
        assertTrue(goalVersion.message.contains("GOAL_VERSION_CONFLICT") && goalVersion.shouldRefresh)
        val invalid = failure("INVALID_TASK_STATE")
        assertTrue(invalid.message.contains("INVALID_TASK_STATE") && invalid.message.contains("HOLDING or WAITING_DECISION") && invalid.shouldRefresh)
        val reused = failure("KEY_REUSED")
        assertTrue(reused.message.contains("KEY_REUSED") && reused.shouldRefresh)
        val forbidden = failure("FORBIDDEN", status = 403)
        assertTrue(forbidden.message.contains("FORBIDDEN"))
        assertFalse(forbidden.shouldRefresh)
        val generic = failure("INTERNAL", status = 500)
        assertEquals("Goal not revised", generic.title)
        assertFalse(generic.shouldRefresh)
        val runMissing = failure("RUN_NOT_FOUND")
        assertTrue(runMissing.shouldRefresh)
        assertEquals("Goal not revised", runMissing.title)
    }

    @Test
    fun conflictRefreshSyncsGuardsWithoutOverwritingDraft() {
        val task = holdingTask(rev = "5", goalVersion = "2")
        val current = draft(task, reason = "my careful reason", goalText = GoalText.prettyJson(GoalText.sample().copy(instructionRef = "my edited goal")))
        val refreshed = holdingTask(rev = "8", goalVersion = "4", goal = GoalText.sample().copy(instructionRef = "server goal"))

        val synced = GoalRevisionPlanner.syncSnapshotAfterConflict(current, refreshed)
        assertEquals("8", synced.expectedTaskRev)
        assertEquals("4", synced.parentGoalVersion)
        assertEquals("my careful reason", synced.reason, "draft reason must not be overwritten")
        assertEquals("my edited goal", GoalText.parse(synced.goalText).instructionRef, "draft goal must not be overwritten")

        val resetGoal = GoalRevisionPlanner.resetGoalFromTask(synced, refreshed)
        assertEquals("8", resetGoal.expectedTaskRev)
        assertEquals("4", resetGoal.parentGoalVersion)
        assertEquals("server goal", GoalText.parse(resetGoal.goalText).instructionRef)
        assertEquals("my careful reason", resetGoal.reason, "reason is kept on reset unless explicitly requested")

        val resetAll = GoalRevisionPlanner.resetGoalFromTask(synced, refreshed, resetReason = true)
        assertEquals("", resetAll.reason)

        // A refresh for another task is ignored.
        val otherTask = refreshed.copy(taskId = "task-other")
        assertEquals(current, GoalRevisionPlanner.syncSnapshotAfterConflict(current, otherTask))
    }
}

class ContextAuditTests {
    @Test
    fun decodesSummaryOnlyMetadataNewestFirst() {
        val oldest = manifestRecordJson(
            manifestId = "m-1",
            taskId = "task-1",
            runId = "run-1",
            commandId = "cmd-1",
            goalVersion = "1",
            p0Digest = "sha256:p0-one",
            manifestDigest = "sha256:manifest-one",
            createdAt = "2026-12-23T04:00:00Z",
            planRef = "S1",
            tokenValue = 128,
            included = 2,
            omitted = 1,
            summaries = 1,
        )
        val newest = manifestRecordJson(
            manifestId = "m-2",
            taskId = "task-1",
            runId = "run-2",
            commandId = null,
            goalVersion = "2",
            p0Digest = "sha256:p0-two",
            manifestDigest = "sha256:manifest-two",
            createdAt = "2026-12-23T04:05:00Z",
            planRef = "S2",
            tokenValue = 256,
            included = 3,
            omitted = 0,
            summaries = 2,
        )
        val page = JsonSupport.json.decodeFromString(
            ContextManifestPage.serializer(),
            manifestPageJson(listOf(oldest, newest), nextCursor = "2", hasMore = false),
        )
        assertEquals(listOf("m-1", "m-2"), page.items.map { it.manifestId }, "wire order is oldest first")
        assertEquals("2", page.nextCursor)
        assertFalse(page.hasMore)

        val display = ContextAudit.newestFirst(page.items)
        assertEquals(listOf("m-2", "m-1"), display.map { it.manifestId }, "display order is newest first")
        assertEquals(listOf("run-2", "run-1"), display.map { it.runId })
        assertEquals(listOf("2", "1"), display.map { it.goalVersion })

        val first = display[0]
        assertEquals("task-1", first.taskId)
        assertNull(first.commandId)
        assertEquals("sha256:p0-two", first.p0Digest)
        assertEquals("sha256:manifest-two", first.manifestDigest)
        assertEquals("2026-12-23T04:05:00Z", first.createdAt)
        assertEquals("S2", first.planRef)
        assertEquals("android-live-renderer 1.0.0", first.renderer)
        assertEquals("256 tokens (heuristic)", first.tokenEstimate)
        assertEquals(256, first.tokenEstimateValue)
        assertEquals(3, first.includedEvidenceCount)
        assertEquals(0, first.omittedEntriesCount)
        assertEquals(2, first.summarySourcesCount)
        assertEquals("included 3 · omitted 0 · summary sources 2", first.countsText)
        assertEquals("goal v2", first.goalLabel)

        val second = display[1]
        assertEquals("cmd-1", second.commandId)
        assertEquals(128, second.tokenEstimateValue)
        assertEquals("included 2 · omitted 1 · summary sources 1", second.countsText)

        // Raw evidence refs / fake secrets from the manifest must never be retained or rendered.
        val rendered = display.joinToString("\n") { it.toString() }
        for (forbidden in listOf("raw-evidence-ref", "raw-omitted-ref", "raw-summary-ref", "session-cookie", "Bearer", "goal:web/index.html")) {
            assertFalse(rendered.contains(forbidden), "summary leaked '$forbidden': $rendered")
        }
    }

    @Test
    fun summaryHandlesMissingTokenRendererAndManifest() {
        val minimal = manifestRecordJson(
            manifestId = "m-min",
            rendererName = null,
            rendererVersion = null,
            tokenValue = null,
            included = 1,
            omitted = 0,
            summaries = 0,
        )
        val page = JsonSupport.json.decodeFromString(
            ContextManifestPage.serializer(),
            manifestPageJson(listOf(minimal)),
        )
        val summary = page.items.single()
        assertNull(summary.tokenEstimate)
        assertNull(summary.tokenEstimateValue)
        assertNull(summary.renderer)
        assertEquals("not reported", summary.tokenEstimateText)
        assertEquals("—", summary.rendererText)
        assertEquals(1, summary.includedEvidenceCount)
        assertEquals(0, summary.omittedEntriesCount)
        assertEquals("m-min", summary.manifestId)

        // Record with no manifest object still decodes with record-level fallbacks and zero counts.
        val noManifest = """{"manifestId":"m-bare","taskId":"task-1","runId":"run-1","goalVersion":3,"p0Digest":"sha256:p0","manifestDigest":"sha256:m","createdAt":"2026-12-23T04:00:00Z"}"""
        val barePage = JsonSupport.json.decodeFromString(
            ContextManifestPage.serializer(),
            manifestPageJson(listOf(noManifest), hasMore = true),
        )
        val bare = barePage.items.single()
        assertEquals("3", bare.goalVersion)
        assertEquals("sha256:p0", bare.p0Digest)
        assertEquals(0, bare.includedEvidenceCount)
        assertEquals("", bare.planRef)
        assertTrue(barePage.hasMore)

        // Empty page and tolerant missing fields.
        val empty = JsonSupport.json.decodeFromString(ContextManifestPage.serializer(), """{"items":[]}""")
        assertEquals(emptyList(), empty.items)
        assertEquals("", empty.nextCursor)
        assertFalse(empty.hasMore)
    }

    @Test
    fun summarySerializationRoundTripsWithoutRawEvidence() {
        val page = JsonSupport.json.decodeFromString(
            ContextManifestPage.serializer(),
            manifestPageJson(listOf(manifestRecordJson(manifestId = "m-rt"))),
        )
        val original = page.items.single()
        val encoded = JsonSupport.json.encodeToString(ContextManifestSummary.serializer(), original)
        for (forbidden in listOf("raw-evidence-ref", "raw-omitted-ref", "raw-summary-ref", "session-cookie")) {
            assertFalse(encoded.contains(forbidden), "serialized summary leaked '$forbidden': $encoded")
        }
        val keys = Json.parseToJsonElement(encoded).jsonObject.keys
        assertFalse(keys.contains("includedEvidence"))
        assertFalse(keys.contains("omittedEntries"))
        assertFalse(keys.contains("summarySources"))
        assertFalse(keys.contains("manifest"))
        assertTrue(keys.contains("includedEvidenceCount"))
        val decoded = JsonSupport.json.decodeFromString(ContextManifestSummary.serializer(), encoded)
        assertEquals(original, decoded)
    }

    @Test
    fun newestFirstMergeAndBoundedNotice() {
        val page1 = JsonSupport.json.decodeFromString(
            ContextManifestPage.serializer(),
            manifestPageJson(listOf(manifestRecordJson(manifestId = "m-1"), manifestRecordJson(manifestId = "m-2"))),
        ).items
        val page2 = JsonSupport.json.decodeFromString(
            ContextManifestPage.serializer(),
            manifestPageJson(listOf(manifestRecordJson(manifestId = "m-3"), manifestRecordJson(manifestId = "m-4"))),
        ).items
        val initial = ContextAudit.newestFirst(page1)
        assertEquals(listOf("m-2", "m-1"), initial.map { it.manifestId })
        val merged = ContextAudit.mergeNewestFirst(initial, page2)
        assertEquals(listOf("m-4", "m-3", "m-2", "m-1"), merged.map { it.manifestId })

        assertEquals(ContextAudit.DEFAULT_LIMIT, 100)
        assertEquals(ContextAudit.MAX_PAGES_PER_BATCH, 5)
        assertNull(ContextAudit.boundedNotice(loadedCount = 2, pagesLoaded = 1, hasMore = false, canLoadMore = false))
        assertNull(ContextAudit.boundedNotice(loadedCount = 0, pagesLoaded = 0, hasMore = true, canLoadMore = true))
        val more = assertNotNull(ContextAudit.boundedNotice(loadedCount = 500, pagesLoaded = 5, hasMore = true, canLoadMore = true))
        assertTrue(more.contains("loaded 500 record(s)"))
        assertTrue(more.contains("oldest-first page(s) × 100"))
        assertTrue(more.contains("Load more"))
        val stuck = assertNotNull(ContextAudit.boundedNotice(loadedCount = 20, pagesLoaded = 1, hasMore = true, canLoadMore = false))
        assertTrue(stuck.contains("did not return an advancing cursor"))
        assertTrue(stuck.contains("Load more is unavailable"))
    }

    @Test
    fun failureMappingHighlightsAllowlistAndAuthorization() {
        val forbidden = ContextAudit.failure(
            ClientError(ClientError.Kind.FORBIDDEN, status = 403, code = "FORBIDDEN", message = "task read requires project access"),
        )
        assertEquals("Context audit unavailable", forbidden.title)
        assertTrue(forbidden.message.contains("FORBIDDEN"))
        assertTrue(forbidden.hint!!.contains("context-manifests"))
        assertTrue(forbidden.hint!!.contains("allowlist"))
        assertFalse(forbidden.shouldRefresh)

        val notFound = ContextAudit.failure(
            ClientError(ClientError.Kind.NOT_FOUND, status = 404, code = "NOT_FOUND", message = "task not found"),
        )
        assertTrue(notFound.hint!!.contains("context-manifests"))
        assertFalse(notFound.shouldRefresh)

        val generic = ContextAudit.failure(
            ClientError(ClientError.Kind.SERVER, status = 500, code = "INTERNAL", message = "boom"),
        )
        assertTrue(generic.message.contains("HTTP 500 INTERNAL"))
        assertTrue(generic.shouldRefresh)

        val conflict = ContextAudit.failure(
            ClientError(ClientError.Kind.CONFLICT, status = 409, code = "REV_CONFLICT", message = "changed"),
        )
        assertTrue(conflict.shouldRefresh)

        val timeout = ContextAudit.failure(
            ClientError(ClientError.Kind.TIMEOUT, message = "timed out"),
        )
        assertTrue(timeout.shouldRefresh)
    }
}

class P3Q6ApiTests {
    private val goal = GoalText.sample()
    private val revisionRequest = GoalRevisionRequest(
        expectedTaskRev = "5",
        parentGoalVersion = "1",
        goal = goal,
        reason = "narrow scope",
    )

    @Test
    fun reviseGoalPostsFullBodyWithIdempotencyAndDevActor() = runBlocking {
        val transport = MockTransport {
            jsonResponse(goalRevisionAcceptedJson(), status = 202)
        }
        val accepted = devApi(transport).reviseGoal(
            taskID = "task-9",
            request = revisionRequest,
            idempotencyKey = "androidclient-goal:task-9:5:1:abc",
        )
        assertEquals("2", accepted.goalVersion)
        assertEquals("1", accepted.previousGoalVersion)
        assertEquals("QUEUED", accepted.phase)
        assertEquals("cmd-start-2", accepted.commandId)

        val recorded = transport.last()
        assertEquals("POST", recorded.method)
        assertEquals("/api/v1/tasks/task-9/goals", URI(recorded.url).path)
        assertEquals("actor:U7", recorded.headers["X-Actor"])
        assertNull(recorded.headers["Cookie"])
        assertNull(recorded.headers["X-Node-Id"], "P3 is a user endpoint")
        assertNull(recorded.headers["X-Node-Token"], "P3 is a user endpoint")
        assertEquals("androidclient-goal:task-9:5:1:abc", recorded.headers["Idempotency-Key"])
        assertEquals("application/json", recorded.headers["Content-Type"])
        val body = JsonSupport.json.decodeFromString(GoalRevisionRequest.serializer(), transport.lastBody())
        assertEquals(revisionRequest, body)
        val raw = transport.lastBody()
        assertTrue(raw.contains("instructionRef"))
        assertTrue(raw.contains("acceptanceRefs"))
        assertTrue(raw.contains("sourceRefs"))
    }

    @Test
    fun reviseGoalTrustedModeSendsCookieNeverActorOrNodeHeaders() = runBlocking {
        val transport = MockTransport { jsonResponse(goalRevisionAcceptedJson(), status = 202) }
        trustedApi(transport, cookie = "__Host-sinan_sso=session-cookie-value").reviseGoal(
            taskID = "task-9",
            request = revisionRequest,
            idempotencyKey = "k1",
        )
        val recorded = transport.last()
        assertEquals("__Host-sinan_sso=session-cookie-value", recorded.headers["Cookie"])
        assertNull(recorded.headers["X-Actor"], "trusted mode never sends X-Actor")
        assertNull(recorded.headers["X-Node-Id"])
        assertNull(recorded.headers["X-Node-Token"])
        assertEquals("k1", recorded.headers["Idempotency-Key"])
    }

    @Test
    fun reviseGoalValidatesBeforeNetwork() = runBlocking {
        val transport = MockTransport()
        val api = devApi(transport)
        val bad = GoalRevisionRequest(
            expectedTaskRev = "x",
            parentGoalVersion = " ",
            goal = goal.copy(acceptanceRefs = emptyList()),
            reason = " ",
        )
        val error = assertFailsWith<ClientError> { api.reviseGoal("task-9", bad, "k") }
        assertEquals(ClientError.Kind.INVALID_REQUEST, error.kind)
        assertTrue(error.message.contains("expectedTaskRev"))
        assertTrue(error.message.contains("parentGoalVersion"))
        assertTrue(error.message.contains("reason"))
        assertTrue(error.message.contains("acceptanceRefs"))

        val controlChars = assertFailsWith<ClientError> {
            api.reviseGoal("task-9", revisionRequest.copy(reason = "bad\u0007reason", parentGoalVersion = "v\u0007"), "k")
        }
        assertTrue(controlChars.message.contains("parentGoalVersion must not contain control characters"))
        assertTrue(controlChars.message.contains("reason must not contain control characters"))

        val blankKey = assertFailsWith<ClientError> {
            api.reviseGoal("task-9", revisionRequest, "   ")
        }
        assertTrue(blankKey.message.contains("Idempotency-Key"))
        assertTrue(transport.requests.isEmpty())
    }

    @Test
    fun reviseGoalConflictResponsesMapToExplicitCodes() = runBlocking {
        val cases = listOf(
            Triple(409, "REV_CONFLICT", ClientError.Kind.CONFLICT),
            Triple(409, "GOAL_VERSION_CONFLICT", ClientError.Kind.CONFLICT),
            Triple(409, "INVALID_TASK_STATE", ClientError.Kind.CONFLICT),
            Triple(409, "KEY_REUSED", ClientError.Kind.CONFLICT),
            Triple(403, "FORBIDDEN", ClientError.Kind.FORBIDDEN),
        )
        for ((status, code, kind) in cases) {
            val transport = MockTransport { errorResponse(status, code, "conflict detail") }
            val error = assertFailsWith<ClientError> {
                devApi(transport).reviseGoal("task-9", revisionRequest, "k")
            }
            assertEquals(code, error.code, code)
            assertEquals(status, error.status, code)
            assertEquals(kind, error.kind, code)
            assertTrue(error.isStaleConflict || error.kind == ClientError.Kind.CONFLICT || error.kind == ClientError.Kind.FORBIDDEN, code)
            val mapped = GoalRevisionPlanner.failure(error)
            assertTrue(mapped.code == code)
            if (code == "FORBIDDEN") assertFalse(mapped.shouldRefresh) else assertTrue(mapped.shouldRefresh)
        }
    }

    @Test
    fun fetchContextManifestsUsesQueryAndSummaryOnlyDecode() = runBlocking {
        val record = manifestRecordJson(
            manifestId = "m-1",
            taskId = "task-9",
            runId = "run-2",
            commandId = "cmd-2",
            goalVersion = "2",
            p0Digest = "sha256:p0",
            manifestDigest = "sha256:m",
            tokenValue = 10,
            included = 2,
            omitted = 1,
            summaries = 1,
        )
        val transport = MockTransport {
            jsonResponse(manifestPageJson(listOf(record), nextCursor = "1", hasMore = true))
        }
        val page = trustedApi(transport).fetchContextManifests(
            taskID = "task-9",
            runID = "run-2",
            limit = 25,
            afterCursor = "3",
        )
        assertEquals(listOf("m-1"), page.items.map { it.manifestId })
        assertTrue(page.hasMore)
        assertEquals("1", page.nextCursor)
        val summary = page.items.single()
        assertEquals(2, summary.includedEvidenceCount)
        assertEquals(1, summary.omittedEntriesCount)
        assertFalse(summary.toString().contains("raw-evidence-ref"))

        val recorded = transport.last()
        assertEquals("GET", recorded.method)
        assertEquals("/api/v1/tasks/task-9/context-manifests", URI(recorded.url).path)
        assertEquals(mapOf("limit" to "25", "runId" to "run-2", "afterCursor" to "3"), queryOf(recorded))
        assertEquals("oauth2_proxy=session-cookie-value", recorded.headers["Cookie"])
        assertNull(recorded.headers["X-Actor"], "trusted mode never sends X-Actor")
        assertNull(recorded.headers["Idempotency-Key"], "Q6 is a read")
        assertNull(recorded.headers["X-Node-Id"])
        assertNull(recorded.headers["X-Node-Token"])
        assertEquals("no-store", recorded.headers["Cache-Control"])
    }

    @Test
    fun fetchContextManifestsDevModeAndValidation() = runBlocking {
        val transport = MockTransport { jsonResponse("""{"items":[],"nextCursor":"0","hasMore":false}""") }
        val api = devApi(transport)
        val page = api.fetchContextManifests("task-9")
        assertEquals(emptyList(), page.items)
        val recorded = transport.last()
        assertEquals(mapOf("limit" to "100"), queryOf(recorded))
        assertEquals("actor:U7", recorded.headers["X-Actor"])
        assertNull(recorded.headers["Cookie"])
        assertNull(recorded.headers["Idempotency-Key"])

        val before = transport.requests.size
        assertEquals(ClientError.Kind.INVALID_REQUEST, assertFailsWith<ClientError> { api.fetchContextManifests("task-9", limit = 0) }.kind)
        assertEquals(ClientError.Kind.INVALID_REQUEST, assertFailsWith<ClientError> { api.fetchContextManifests("task-9", limit = 101) }.kind)
        assertTrue(assertFailsWith<ClientError> { api.fetchContextManifests("task-9", runID = "   ") }.message.contains("runId"))
        assertTrue(assertFailsWith<ClientError> { api.fetchContextManifests("task-9", runID = "r\u0007") }.message.contains("runId"))
        assertTrue(assertFailsWith<ClientError> { api.fetchContextManifests("task-9", afterCursor = "c\u0007") }.message.contains("afterCursor"))
        assertTrue(assertFailsWith<ClientError> { api.fetchContextManifests("  ") }.message.contains("Task id"))
        assertEquals(before, transport.requests.size)
    }

    @Test
    fun fetchContextManifestsMapsForbiddenAndNotFound() = runBlocking {
        var response = errorResponse(403, "FORBIDDEN", "task read requires project access")
        val transport = MockTransport { response }
        val api = devApi(transport)
        val forbidden = assertFailsWith<ClientError> { api.fetchContextManifests("task-9") }
        assertEquals(ClientError.Kind.FORBIDDEN, forbidden.kind)
        assertEquals("FORBIDDEN", forbidden.code)
        assertEquals(403, forbidden.status)
        val mapped = ContextAudit.failure(forbidden)
        assertTrue(mapped.hint!!.contains("allowlist"))

        response = errorResponse(404, "NOT_FOUND", "task not found")
        val notFound = assertFailsWith<ClientError> { api.fetchContextManifests("task-missing") }
        assertEquals(ClientError.Kind.NOT_FOUND, notFound.kind)
        assertTrue(ContextAudit.failure(notFound).hint!!.contains("context-manifests"))
    }

    @Test
    fun p3AndP4UserEndpointsNeverSendNodeHeaders() = runBlocking {
        val transport = MockTransport { request ->
            if (request.url.endsWith("/goals")) {
                jsonResponse(goalRevisionAcceptedJson(), status = 202)
            } else {
                jsonResponse("""{"taskId":"task-9","commandId":"c1","kind":"CANCEL_RUN","status":"PENDING","phase":"STOPPING","taskRev":"7"}""")
            }
        }
        val api = trustedApi(transport)
        api.reviseGoal("task-9", revisionRequest, "k1")
        api.requestCommand(
            "task-9",
            com.agentconsistency.nodeclient.core.models.TaskCommandRequest("6", "run-2", "2", "CANCEL_RUN", "r"),
            "k2",
        )
        assertEquals(2, transport.requests.size)
        for (request in transport.requests) {
            assertEquals("oauth2_proxy=session-cookie-value", request.headers["Cookie"])
            assertNull(request.headers["X-Actor"])
            assertNull(request.headers["X-Node-Id"])
            assertNull(request.headers["X-Node-Token"])
        }
    }
}

class P3Q6TaskQueryServiceTests {
    private val goal = GoalText.sample()

    @Test
    fun reviseGoalPreparesSendsAndMapsOutcome() = runBlocking {
        val task = taskDetail(taskId = "task-9", phase = "HOLDING", rev = "5", goalVersion = "1", goal = goal)
        val draft = GoalRevisionDraft(
            taskId = "task-9",
            expectedTaskRev = "5",
            parentGoalVersion = "1",
            reason = "narrow scope",
            goalText = GoalText.prettyJson(goal),
        )
        val transport = MockTransport { jsonResponse(goalRevisionAcceptedJson(), status = 202) }
        val outcome = TaskQueryService(devApi(transport)).reviseGoal(task, draft)
        assertEquals("Goal revised to v2", outcome.title)
        assertTrue(outcome.message.contains("START_RUN command cmd-start-2 queued"))
        val request = transport.last()
        assertEquals("/api/v1/tasks/task-9/goals", URI(request.url).path)
        val expectedKey = GoalRevisionPlanner.prepare(task, draft).idempotencyKey
        assertEquals(expectedKey, request.headers["Idempotency-Key"])
        val body = JsonSupport.json.decodeFromString(GoalRevisionRequest.serializer(), transport.lastBody())
        assertEquals("5", body.expectedTaskRev)
        assertEquals("1", body.parentGoalVersion)
        assertEquals("narrow scope", body.reason)
        assertEquals(goal, body.goal)
    }

    @Test
    fun reviseGoalPropagatesServerConflictAndInvalidDraftStopsBeforeNetwork() = runBlocking {
        val task = taskDetail(taskId = "task-9", phase = "HOLDING", rev = "5", goalVersion = "1", goal = goal)
        val draft = GoalRevisionDraft("task-9", "5", "1", "r", GoalText.prettyJson(goal))

        val conflictTransport = MockTransport { errorResponse(409, "GOAL_VERSION_CONFLICT", "parent goal version is not the current version") }
        val error = assertFailsWith<ClientError> { TaskQueryService(devApi(conflictTransport)).reviseGoal(task, draft) }
        assertEquals("GOAL_VERSION_CONFLICT", error.code)
        assertTrue(GoalRevisionPlanner.failure(error).shouldRefresh)

        val silentTransport = MockTransport()
        val invalid = assertFailsWith<ClientError> {
            TaskQueryService(devApi(silentTransport)).reviseGoal(task, draft.copy(reason = " "))
        }
        assertEquals(ClientError.Kind.INVALID_REQUEST, invalid.kind)
        assertTrue(silentTransport.requests.isEmpty())
    }

    @Test
    fun loadContextManifestsPaginatesNewestFirstAndRespectsPageCap() = runBlocking {
        val page1 = manifestPageJson(listOf(manifestRecordJson(manifestId = "m-1"), manifestRecordJson(manifestId = "m-2")), nextCursor = "2", hasMore = true)
        val page2 = manifestPageJson(listOf(manifestRecordJson(manifestId = "m-3")), nextCursor = "3", hasMore = false)
        val transport = MockTransport { request ->
            val cursor = queryOf(request)["afterCursor"]
            if (cursor == null) jsonResponse(page1) else jsonResponse(page2)
        }
        val service = TaskQueryService(devApi(transport))
        val batch = service.loadContextManifests("task-9", limit = 2, maxPages = 5)
        assertEquals(listOf("m-1", "m-2", "m-3"), batch.items.map { it.manifestId }, "batch items stay in server (oldest-first) order")
        assertEquals(2, batch.pages)
        assertEquals("3", batch.nextCursor)
        assertFalse(batch.hasMore)
        assertFalse(batch.cursorStuck)
        assertFalse(batch.canLoadMore)
        assertEquals(2, transport.requests.size)
        assertEquals(mapOf("limit" to "2"), queryOf(transport.requests[0]))
        assertEquals(mapOf("limit" to "2", "afterCursor" to "2"), queryOf(transport.requests[1]))
        assertEquals(listOf("m-3", "m-2", "m-1"), ContextAudit.newestFirst(batch.items).map { it.manifestId })

        // Page cap: 1 page fetched, cursor advances, Load more remains possible.
        val capTransport = MockTransport { jsonResponse(page1) }
        val capped = TaskQueryService(devApi(capTransport)).loadContextManifests("task-9", limit = 2, maxPages = 1)
        assertEquals(1, capped.pages)
        assertEquals(listOf("m-1", "m-2"), capped.items.map { it.manifestId })
        assertTrue(capped.hasMore)
        assertEquals("2", capped.nextCursor)
        assertFalse(capped.cursorStuck)
        assertTrue(capped.canLoadMore)

        // Load more from a cursor continues forward and can be merged newest-first.
        val more = TaskQueryService(devApi(MockTransport { jsonResponse(page2) })).loadContextManifests(
            "task-9",
            limit = 2,
            maxPages = 1,
            afterCursor = "2",
        )
        assertEquals(listOf("m-3"), more.items.map { it.manifestId })
        assertFalse(more.hasMore)
        assertEquals(listOf("m-3", "m-2", "m-1"), ContextAudit.mergeNewestFirst(ContextAudit.newestFirst(capped.items), more.items).map { it.manifestId })
    }

    @Test
    fun loadContextManifestsDetectsStuckCursorsWithoutDuplicating() = runBlocking {
        val page = manifestPageJson(listOf(manifestRecordJson(manifestId = "m-1")), nextCursor = "1", hasMore = true)
        val repeated = MockTransport { jsonResponse(page) }
        val stuck = TaskQueryService(devApi(repeated)).loadContextManifests("task-9", limit = 1, maxPages = 5)
        assertEquals(listOf("m-1"), stuck.items.map { it.manifestId })
        assertEquals(2, repeated.requests.size, "first page + one advancing-cursor probe")
        assertEquals(1, stuck.pages, "a repeated-cursor page is not counted or appended twice")
        assertTrue(stuck.hasMore)
        assertTrue(stuck.cursorStuck)
        assertEquals("1", stuck.nextCursor)
        assertFalse(stuck.canLoadMore)

        val emptyCursorPage = manifestPageJson(listOf(manifestRecordJson(manifestId = "m-1")), nextCursor = "", hasMore = true)
        val emptyCursor = MockTransport { jsonResponse(emptyCursorPage) }
        val stuckEmpty = TaskQueryService(devApi(emptyCursor)).loadContextManifests("task-9", limit = 1)
        assertEquals(listOf("m-1"), stuckEmpty.items.map { it.manifestId })
        assertEquals(1, stuckEmpty.pages)
        assertTrue(stuckEmpty.cursorStuck)
        assertFalse(stuckEmpty.canLoadMore)
        assertEquals(1, emptyCursor.requests.size)
    }

    @Test
    fun loadContextManifestsForwardsRunFilterAndValidatesLocally() = runBlocking {
        val transport = MockTransport { jsonResponse(manifestPageJson(emptyList(), nextCursor = "0", hasMore = false)) }
        val service = TaskQueryService(devApi(transport))
        val batch = service.loadContextManifests("task-9", runID = "run-1", limit = 50, maxPages = 1)
        assertEquals(emptyList(), batch.items)
        assertEquals(mapOf("limit" to "50", "runId" to "run-1"), queryOf(transport.last()))

        val before = transport.requests.size
        assertEquals(ClientError.Kind.INVALID_REQUEST, assertFailsWith<ClientError> { service.loadContextManifests("task-9", maxPages = 0) }.kind)
        assertEquals(ClientError.Kind.INVALID_REQUEST, assertFailsWith<ClientError> { service.loadContextManifests("task-9", limit = 0) }.kind)
        assertEquals(before, transport.requests.size)
    }

    @Test
    fun loadContextManifestsPropagatesForbiddenAndNotFound() = runBlocking {
        val forbiddenTransport = MockTransport { errorResponse(403, "FORBIDDEN", "task read requires project access") }
        val forbidden = assertFailsWith<ClientError> {
            TaskQueryService(devApi(forbiddenTransport)).loadContextManifests("task-9")
        }
        assertEquals("FORBIDDEN", forbidden.code)
        assertTrue(ContextAudit.failure(forbidden).hint!!.contains("allowlist"))

        val notFoundTransport = MockTransport { errorResponse(404, "NOT_FOUND", "task not found") }
        val missing = assertFailsWith<ClientError> {
            TaskQueryService(devApi(notFoundTransport)).loadContextManifests("task-missing")
        }
        assertEquals("NOT_FOUND", missing.code)
    }

    @Test
    fun q6DecodedPageNeverRetainsRawEvidenceFromServicePaths() = runBlocking {
        val transport = MockTransport {
            jsonResponse(
                manifestPageJson(
                    listOf(
                        manifestRecordJson(
                            manifestId = "m-secret",
                            included = 2,
                            omitted = 1,
                            summaries = 1,
                        ),
                    ),
                ),
            )
        }
        val batch = TaskQueryService(devApi(transport)).loadContextManifests("task-9")
        val rendered = batch.items.joinToString("\n") { it.toString() }
        assertFalse(rendered.contains("raw-evidence-ref"))
        assertFalse(rendered.contains("raw-omitted-ref"))
        assertFalse(rendered.contains("raw-summary-ref"))
        assertFalse(rendered.contains("session-cookie"))
        val summary = batch.items.single()
        assertEquals(2, summary.includedEvidenceCount)
        assertEquals(1, summary.omittedEntriesCount)
        assertEquals(1, summary.summarySourcesCount)
    }
}
