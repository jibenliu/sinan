package com.agentconsistency.nodeclient.core

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.api.HttpRequest
import com.agentconsistency.nodeclient.core.api.JsonSupport
import com.agentconsistency.nodeclient.core.logic.ApprovalPlanner
import com.agentconsistency.nodeclient.core.logic.ControlKind
import com.agentconsistency.nodeclient.core.logic.ControlPlanner
import com.agentconsistency.nodeclient.core.logic.GoalRevisionPlanner
import com.agentconsistency.nodeclient.core.logic.HandoffLimits
import com.agentconsistency.nodeclient.core.logic.HandoffParser
import com.agentconsistency.nodeclient.core.logic.PresentationTone
import com.agentconsistency.nodeclient.core.logic.SteerPlanner
import com.agentconsistency.nodeclient.core.logic.TakeoverPlanner
import com.agentconsistency.nodeclient.core.logic.TakeoverRecordParser
import com.agentconsistency.nodeclient.core.logic.TaskQueryService
import com.agentconsistency.nodeclient.core.models.ControlCommand
import com.agentconsistency.nodeclient.core.models.HandoffState
import com.agentconsistency.nodeclient.core.models.RunHandoffView
import com.agentconsistency.nodeclient.core.models.TakeoverAccepted
import com.agentconsistency.nodeclient.core.models.TakeoverRecordState
import com.agentconsistency.nodeclient.core.models.TakeoverRequest
import com.agentconsistency.nodeclient.core.models.TakeoverResult
import com.agentconsistency.nodeclient.core.models.TaskDetail
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonPrimitive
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

// MARK: - Shared fixtures

private fun handoffElement(json: String): JsonElement = Json.parseToJsonElement(json)

private fun availableHandoff(raw: String, currentRunId: String? = "run-2"): RunHandoffView {
    val state = HandoffParser.parse(handoffElement(raw), currentRunId)
    assertTrue(state is HandoffState.Available, "expected Available handoff, got $state")
    return (state as HandoffState.Available).handoff
}

private fun takeoverTask(
    taskId: String = "task-1",
    phase: String = "HOLDING",
    rev: String = "5",
    runId: String? = "run-1",
    epoch: String? = "1",
    latest: ControlCommand? = null,
    approvals: List<com.agentconsistency.nodeclient.core.models.Approval> = emptyList(),
    goalVersion: String = "1",
    latestHandoff: JsonElement? = null,
): TaskDetail = taskDetail(
    taskId = taskId,
    phase = phase,
    rev = rev,
    runId = runId,
    epoch = epoch,
    latest = latest,
    approvals = approvals,
    goalVersion = goalVersion,
    latestHandoff = latestHandoff,
)

private fun takeoverSteer(status: String = "PENDING", kind: String = "STEER_RUN"): ControlCommand =
    controlCommand(
        commandId = "cmd-steer-1",
        kind = kind,
        status = status,
        expectedPhase = "RUNNING",
        instruction = if (kind == "STEER_RUN") "focus on the failing test" else null,
    )

private fun takeoverControl(kind: String = "REQUEST_STOP", status: String = "PENDING"): ControlCommand =
    controlCommand(
        commandId = "cmd-ctrl-1",
        kind = kind,
        status = status,
        expectedPhase = if (kind == "REQUEST_REPLAN") "WAITING_DECISION" else "STOPPING",
    )

private fun rejectionFor(status: String, code: String, activate: () -> TakeoverResult): TakeoverResult.Failure {
    val result = activate()
    assertTrue(result is TakeoverResult.Failure, "$status/$code should fail: $result")
    return result as TakeoverResult.Failure
}

// MARK: - Handoff parser

class HandoffParserTests {
    @Test
    fun validHandoffDecodesSummarySectionsAndRenderHelpers() {
        val handoff = availableHandoff(handoffJson())
        assertEquals("handoff-1", handoff.handoffId)
        assertEquals("task-1", handoff.taskId)
        assertEquals("run-1", handoff.fromRunId)
        assertEquals("1", handoff.fromEpoch)
        assertEquals("1", handoff.fromGoalVersion)
        assertEquals("run-2", handoff.toRunId)
        assertEquals("2", handoff.toEpoch)
        assertEquals("2", handoff.toGoalVersion)
        assertEquals("W0", handoff.priorWorkspaceRev)
        assertEquals("bundle-1", handoff.priorBundleId)
        assertEquals("bundle:1", handoff.priorBundleRef)
        assertEquals("artifact:W1", handoff.priorArtifactRef)
        assertEquals("true", handoff.priorBundleEligible)
        assertEquals("sha256:" + "b".repeat(64), handoff.priorBundleDigest)
        assertFalse(handoff.truncated)
        assertTrue(handoff.warnings.isEmpty(), "unexpected warnings: ${handoff.warnings}")

        assertEquals(4, handoff.assertions.total)
        assertEquals(3, handoff.assertions.pass)
        assertEquals(1, handoff.assertions.fail)
        assertEquals(0, handoff.assertions.unknown)
        assertEquals(1, handoff.assertions.missing)
        assertEquals(listOf("AC02"), handoff.assertions.missingAssertionIds)

        assertEquals(1, handoff.priorApprovals.size)
        val approval = handoff.priorApprovals.single()
        assertEquals("approval-1", approval.approvalId)
        assertEquals("CORRECTION", approval.kind)
        assertEquals("SUPERSEDED", approval.state)
        assertEquals("—", approval.choice)
        assertEquals("D1", approval.decisionRef)
        assertEquals("2", approval.approvalRev)
        assertEquals(1, handoff.priorApprovalCount)

        assertEquals(2, handoff.manifestCount)
        assertEquals(listOf("sha256:" + "m".repeat(64), "sha256:" + "n".repeat(64)), handoff.manifestDigests)
        assertFalse(handoff.manifests.truncated)
        assertEquals("user-message:demo:instruction", handoff.instructionRefs.prior)
        assertEquals("user-message:demo:instruction-v2", handoff.instructionRefs.new)
        assertEquals(listOf("call:X1"), handoff.unresolvedEffects)
        assertEquals("sha256:" + "c".repeat(64), handoff.handoffDigest)
        assertEquals("2026-12-23T10:00:00Z", handoff.createdAt)

        val rows = HandoffParser.summaryRows(handoff)
        assertEquals(
            listOf(
                "handoffId", "fromRunId", "fromEpoch", "fromGoalVersion", "toRunId", "toEpoch", "toGoalVersion",
                "priorWorkspaceRev", "priorBundleEligible", "priorApprovalCount", "priorManifestCount",
                "unresolvedEffects", "handoffDigest", "createdAt", "truncated",
            ),
            rows.map { it.label },
        )
        assertEquals("handoff-1", rows.first { it.label == "handoffId" }.value)
        assertEquals("run-1", rows.first { it.label == "fromRunId" }.value)
        assertEquals("run-2", rows.first { it.label == "toRunId" }.value)
        assertEquals("W0", rows.first { it.label == "priorWorkspaceRev" }.value)
        assertEquals("1", rows.first { it.label == "priorApprovalCount" }.value)
        assertEquals("2", rows.first { it.label == "priorManifestCount" }.value)
        assertEquals("1", rows.first { it.label == "unresolvedEffects" }.value)
        assertEquals("false", rows.first { it.label == "truncated" }.value)

        val badges = HandoffParser.badges(handoff)
        assertEquals(listOf("run-1 → run-2", "approvals: 1", "manifests: 2", "unresolved: 1"), badges.map { it.text })
        assertEquals(PresentationTone.INFO, badges.first().tone)

        assertEquals("total 4 · PASS 3 · FAIL 1 · UNKNOWN 0 · missing 1", HandoffParser.assertionsText(handoff.assertions))
        assertEquals("CORRECTION · SUPERSEDED · choice — · approval-1", HandoffParser.approvalMainText(approval))
        assertEquals(
            "decisionRef D1 · approvalRev 2 · created 2026-12-23T09:00:00Z · updated 2026-12-23T09:05:00Z",
            HandoffParser.approvalDetailText(approval),
        )
        assertFalse(HandoffParser.bundleEmpty(handoff))
        assertEquals(
            listOf("priorBundleId", "priorBundleRef", "priorArtifactRef", "priorBundleDigest", "priorWorkspaceRev"),
            HandoffParser.bundleRows(handoff).map { it.label },
        )
        assertEquals("Prior approvals (1)", HandoffParser.approvalsHeading(handoff))
        assertEquals("Prior context manifests (2)", HandoffParser.manifestsHeading(handoff))
        assertEquals("Showing 2 of 2 prior manifest digests.", HandoffParser.manifestTruncatedText(handoff))
        assertEquals(listOf("prior", "new"), HandoffParser.instructionRows(handoff).map { it.label })
        assertEquals("Unresolved effects (1)", HandoffParser.unresolvedHeading(handoff))
    }

    @Test
    fun absentNullAndMalformedHandoffsAreHandledGracefully() {
        assertEquals(HandoffState.Absent, HandoffParser.parse(null))
        assertEquals(HandoffState.Absent, HandoffParser.parse(JsonNull))
        val taskWithout = taskDetail()
        assertEquals(HandoffState.Absent, HandoffParser.decode(taskWithout))

        val malformed = HandoffParser.parse(JsonPrimitive("not-an-object"))
        assertTrue(malformed is HandoffState.Malformed)
        assertEquals("handoff summary is not an object", (malformed as HandoffState.Malformed).reason)
        val message = HandoffParser.malformedMessage(malformed.reason)
        assertTrue(message.contains("Run handoff unavailable: malformed handoff data"))
        assertTrue(message.contains("No handoff fields are shown; task controls are unaffected."))

        val arrayMalformed = HandoffParser.parse(Json.parseToJsonElement("[1,2]"))
        assertTrue(arrayMalformed is HandoffState.Malformed)

        val taskMalformed = taskDetail(latestHandoff = JsonPrimitive("bad"))
        assertTrue(HandoffParser.decode(taskMalformed) is HandoffState.Malformed)
    }

    @Test
    fun taskDetailWireDecodesLatestHandoffAndNullAsAbsent() {
        val withHandoff = JsonSupport.json.decodeFromString<TaskDetail>(
            taskDetailJson(
                taskId = "task-1",
                phase = "RUNNING",
                rev = "7",
                currentRunId = "run-2",
                currentRunEpoch = "2",
                latestHandoff = handoffJson(toGoalVersion = "1", fromGoalVersion = "1", priorApprovals = emptyList()),
            ),
        )
        assertNotNull(withHandoff.latestHandoff)
        val decoded = HandoffParser.decode(withHandoff)
        assertTrue(decoded is HandoffState.Available)
        val view = (decoded as HandoffState.Available).handoff
        assertEquals("run-1", view.fromRunId)
        assertEquals("run-2", view.toRunId)
        assertEquals("1", view.toGoalVersion)

        val without = JsonSupport.json.decodeFromString<TaskDetail>(
            taskDetailJson(taskId = "task-1", phase = "RUNNING", rev = "3", currentRunId = "run-1", currentRunEpoch = "1"),
        )
        assertNull(without.latestHandoff)
        assertEquals(HandoffState.Absent, HandoffParser.decode(without))
    }

    @Test
    fun unknownAndRawFieldsSecretsAreDroppedAndNeverRendered() {
        val extra = """{"boundFacts":{"cookie":"boundfacts-cookie-secret","token":"boundfacts-token-secret"},"manifest":{"raw":"raw-manifest-secret"},"token":"top-token-secret","cookie":"top-cookie-secret","prompt":"raw-prompt-secret","rawEvidence":["raw-evidence-secret"]}"""
        val approvalWithExtra = """{"approvalId":"approval-1","kind":"CORRECTION","state":"SUPERSEDED","choice":null,"decisionRef":"D1","approvalRev":"2","createdAt":"2026-12-23T09:00:00Z","updatedAt":"2026-12-23T09:05:00Z","boundFacts":{"cookie":"approval-boundfacts-secret"},"preview":{"raw":"approval-preview-secret"},"cookie":"approval-cookie-secret"}"""
        val raw = handoffJson(
            extra = extra,
            priorApprovals = listOf(approvalWithExtra),
            handoffDigest = "sha256:secret-in-digest",
        )
        for (secret in listOf("boundfacts-cookie-secret", "raw-manifest-secret", "top-token-secret")) {
            assertTrue(raw.contains(secret), "fixture sanity: raw JSON should contain $secret")
        }
        val handoff = availableHandoff(raw)
        val rendered = listOf(
            handoff.toString(),
            handoff.warnings.joinToString("\n"),
            HandoffParser.summaryRows(handoff).joinToString("\n"),
            HandoffParser.badges(handoff).joinToString("\n"),
            HandoffParser.bundleRows(handoff).joinToString("\n"),
            HandoffParser.approvalMainText(handoff.priorApprovals.single()),
            HandoffParser.approvalDetailText(handoff.priorApprovals.single()),
            HandoffParser.instructionRows(handoff).joinToString("\n"),
        ).joinToString("\n")
        for (leaked in listOf(
            "boundfacts-cookie-secret",
            "boundfacts-token-secret",
            "raw-manifest-secret",
            "top-token-secret",
            "top-cookie-secret",
            "raw-prompt-secret",
            "raw-evidence-secret",
            "approval-boundfacts-secret",
            "approval-preview-secret",
            "approval-cookie-secret",
            "boundFacts",
            "rawEvidence",
        )) {
            assertFalse(rendered.contains(leaked), "handoff render/model leaked '$leaked': $rendered")
        }
        assertEquals("approval-1", handoff.priorApprovals.single().approvalId)
        assertEquals("SUPERSEDED", handoff.priorApprovals.single().state)
    }

    @Test
    fun malformedSubFieldsRenderBestEffortWithWarnings() {
        val raw = handoffJson(
            extra = """{"priorApprovals":"nope","priorManifests":"nope","instructionRefs":"nope","unresolvedEffects":"nope"}""",
        )
        val handoff = availableHandoff(raw)
        assertEquals(0, handoff.priorApprovals.size)
        assertEquals(1, handoff.priorApprovalCount)
        assertEquals(0, handoff.manifestDigests.size)
        assertEquals(0, handoff.unresolvedEffects.size)
        assertEquals("—", handoff.instructionRefs.prior)
        assertEquals("—", handoff.instructionRefs.new)
        assertTrue(handoff.warnings.any { it.contains("priorApprovals was not an array") })
        assertTrue(handoff.warnings.any { it.contains("priorManifests was not an object") })
        assertTrue(handoff.warnings.any { it.contains("instructionRefs was not an object") })
        assertTrue(handoff.warnings.any { it.contains("unresolvedEffects was not an array") })
        assertTrue(handoff.warnings.any { it.contains("Showing 0 of 1 prior approvals") })
        assertTrue(handoff.truncated, "bounded approvals should mark display truncated")

        val missing = availableHandoff("{}")
        assertEquals("—", missing.handoffId)
        assertEquals("—", missing.fromRunId)
        assertEquals("—", missing.toRunId)
        assertTrue(missing.warnings.any { it.contains("handoff field(s) were missing or malformed and displayed as —") })
        assertFalse(missing.truncated, "missing fields warn but are not a truncation")

        val malformedApprovals = arrayOf("42", """{"kind":"CORRECTION"}""", """{"approvalId":"approval-2","kind":"FINAL","state":"DECIDED","choice":"RETURN","decisionRef":"D2","approvalRev":"3","createdAt":"t","updatedAt":"t"}""")
        val partial = availableHandoff(handoffJson(priorApprovals = malformedApprovals.toList()))
        assertEquals(2, partial.priorApprovals.size)
        assertEquals("approval-2", partial.priorApprovals[1].approvalId)
        assertEquals("RETURN", partial.priorApprovals[1].choice)
        assertEquals("—", partial.priorApprovals[0].approvalId)
        assertTrue(partial.warnings.any { it.contains("1 malformed prior approval entry was omitted") })

        val assertionAlias = availableHandoff(
            handoffJson(
                assertions = null,
                extra = """{"assertionSummary":{"total":5,"PASS":2,"FAIL":1,"UNKNOWN":2,"pass":2,"fail":1,"unknown":2,"missing":0,"missingAssertionIds":[]}}""",
            ),
        )
        assertEquals(5, assertionAlias.assertions.total)
        assertEquals(2, assertionAlias.assertions.pass)
        assertEquals(1, assertionAlias.assertions.fail)
        assertEquals(2, assertionAlias.assertions.unknown)
        assertEquals(0, assertionAlias.assertions.missing)
        assertTrue(assertionAlias.warnings.none { it.contains("assertions") })
    }

    @Test
    fun listsAndTextAreBoundedWithExplicitNotices() {
        val approvals = (0 until 20).map { index ->
            """{"approvalId":"approval-$index","kind":"CORRECTION","state":"SUPERSEDED","choice":null,"decisionRef":"D$index","approvalRev":"2","createdAt":"t","updatedAt":"t"}"""
        }
        val approvalView = availableHandoff(handoffJson(priorApprovals = approvals))
        assertEquals(HandoffLimits.MAX_APPROVALS, approvalView.priorApprovals.size)
        assertEquals(20, approvalView.priorApprovalCount)
        assertTrue(approvalView.warnings.any { it.contains("Approval list bounded to 16 entries for display") })
        assertTrue(approvalView.warnings.any { it.contains("Showing 16 of 20 prior approvals") })
        assertTrue(approvalView.truncated)

        val digests = (0 until 40).map { "sha256:" + it.toString().padStart(64, '0') }
        val manifestJson = buildString {
            append("""{"count":40,"truncated":true,"digests":[""")
            append(digests.joinToString(",") { "\"$it\"" })
            append("]}")
        }
        val manifestView = availableHandoff(handoffJson(priorManifests = manifestJson, priorManifestDigests = digests))
        assertEquals(HandoffLimits.MAX_MANIFEST_DIGESTS, manifestView.manifestDigests.size)
        assertEquals(40, manifestView.manifestCount)
        assertTrue(manifestView.manifests.truncated)
        assertTrue(manifestView.warnings.any { it.contains("Manifest digest list bounded to 32 entries for display") })
        assertTrue(manifestView.warnings.any { it.contains("Showing 32 of 40 prior manifest digests") })
        assertTrue(manifestView.warnings.any { it.contains("prior manifest list was marked truncated by the coordinator") })

        val assertionsJson = buildString {
            append("""{"total":20,"PASS":0,"FAIL":0,"UNKNOWN":0,"pass":0,"fail":0,"unknown":0,"missing":20,"missingAssertionIds":[""")
            append((0 until 20).joinToString(",") { "\"AC$it\"" })
            append("]}")
        }
        val missingView = availableHandoff(handoffJson(assertions = assertionsJson))
        assertEquals(HandoffLimits.MAX_MISSING_ASSERTIONS, missingView.assertions.missingAssertionIds.size)
        assertTrue(missingView.warnings.any { it.contains("Showing the first 16 of 20 missing assertion ids") })

        val effects = (0 until 40).map { "call:X$it" }
        val effectsView = availableHandoff(handoffJson(unresolvedEffects = effects))
        assertEquals(HandoffLimits.MAX_UNRESOLVED_EFFECTS, effectsView.unresolvedEffects.size)
        assertTrue(effectsView.warnings.any { it.contains("Showing the first 32 of 40 unresolved effects") })

        val longEffect = "call:" + "e".repeat(400)
        val longText = availableHandoff(
            handoffJson(
                unresolvedEffects = listOf(longEffect),
                priorWorkspaceRev = "W".repeat(600),
            ),
        )
        val effect = longText.unresolvedEffects.single()
        assertEquals(HandoffLimits.MAX_REF_CHARS, effect.length)
        assertTrue(effect.endsWith("…"))
        assertEquals(128, longText.priorWorkspaceRev.length)
        assertTrue(longText.priorWorkspaceRev.endsWith("…"))
        assertTrue(longText.warnings.any { it.contains("Long handoff text fields were truncated for display") })
        assertTrue(longText.truncated)
    }

    @Test
    fun truncationFlagsAndToRunIdMismatchAreAdvisory() {
        val truncated = availableHandoff(handoffJson(truncated = true))
        assertTrue(truncated.truncated)
        assertTrue(truncated.warnings.any { it.contains("The handoff summary is marked truncated") })
        assertTrue(HandoffParser.badges(truncated).any { it.text == "truncated" && it.tone == PresentationTone.PENDING })
        assertEquals("true", HandoffParser.summaryRows(truncated).first { it.label == "truncated" }.value)

        val mismatch = availableHandoff(handoffJson(toRunId = "run-9"), currentRunId = "run-2")
        assertTrue(mismatch.warnings.any { it.contains("Handoff toRunId run-9 differs from currentRunId run-2") })
        assertTrue(mismatch.warnings.any { it.contains("advisory prior-run context only") })
        assertTrue(HandoffParser.summaryRows(mismatch).first { it.label == "toRunId" }.value == "run-9")

        val matching = availableHandoff(handoffJson(toRunId = "run-2"), currentRunId = "run-2")
        assertTrue(matching.warnings.none { it.contains("differs from currentRunId") })
        val noCurrentRun = availableHandoff(handoffJson(toRunId = "run-9"), currentRunId = null)
        assertTrue(noCurrentRun.warnings.none { it.contains("differs from currentRunId") })

        val noBundle = availableHandoff(
            handoffJson(
                extra = """{"priorBundleId":null,"priorBundleRef":null,"priorWorkspaceRev":null,"priorBundleEligible":null}""",
            ),
        )
        assertTrue(HandoffParser.bundleEmpty(noBundle))
        assertEquals("—", noBundle.priorWorkspaceRev)
        assertEquals("—", noBundle.priorBundleId)
        assertEquals("—", noBundle.priorBundleEligible)

        val manifestTruncated = availableHandoff(
            handoffJson(
                priorManifests = """{"count":2,"digests":["sha256:${"m".repeat(64)}","sha256:${"n".repeat(64)}"],"truncated":true}""",
            ),
        )
        assertTrue(manifestTruncated.manifests.truncated)
        assertTrue(manifestTruncated.truncated)
        assertTrue(manifestTruncated.warnings.any { it.contains("prior manifest list was marked truncated by the coordinator") })

        val emptyManifests = availableHandoff(
            handoffJson(
                priorManifests = """{"count":3,"digests":[],"truncated":false}""",
                priorManifestCount = 3,
            ),
        )
        assertEquals("No manifest digests available (count 3).", HandoffParser.manifestFallbackText(emptyManifests))
        assertTrue(emptyManifests.warnings.any { it.contains("Showing 0 of 3 prior manifest digests") })
        val zeroManifests = availableHandoff(handoffJson(priorManifests = """{"count":0,"digests":[],"truncated":false}"""))
        assertEquals("No prior manifests recorded.", HandoffParser.manifestFallbackText(zeroManifests))
    }
}

// MARK: - Takeover planner / record parser

class TakeoverPlannerTests {
    @Test
    fun reasonValidationTrimsAndRejectsEmptyNulAndOverlong() {
        val valid = TakeoverPlanner.validateReason("  operator takeover  ")
        assertTrue(valid.isValid)
        assertEquals("operator takeover", valid.trimmed)
        assertEquals(21, valid.rawLength)

        assertTrue(TakeoverPlanner.validateReason("   ").error!!.contains("non-empty"))
        assertTrue(TakeoverPlanner.validateReason("\n\t").error!!.contains("non-empty"))
        assertTrue(TakeoverPlanner.validateReason(null).error!!.contains("non-empty"))
        assertTrue(TakeoverPlanner.validateReason("bad\u0000reason").error!!.contains("NUL"))
        val tooLong = TakeoverPlanner.validateReason("x".repeat(1001))
        assertTrue(tooLong.error!!.contains("1001"))
        assertTrue(tooLong.error!!.contains("1000"))
        assertTrue(TakeoverPlanner.validateReason("x".repeat(1000)).isValid)
        val padded = TakeoverPlanner.validateReason("  " + "y".repeat(1000) + "  ")
        assertTrue(padded.isValid)
        assertEquals(1000, padded.trimmed.length)
    }

    @Test
    fun prepareBuildsExactSameNodeBodyAndDeterministicKey() {
        for (phase in listOf("HOLDING", "WAITING_DECISION", "AWAITING_ACCEPTANCE")) {
            val task = takeoverTask(phase = phase, rev = "5")
            val plan = TakeoverPlanner.prepare(task, "  operator takeover  ")
            assertEquals("task-1", plan.taskId)
            assertEquals("operator takeover", plan.reason)
            assertEquals("5", plan.request.expectedTaskRev)
            assertEquals("run-1", plan.request.runId)
            assertEquals("1", plan.request.epoch)
            assertEquals("operator takeover", plan.request.reason)
            assertTrue(plan.idempotencyKey.startsWith("androidclient-takeover:task-1:5:run-1:1:none:"))
            assertEquals(plan.idempotencyKey, TakeoverPlanner.prepare(task, "operator takeover").idempotencyKey)
            assertEquals(
                plan.idempotencyKey,
                TakeoverPlanner.prepare(task, "  operator takeover  ").idempotencyKey,
                "outer whitespace is trimmed before keying",
            )
            val encoded = JsonSupport.json.encodeToString(plan.request)
            assertEquals(setOf("expectedTaskRev", "runId", "epoch", "reason"), Json.parseToJsonElement(encoded).jsonObject.keys)
            assertFalse(encoded.contains("targetNodeId"), "same-node body must not carry targetNodeId: $encoded")
            assertFalse(encoded.contains("instruction"))
            assertFalse(encoded.contains("kind"))
        }

        val base = takeoverTask()
        val baseKey = TakeoverPlanner.prepare(base, "operator takeover").idempotencyKey
        assertTrue(TakeoverPlanner.prepare(base, "another reason").idempotencyKey != baseKey)
        assertTrue(TakeoverPlanner.prepare(base.copy(rev = "6"), "operator takeover").idempotencyKey != baseKey)
        assertTrue(TakeoverPlanner.prepare(base.copy(currentRunId = "run-2"), "operator takeover").idempotencyKey != baseKey)
        assertTrue(TakeoverPlanner.prepare(base.copy(currentRunEpoch = "2"), "operator takeover").idempotencyKey != baseKey)

        val withExpiredSteer = takeoverTask(latest = takeoverSteer(status = "EXPIRED"))
        val withSteerKey = TakeoverPlanner.prepare(withExpiredSteer, "operator takeover").idempotencyKey
        assertTrue(withSteerKey.contains(":cmd-steer-1:"))
        assertTrue(withSteerKey != baseKey, "latest command id participates in the key")
        assertEquals(withSteerKey, TakeoverPlanner.prepare(withExpiredSteer, "operator takeover").idempotencyKey)
    }

    @Test
    fun activeAndUnsafePhasesAreRejectedLocally() {
        for (phase in listOf("PREPARING", "CORRECTING", "RUNNING")) {
            val error = assertFailsWith<ClientError> { TakeoverPlanner.prepare(takeoverTask(phase = phase), "operator") }
            assertEquals("INVALID_TASK_STATE", error.code)
            assertTrue(error.message.contains("cancel/stop before takeover"), "${phase}: ${error.message}")
            assertTrue(error.message.contains(phase))
        }
        for (phase in listOf("QUEUED", "STOPPING", "CANCELLED", "DONE", "BLOCKED", "FAILED", "UNKNOWN_PHASE")) {
            val error = assertFailsWith<ClientError> { TakeoverPlanner.prepare(takeoverTask(phase = phase), "operator") }
            assertEquals("INVALID_TASK_STATE", error.code)
            assertTrue(error.message.contains("HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE"), "$phase: ${error.message}")
            assertTrue(error.message.contains(phase))
        }
    }

    @Test
    fun runEpochEpochFallbackAndInFlightControlGating() {
        assertEquals(
            "NO_ACTIVE_RUN",
            assertFailsWith<ClientError> { TakeoverPlanner.prepare(takeoverTask(runId = null), "operator") }.code,
        )
        assertEquals(
            "EPOCH_UNAVAILABLE",
            assertFailsWith<ClientError> { TakeoverPlanner.prepare(takeoverTask(epoch = null), "operator") }.code,
        )
        val fallback = takeoverTask(
            epoch = null,
            approvals = listOf(
                approval().copy(
                    boundFacts = mapOf(
                        "runId" to JsonPrimitive("run-1"),
                        "epoch" to JsonPrimitive("3"),
                    ),
                ),
            ),
        )
        assertEquals("3", TakeoverPlanner.prepare(fallback, "operator").request.epoch)

        for (kind in listOf("REQUEST_STOP", "CANCEL_RUN", "REQUEST_REPLAN", "STEER_RUN")) {
            for (status in listOf("PENDING", "DELIVERED", "ACCEPTED")) {
                val latest = if (kind == "STEER_RUN") takeoverSteer(status = status) else takeoverControl(kind, status)
                val error = assertFailsWith<ClientError> {
                    TakeoverPlanner.prepare(takeoverTask(latest = latest), "operator")
                }
                assertEquals("CONTROL_IN_PROGRESS", error.code, "$kind/$status")
                assertTrue(error.message.contains("is in flight"), "${kind}/${status}: ${error.message}")
                assertTrue(error.message.contains("stop/cancel/P3/P4 remain usable"))
            }
        }
        for (status in listOf("APPLIED", "REJECTED", "UNSUPPORTED", "UNKNOWN", "EXPIRED")) {
            val latest = takeoverControl("REQUEST_STOP", status)
            assertEquals("5", TakeoverPlanner.prepare(takeoverTask(latest = latest), "operator").request.expectedTaskRev)
            val steer = takeoverSteer(status = status)
            assertEquals("5", TakeoverPlanner.prepare(takeoverTask(latest = steer), "operator").request.expectedTaskRev)
        }

        val invalidRev = assertFailsWith<ClientError> {
            TakeoverPlanner.prepare(takeoverTask(rev = "0"), "operator")
        }
        assertEquals(ClientError.Kind.INVALID_REQUEST, invalidRev.kind)
        assertTrue(invalidRev.message.contains("Task revision is not a positive integer"))
    }

    @Test
    fun evaluateGatingStateAndQueuedTracking() {
        for (phase in listOf("HOLDING", "WAITING_DECISION", "AWAITING_ACCEPTANCE")) {
            val state = TakeoverPlanner.evaluate(takeoverTask(phase = phase))
            assertTrue(state.visible, phase)
            assertTrue(state.safePhase, phase)
            assertTrue(state.hasRun, phase)
            assertTrue(state.available, phase)
            assertFalse(state.queuedPending, phase)
            assertTrue(state.stateText!!.contains("Active phase $phase — same-node takeover is available"))
            assertTrue(state.stateText!!.contains("goal v1 stays unchanged; pending approvals will be superseded"))
            assertEquals(PresentationTone.INFO, state.stateTone)
        }

        for (phase in listOf("QUEUED", "PREPARING", "CORRECTING", "RUNNING", "VERIFYING", "STOPPING", "DONE", "CANCELLED", "BLOCKED", "FAILED")) {
            val state = TakeoverPlanner.evaluate(takeoverTask(phase = phase))
            assertFalse(state.visible, phase)
            assertFalse(state.available, phase)
            assertNull(state.stateText, phase)
        }

        val steerBusy = TakeoverPlanner.evaluate(takeoverTask(latest = takeoverSteer("PENDING")))
        assertTrue(steerBusy.visible)
        assertFalse(steerBusy.available)
        assertNotNull(steerBusy.anyBusy)
        assertTrue(steerBusy.stateText!!.contains("Takeover is disabled while Steer active turn command cmd-steer-1 (PENDING) is in flight"))
        assertTrue(steerBusy.stateText!!.contains("stop/cancel/P3/P4 remain usable"))
        assertEquals(PresentationTone.PENDING, steerBusy.stateTone)

        val stopBusy = TakeoverPlanner.evaluate(takeoverTask(latest = takeoverControl("REQUEST_STOP", "PENDING")))
        assertFalse(stopBusy.available)
        assertTrue(stopBusy.stateText!!.contains("Request stop command cmd-ctrl-1 (PENDING) is in flight"))

        val controlRequest = TakeoverPlanner.evaluate(takeoverTask(), controlRequestInFlight = true)
        assertFalse(controlRequest.available)
        assertTrue(controlRequest.stateText!!.contains("disabled while a control request is in flight; stop/cancel/P3/P4 remain usable"))
        assertEquals(PresentationTone.PENDING, controlRequest.stateTone)

        val takeoverRequest = TakeoverPlanner.evaluate(takeoverTask(), takeoverRequestInFlight = true)
        assertFalse(takeoverRequest.available)
        assertTrue(takeoverRequest.stateText!!.contains("Queuing takeover request"))
        assertEquals(PresentationTone.PENDING, takeoverRequest.stateTone)

        val noRun = TakeoverPlanner.evaluate(takeoverTask(runId = null))
        assertTrue(noRun.visible)
        assertFalse(noRun.hasRun)
        assertFalse(noRun.available)
        assertTrue(noRun.stateText!!.contains("current run or epoch is not known yet"))
        assertEquals(PresentationTone.WARNING, noRun.stateTone)

        val queuedOutcome = TakeoverPlanner.outcome(
            TakeoverAccepted(
                taskId = "task-1",
                fromRunId = "run-1",
                targetNodeId = "N3",
                commandId = "cmd-start-2",
                phase = "QUEUED",
                taskRev = "6",
                goalVersion = "1",
                reason = "operator",
            ),
            takeoverTask(),
        )
        val queuedTask = takeoverTask(phase = "QUEUED", rev = "6", runId = null, epoch = null)
        val queuedState = TakeoverPlanner.evaluate(queuedTask, queued = queuedOutcome)
        assertTrue(queuedState.visible)
        assertTrue(queuedState.queuedPending)
        assertFalse(queuedState.available)
        assertEquals(queuedOutcome, queuedState.queuedOutcome)
        assertTrue(queuedState.stateText!!.contains("Takeover queued — awaiting new START_RUN on node N3"))
        assertTrue(queuedState.stateText!!.contains("This is not complete yet"))
        assertEquals(PresentationTone.PENDING, queuedState.stateTone)

        // New run appeared: queued state clears; a RUNNING new run hides the card, a safe-phase new run re-enables it.
        val newRunningRun = takeoverTask(phase = "RUNNING", rev = "7", runId = "run-2", epoch = "2")
        val cleared = TakeoverPlanner.evaluate(newRunningRun, queued = queuedOutcome)
        assertFalse(cleared.queuedPending)
        assertNull(cleared.queuedOutcome)
        assertFalse(cleared.visible)
        val newHoldingRun = takeoverTask(phase = "HOLDING", rev = "8", runId = "run-2", epoch = "2")
        val rearmed = TakeoverPlanner.evaluate(newHoldingRun, queued = queuedOutcome)
        assertFalse(rearmed.queuedPending)
        assertTrue(rearmed.visible)
        assertTrue(rearmed.available)

        val otherTask = takeoverTask(taskId = "task-2", phase = "RUNNING", rev = "7", runId = "run-2", epoch = "2")
        assertNull(TakeoverPlanner.effectiveQueued(otherTask, queuedOutcome))
    }

    @Test
    fun queuedOutcomeNeverClaimsCompletion() {
        val task = takeoverTask(phase = "WAITING_DECISION", rev = "5", goalVersion = "2")
        val accepted = TakeoverAccepted(
            taskId = "task-1",
            fromRunId = "run-1",
            targetNodeId = "N3",
            commandId = "cmd-start-2",
            phase = "QUEUED",
            taskRev = "6",
            goalVersion = "2",
            reason = "operator takeover",
        )
        val outcome = TakeoverPlanner.outcome(accepted, task)
        assertEquals("Takeover queued", outcome.title)
        assertEquals(PresentationTone.PENDING, outcome.tone)
        assertEquals("QUEUED", outcome.phase)
        assertEquals("6", outcome.taskRev)
        assertEquals("2", outcome.goalVersion)
        assertEquals("run-1", outcome.fromRunId)
        assertEquals("N3", outcome.targetNodeId)
        assertEquals("cmd-start-2", outcome.commandId)
        assertTrue(outcome.message.contains("task is QUEUED at rev 6"))
        assertTrue(outcome.message.contains("goal v2 unchanged"))
        assertTrue(outcome.message.contains("Awaiting new START_RUN on node N3"))
        assertTrue(outcome.message.contains("new run/thread from run-1; command cmd-start-2"))
        assertTrue(outcome.message.contains("This is not complete"))
        assertTrue(outcome.message.contains("run handoff card appears after the node claims the new run"))
        assertFalse(outcome.message.contains("cancelled"))
        assertFalse(outcome.message.contains("approved"))
        assertFalse(outcome.message.contains("Takeover complete"))

        val fallback = TakeoverPlanner.outcome(
            TakeoverAccepted(commandId = "cmd-x", fromRunId = "", targetNodeId = "", phase = "", taskRev = "", goalVersion = ""),
            takeoverTask(phase = "HOLDING", rev = "5", goalVersion = "3"),
        )
        assertEquals("run-1", fallback.fromRunId)
        assertEquals("unknown", fallback.targetNodeId)
        assertEquals("QUEUED", fallback.phase)
        assertEquals("5", fallback.taskRev)
        assertEquals("3", fallback.goalVersion)
        assertTrue(fallback.message.contains("node unknown"))
    }

    @Test
    fun failureMappingCoversCodesRefreshAndHints() {
        val refresh = listOf(
            Triple(409, "INVALID_TASK_STATE", ClientError.Kind.CONFLICT),
            Triple(409, "REV_CONFLICT", ClientError.Kind.CONFLICT),
            Triple(409, "RUN_CONFLICT", ClientError.Kind.CONFLICT),
            Triple(409, "KEY_REUSED", ClientError.Kind.CONFLICT),
            Triple(412, "EPOCH_STALE", ClientError.Kind.PRECONDITION_FAILED),
            Triple(409, "NO_ACTIVE_RUN", ClientError.Kind.CONFLICT),
            Triple(409, "NO_NODE_TARGET", ClientError.Kind.CONFLICT),
        )
        for ((status, code, kind) in refresh) {
            val error = ClientError(kind = kind, status = status, code = code, message = "server says $code")
            val failure = TakeoverPlanner.failure(error)
            assertEquals("Takeover not queued", failure.title)
            assertEquals(code, failure.code)
            assertTrue(failure.message.contains(code), "$code: ${failure.message}")
            assertTrue(failure.shouldRefresh, "$code should refresh")
            assertNotNull(failure.hint)
        }

        val activeError = ClientError(
            ClientError.Kind.CONFLICT,
            status = 409,
            code = "INVALID_TASK_STATE",
            message = "active turn phase RUNNING: cancel/stop before takeover",
        )
        val activeFailure = TakeoverPlanner.failure(activeError)
        assertTrue(activeFailure.message.contains("cancel/stop before takeover"))
        assertTrue(activeFailure.message.contains("HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE"))
        assertTrue(activeFailure.message.contains("The task has been refreshed."))

        val forbidden = TakeoverPlanner.failure(
            ClientError(ClientError.Kind.FORBIDDEN, status = 403, code = "FORBIDDEN", message = "task owned by another subject"),
        )
        assertFalse(forbidden.shouldRefresh)
        assertTrue(forbidden.message.contains("Only the task creator (same subject) may take over; choosing a target node does not change ownership"))
        assertTrue(forbidden.hint!!.contains("not authorized"))

        val nodeForbidden = TakeoverPlanner.failure(
            ClientError(ClientError.Kind.FORBIDDEN, status = 403, code = "NODE_FORBIDDEN", message = "node headers/tokens are not accepted"),
        )
        assertFalse(nodeForbidden.shouldRefresh)
        assertTrue(nodeForbidden.message.contains("node credentials (NODE_FORBIDDEN)"))
        assertTrue(nodeForbidden.hint!!.contains("user-only action"))

        val targetUnavailable = TakeoverPlanner.failure(
            ClientError(ClientError.Kind.CONFLICT, status = 409, code = "TARGET_NODE_UNAVAILABLE", message = "target node N4 is offline"),
        )
        assertTrue(targetUnavailable.shouldRefresh)
        assertTrue(targetUnavailable.message.contains("TARGET_NODE_UNAVAILABLE"))
        assertTrue(targetUnavailable.message.contains("Choose an online target node in the same project or same-node takeover"))
        assertTrue(targetUnavailable.message.contains("node list have been refreshed"))
        assertTrue(targetUnavailable.hint!!.contains("online target node"))

        val unauthenticated = TakeoverPlanner.failure(
            ClientError(ClientError.Kind.UNAUTHENTICATED, status = 401, code = "UNAUTHENTICATED", message = "run takeover requires an authenticated subject"),
        )
        assertFalse(unauthenticated.shouldRefresh)
        assertTrue(unauthenticated.message.contains("UNAUTHENTICATED"))

        val generic = TakeoverPlanner.failure(
            ClientError(ClientError.Kind.SERVER, status = 500, code = "INTERNAL", message = "HTTP 500"),
        )
        assertFalse(generic.shouldRefresh)
        assertTrue(generic.message.contains("HTTP 500"))

        val local = TakeoverPlanner.localFailure(
            ClientError(ClientError.Kind.CONFLICT, code = "INVALID_TASK_STATE", message = "Active turn phase RUNNING: cancel/stop before takeover."),
        )
        assertEquals("Takeover not queued", local.title)
        assertEquals("INVALID_TASK_STATE", local.code)
        assertTrue(local.message.contains("cancel/stop before takeover"))
        assertFalse(local.shouldRefresh, "local gating failures never request a refresh")

        val localValidation = TakeoverPlanner.localFailure(
            ClientError.invalidRequest("Enter a non-empty takeover reason; whitespace-only reasons are not sent."),
        )
        assertNull(localValidation.code)
        assertNull(localValidation.hint)
        assertFalse(localValidation.shouldRefresh)
    }

    @Test
    fun takeoverGatingDoesNotRegateExistingFlows() {
        val pendingApproval = approval(
            approvalId = "appr-1",
            taskId = "task-1",
            kind = "CORRECTION",
            taskRev = "5",
            executable = true,
        )
        val waiting = takeoverTask(phase = "WAITING_DECISION", rev = "5", approvals = listOf(pendingApproval))
        val takeoverState = TakeoverPlanner.evaluate(waiting)
        assertTrue(takeoverState.available)

        // Approval gating, options and P3 eligibility are untouched by takeover availability.
        ApprovalPlanner.validate(pendingApproval, "CORRECT")
        assertEquals(
            listOf("CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"),
            ApprovalPlanner.options(pendingApproval).map { it.choice },
        )
        assertTrue(GoalRevisionPlanner.canRevise(waiting))
        assertEquals(
            listOf(ControlKind.REQUEST_STOP, ControlKind.CANCEL_RUN, ControlKind.REQUEST_REPLAN),
            ControlPlanner.options(waiting).map { it.kind },
        )
        assertFalse(SteerPlanner.evaluate(waiting).visible, "holding/waiting without steer history hides the steer card")

        val running = takeoverTask(phase = "RUNNING", rev = "3", latest = takeoverSteer(status = "PENDING"))
        assertFalse(TakeoverPlanner.evaluate(running).visible)
        assertTrue(SteerPlanner.evaluate(running).visible)
        assertEquals(
            listOf(ControlKind.REQUEST_STOP, ControlKind.CANCEL_RUN),
            ControlPlanner.options(running).map { it.kind },
        )

        // A task with a handoff attached still allows same-node takeover when safe.
        val holdingWithHandoff = takeoverTask(
            phase = "HOLDING",
            rev = "9",
            runId = "run-3",
            epoch = "3",
            latestHandoff = handoffElement(handoffJson(fromRunId = "run-2", toRunId = "run-3", fromEpoch = "2", toEpoch = "3")),
        )
        assertTrue(TakeoverPlanner.evaluate(holdingWithHandoff).available)
        assertTrue(HandoffParser.decode(holdingWithHandoff) is HandoffState.Available)
    }
}

// MARK: - latestTakeover record parser

class TakeoverRecordParserTests {
    @Test
    fun absentMalformedAndValidLatestTakeover() {
        assertEquals(TakeoverRecordState.Absent, TakeoverRecordParser.parse(null))
        assertEquals(TakeoverRecordState.Absent, TakeoverRecordParser.parse(JsonNull))
        assertEquals(TakeoverRecordState.Absent, TakeoverRecordParser.decode(taskDetail()))
        val malformed = TakeoverRecordParser.parse(JsonPrimitive("bad"))
        assertTrue(malformed is TakeoverRecordState.Malformed)
        assertTrue(TakeoverRecordParser.malformedMessage((malformed as TakeoverRecordState.Malformed).reason).contains("task controls are unaffected"))

        val recordState = TakeoverRecordParser.decode(taskDetail(latestTakeover = handoffElement(takeoverRecordJson())))
        assertTrue(recordState is TakeoverRecordState.Available)
        val record = (recordState as TakeoverRecordState.Available).record
        assertEquals("takeover-1", record.takeoverId)
        assertEquals("task-1", record.taskId)
        assertEquals("READY", record.state)
        assertEquals("run-1", record.fromRunId)
        assertEquals("1", record.fromEpoch)
        assertEquals("2", record.fromGoalVersion)
        assertEquals("N3", record.sourceNodeId)
        assertEquals("N4", record.targetNodeId)
        assertEquals("cmd-export-1", record.exportCommandId)
        assertEquals("cmd-start-2", record.startCommandId)
        assertEquals("—", record.toRunId)
        assertEquals("sha256:" + "d".repeat(64), record.bundleDigest)
        assertEquals("4096", record.bundleSize)
        assertEquals("—", record.error)
        assertEquals("cross-node takeover", record.reason)
        assertEquals("2026-12-23T10:00:00Z", record.createdAt)
        assertEquals("2026-12-23T10:00:05Z", record.updatedAt)
        assertTrue(record.warnings.isEmpty())

        assertEquals("Bundle ready", TakeoverRecordParser.stateLabel("READY"))
        assertEquals(PresentationTone.PENDING, TakeoverRecordParser.stateTone("READY"))
        assertEquals("Export pending", TakeoverRecordParser.stateLabel("EXPORT_PENDING"))
        assertEquals(PresentationTone.PENDING, TakeoverRecordParser.stateTone("EXPORT_PENDING"))
        assertEquals("Claimed by target", TakeoverRecordParser.stateLabel("CLAIMED"))
        assertEquals(PresentationTone.SUCCESS, TakeoverRecordParser.stateTone("CLAIMED"))
        assertEquals("Failed", TakeoverRecordParser.stateLabel("FAILED"))
        assertEquals(PresentationTone.ERROR, TakeoverRecordParser.stateTone("FAILED"))
        assertEquals(PresentationTone.NEUTRAL, TakeoverRecordParser.stateTone("SOMETHING_ELSE"))

        assertTrue(TakeoverRecordParser.stateDetail(record, "QUEUED").contains("awaiting target node N4 to claim new START_RUN cmd-start-2"))
        assertTrue(TakeoverRecordParser.stateDetail(record, "QUEUED").contains("not complete yet"))
        val rows = TakeoverRecordParser.summaryRows(record).associate { it.label to it.value }
        assertEquals(
            listOf(
                "takeoverId", "taskId", "state", "fromRunId", "fromEpoch", "fromGoalVersion", "sourceNodeId",
                "targetNodeId", "exportCommandId", "startCommandId", "toRunId", "bundleDigest", "bundleSize",
                "error", "reason", "createdAt", "updatedAt",
            ),
            TakeoverRecordParser.summaryRows(record).map { it.label },
        )
        assertEquals("takeover-1", rows["takeoverId"])
        assertEquals("task-1", rows["taskId"])
        assertEquals("READY", rows["state"])
        assertEquals("run-1", rows["fromRunId"])
        assertEquals("1", rows["fromEpoch"])
        assertEquals("2", rows["fromGoalVersion"])
        assertEquals("N3", rows["sourceNodeId"])
        assertEquals("N4", rows["targetNodeId"])
        assertEquals("cmd-export-1", rows["exportCommandId"])
        assertEquals("cmd-start-2", rows["startCommandId"])
        assertEquals("—", rows["toRunId"])
        assertEquals("sha256:" + "d".repeat(64), rows["bundleDigest"])
        assertEquals("4096 bytes", rows["bundleSize"])
        assertEquals("—", rows["error"])
        assertEquals("cross-node takeover", rows["reason"])
        assertEquals(
            listOf("Bundle ready", "target: N4", "N3 → N4", "bundle ready"),
            TakeoverRecordParser.badges(record).map { it.text },
        )

        // CLAIMED carries toRunId; badges show the run transition and detail names it.
        val claimedState = TakeoverRecordParser.decode(
            taskDetail(
                latestTakeover = handoffElement(
                    takeoverRecordJson(state = "CLAIMED", toRunId = "run-2", error = null),
                ),
            ),
        )
        assertTrue(claimedState is TakeoverRecordState.Available)
        val claimed = (claimedState as TakeoverRecordState.Available).record
        assertEquals("run-2", claimed.toRunId)
        assertEquals("—", claimed.error)
        assertEquals("run-2", TakeoverRecordParser.summaryRows(claimed).first { it.label == "toRunId" }.value)
        assertEquals(
            listOf("Claimed by target", "target: N4", "run-1 → run-2", "bundle ready"),
            TakeoverRecordParser.badges(claimed).map { it.text },
        )
        assertTrue(TakeoverRecordParser.stateDetail(claimed, "RUNNING").contains("claimed new run run-2"))
        assertTrue(TakeoverRecordParser.stateDetail(claimed, "RUNNING").contains("Target claim is not task completion or approval"))
        assertTrue(TakeoverRecordParser.stateDetail(claimed, "RUNNING").contains("see the run handoff card"))
    }

    @Test
    fun stateDetailsAndBoundsAreSafe() {
        fun record(state: String, error: String? = null, extra: String? = null): com.agentconsistency.nodeclient.core.models.TakeoverRecord {
            val parsed = TakeoverRecordParser.parse(
                handoffElement(takeoverRecordJson(state = state, error = error, extra = extra)),
            )
            assertTrue(parsed is TakeoverRecordState.Available)
            return (parsed as TakeoverRecordState.Available).record
        }
        fun detail(state: String, error: String? = null, extra: String? = null, phase: String = "QUEUED"): String =
            TakeoverRecordParser.stateDetail(record(state, error, extra), phase)

        assertTrue(detail("EXPORT_PENDING").contains("exporting workspace from source node N3 to target node N4"))
        assertTrue(detail("EXPORT_PENDING").contains("not complete"))
        val claimedDetail = TakeoverRecordParser.stateDetail(
            record("CLAIMED", extra = """{"toRunId":"run-2"}"""),
            "RUNNING",
        )
        assertTrue(claimedDetail.contains("claimed new run run-2"))
        assertTrue(claimedDetail.contains("not task completion or approval"))
        assertTrue(detail("FAILED", "export digest mismatch").contains("export digest mismatch"))
        assertTrue(detail("FAILED", "export digest mismatch", phase = "BLOCKED").contains("(BLOCKED, fail-closed)"))
        assertTrue(detail("FAILED", "export digest mismatch").contains("no new run was started and the workspace bundle relay did not complete"))
        assertTrue(detail("WEIRD").contains("state WEIRD — progress is not recognized"))
        assertTrue(detail("WEIRD").contains("no completion is assumed"))

        val failed = record("FAILED", "bundle upload rejected", """{"toRunId":null,"sourceNodeId":"N3"}""")
        assertTrue(TakeoverRecordParser.summaryRows(failed).any { it.label == "error" && it.value == "bundle upload rejected" })
        assertEquals("Failed", TakeoverRecordParser.badges(failed).first().text)
        assertEquals(PresentationTone.ERROR, TakeoverRecordParser.badges(failed).first().tone)

        val longError = record("FAILED", "e".repeat(700))
        assertEquals(512, longError.error.length)
        assertTrue(longError.error.endsWith("…"))
        assertTrue(longError.warnings.any { it.contains("Long takeover text fields were truncated for display") })

        val secretRecord = record(
            "READY",
            extra = """{"boundFacts":{"cookie":"takeover-boundfacts-secret"},"token":"takeover-token-secret","archiveBase64":"raw-archive-secret"}""",
        )
        val rendered = (secretRecord.toString() + TakeoverRecordParser.summaryRows(secretRecord).joinToString("\n") +
            secretRecord.warnings.joinToString("\n")).lowercase()
        for (leaked in listOf("takeover-boundfacts-secret", "takeover-token-secret", "raw-archive-secret", "boundfacts", "archivebase64")) {
            assertFalse(rendered.contains(leaked), "takeover status leaked '$leaked'")
        }

        val missing = TakeoverRecordParser.parse(hashMapToJson("""{"state":"READY"}"""))
        assertTrue(missing is TakeoverRecordState.Available)
        val missingRecord = (missing as TakeoverRecordState.Available).record
        assertEquals("—", missingRecord.takeoverId)
        assertTrue(missingRecord.warnings.any { it.contains("takeover field(s) were missing or malformed") })
    }

    private fun hashMapToJson(json: String): JsonElement = Json.parseToJsonElement(json)
}

// MARK: - API tests

class TakeoverApiTests {
    private val request = TakeoverRequest(
        expectedTaskRev = "5",
        runId = "run-1",
        epoch = "1",
        reason = "operator takeover",
    )

    @Test
    fun requestTakeoverSendsExactSameNodeBodyWithDevActor() = runBlocking {
        val transport = MockTransport {
            jsonResponse(
                takeoverAcceptedJson(taskId = "task-9", fromRunId = "run-1", targetNodeId = "N3", commandId = "cmd-start-2", taskRev = "6", reason = "operator takeover"),
                status = 202,
            )
        }
        val accepted = devApi(transport).requestTakeover("task-9", request, "androidclient-takeover:k")
        assertEquals("task-9", accepted.taskId)
        assertEquals("run-1", accepted.fromRunId)
        assertEquals("N3", accepted.targetNodeId)
        assertEquals("cmd-start-2", accepted.commandId)
        assertEquals("QUEUED", accepted.phase)
        assertEquals("6", accepted.taskRev)
        assertEquals("1", accepted.goalVersion)
        assertEquals("operator takeover", accepted.reason)

        val recorded = transport.last()
        assertEquals("POST", recorded.method)
        assertEquals("/api/v1/tasks/task-9/takeover", URI(recorded.url).path)
        assertEquals("actor:U7", recorded.headers["X-Actor"])
        assertNull(recorded.headers["Cookie"])
        assertNull(recorded.headers["X-Node-Id"], "P6 is a user-only endpoint")
        assertNull(recorded.headers["X-Node-Token"], "P6 is a user-only endpoint")
        assertEquals("androidclient-takeover:k", recorded.headers["Idempotency-Key"])
        val body = Json.parseToJsonElement(transport.lastBody()).jsonObject
        assertEquals(setOf("expectedTaskRev", "runId", "epoch", "reason"), body.keys)
        assertEquals("5", body["expectedTaskRev"]!!.jsonPrimitive.content)
        assertEquals("run-1", body["runId"]!!.jsonPrimitive.content)
        assertEquals("1", body["epoch"]!!.jsonPrimitive.content)
        assertEquals("operator takeover", body["reason"]!!.jsonPrimitive.content)
        assertFalse(transport.lastBody().contains("targetNodeId"), "unknown fields are rejected by the coordinator")
        assertFalse(transport.lastBody().contains("instruction"))
        assertFalse(transport.lastBody().contains("kind"))
    }

    @Test
    fun requestTakeoverTrustedModeUsesCookieOnly() = runBlocking {
        val transport = MockTransport { jsonResponse(takeoverAcceptedJson(taskId = "task-9"), status = 202) }
        trustedApi(transport, cookie = "__Host-sinan_sso=session-cookie-value").requestTakeover("task-9", request, "k-takeover")
        val recorded = transport.last()
        assertEquals("__Host-sinan_sso=session-cookie-value", recorded.headers["Cookie"])
        assertNull(recorded.headers["X-Actor"], "trusted mode never sends X-Actor")
        assertNull(recorded.headers["X-Node-Id"])
        assertNull(recorded.headers["X-Node-Token"])
        assertEquals("k-takeover", recorded.headers["Idempotency-Key"])
    }

    @Test
    fun requestTakeoverValidatesBeforeNetwork() = runBlocking {
        val transport = MockTransport()
        val api = devApi(transport)

        suspend fun fails(req: TakeoverRequest, key: String = "k"): ClientError =
            assertFailsWith<ClientError> { api.requestTakeover("task-9", req, key) }

        assertTrue(fails(request.copy(reason = "   ")).message.contains("reason must not be empty or whitespace-only"))
        assertTrue(fails(request.copy(reason = "ok\u0000bad")).message.contains("NUL"))
        assertTrue(fails(request.copy(reason = "x".repeat(1001))).message.contains("at most 1000 characters"))
        assertTrue(fails(request.copy(expectedTaskRev = "0")).message.contains("positive integer"))
        assertTrue(fails(request.copy(expectedTaskRev = "abc")).message.contains("positive integer"))
        assertTrue(fails(request.copy(epoch = "-1")).message.contains("non-negative integer"))
        assertTrue(fails(request.copy(epoch = "x")).message.contains("non-negative integer"))
        assertTrue(fails(request.copy(runId = "  ")).message.contains("runId must not be empty"))
        assertTrue(fails(request, "   ").message.contains("Idempotency-Key"))
        assertTrue(transport.requests.isEmpty(), "validation failures must not touch the network")
    }

    @Test
    fun takeoverErrorsMapToTypedCodesAndRefreshSemantics() = runBlocking {
        val cases = listOf(
            Triple(409, "INVALID_TASK_STATE", ClientError.Kind.CONFLICT),
            Triple(409, "REV_CONFLICT", ClientError.Kind.CONFLICT),
            Triple(409, "RUN_CONFLICT", ClientError.Kind.CONFLICT),
            Triple(409, "KEY_REUSED", ClientError.Kind.CONFLICT),
            Triple(412, "EPOCH_STALE", ClientError.Kind.PRECONDITION_FAILED),
            Triple(409, "NO_ACTIVE_RUN", ClientError.Kind.CONFLICT),
            Triple(409, "NO_NODE_TARGET", ClientError.Kind.CONFLICT),
            Triple(403, "FORBIDDEN", ClientError.Kind.FORBIDDEN),
            Triple(403, "NODE_FORBIDDEN", ClientError.Kind.FORBIDDEN),
            Triple(409, "TARGET_NODE_UNAVAILABLE", ClientError.Kind.CONFLICT),
            Triple(400, "INVALID_REQUEST", ClientError.Kind.BAD_REQUEST),
            Triple(401, "UNAUTHENTICATED", ClientError.Kind.UNAUTHENTICATED),
        )
        for ((status, code, kind) in cases) {
            val transport = MockTransport { errorResponse(status, code, "detail for $code") }
            val error = assertFailsWith<ClientError> { devApi(transport).requestTakeover("task-9", request, "k") }
            assertEquals(code, error.code, code)
            assertEquals(kind, error.kind, code)
            assertEquals(status, error.status, code)
            val failure = TakeoverPlanner.failure(error)
            assertTrue(failure.message.contains(code) || failure.message.contains("Takeover"), "$code: ${failure.message}")
            assertEquals(code in TakeoverPlanner.refreshCodes, failure.shouldRefresh, code)
        }
        val nodeHint = ClientError(ClientError.Kind.FORBIDDEN, status = 403, code = "NODE_FORBIDDEN", message = "x")
        assertTrue(nodeHint.recoverySuggestion!!.contains("user-only"))
        val targetHint = ClientError(ClientError.Kind.CONFLICT, status = 409, code = "TARGET_NODE_UNAVAILABLE", message = "x")
        assertTrue(targetHint.recoverySuggestion!!.contains("online target node in the same project"))
    }

    @Test
    fun fetchTaskDecodesLatestHandoffAndLatestTakeover() = runBlocking {
        val taskJson = taskDetailJson(
            taskId = "task-1",
            phase = "RUNNING",
            rev = "7",
            currentRunId = "run-2",
            currentRunEpoch = "2",
            latestHandoff = handoffJson(fromRunId = "run-1", fromEpoch = "1", fromGoalVersion = "1", toRunId = "run-2", toEpoch = "2", toGoalVersion = "1"),
            latestTakeover = takeoverRecordJson(),
        )
        val transport = MockTransport { jsonResponse(taskJson) }
        val task = devApi(transport).fetchTask("task-1")
        assertEquals("/api/v1/tasks/task-1", URI(transport.last().url).path)
        assertNull(task.currentRunNodeId, "currentRunNodeId is absent in the fixture unless supplied")
        val handoff = HandoffParser.decode(task)
        assertTrue(handoff is HandoffState.Available)
        assertEquals("run-1", (handoff as HandoffState.Available).handoff.fromRunId)
        val record = TakeoverRecordParser.decode(task)
        assertTrue(record is TakeoverRecordState.Available)
        assertEquals("takeover-1", (record as TakeoverRecordState.Available).record.takeoverId)

        val noHandoff = devApi(MockTransport { jsonResponse(taskDetailJson(taskId = "task-1", currentRunId = "run-1", currentRunEpoch = "1")) }).fetchTask("task-1")
        assertEquals(HandoffState.Absent, HandoffParser.decode(noHandoff))
        assertEquals(TakeoverRecordState.Absent, TakeoverRecordParser.decode(noHandoff))

        val malformed = devApi(
            MockTransport { jsonResponse(taskDetailJson(taskId = "task-1", latestHandoff = "\"bad\"", latestTakeover = "42")) },
        ).fetchTask("task-1")
        assertTrue(HandoffParser.decode(malformed) is HandoffState.Malformed)
        assertTrue(TakeoverRecordParser.decode(malformed) is TakeoverRecordState.Malformed)
    }

    @Test
    fun fetchTaskDecodesCurrentRunNodeId() = runBlocking {
        val withNode = devApi(
            MockTransport {
                jsonResponse(
                    taskDetailJson(
                        taskId = "task-1",
                        phase = "RUNNING",
                        rev = "7",
                        currentRunId = "run-2",
                        currentRunEpoch = "2",
                        currentRunNodeId = "N3",
                    ),
                )
            },
        ).fetchTask("task-1")
        assertEquals("N3", withNode.currentRunNodeId)
        assertEquals("run-2", withNode.currentRunId)
        assertEquals("2", withNode.currentRunEpoch)

        val withoutNode = devApi(
            MockTransport {
                jsonResponse(
                    taskDetailJson(taskId = "task-1", phase = "QUEUED", rev = "6", currentRunId = null, currentRunEpoch = null),
                )
            },
        ).fetchTask("task-1")
        assertNull(withoutNode.currentRunNodeId)
        assertNull(withoutNode.currentRunId)
    }
}

// MARK: - Service-level takeover

class TakeoverTaskQueryServiceTests {
    @Test
    fun requestTakeoverSendsPreparedRequestAndReturnsQueuedOutcome() = runBlocking {
        val transport = MockTransport {
            jsonResponse(
                takeoverAcceptedJson(taskId = "task-9", fromRunId = "run-1", targetNodeId = "N3", commandId = "cmd-start-2", taskRev = "6", goalVersion = "1", reason = "operator takeover"),
                status = 202,
            )
        }
        val task = takeoverTask(taskId = "task-9", phase = "HOLDING", rev = "5")
        val service = TaskQueryService(devApi(transport))
        val outcome = service.requestTakeover(task, "  operator takeover  ")

        assertEquals("Takeover queued", outcome.title)
        assertEquals("task-9", outcome.taskId)
        assertEquals("run-1", outcome.fromRunId)
        assertEquals("N3", outcome.targetNodeId)
        assertEquals("cmd-start-2", outcome.commandId)
        assertEquals("QUEUED", outcome.phase)
        assertEquals("6", outcome.taskRev)
        assertEquals("1", outcome.goalVersion)
        assertEquals(PresentationTone.PENDING, outcome.tone)
        assertTrue(outcome.message.contains("This is not complete"))

        val recorded = transport.last()
        assertEquals("/api/v1/tasks/task-9/takeover", URI(recorded.url).path)
        assertEquals(TakeoverPlanner.idempotencyKey(task, "operator takeover"), recorded.headers["Idempotency-Key"])
        assertEquals("actor:U7", recorded.headers["X-Actor"])
        assertNull(recorded.headers["X-Node-Id"])
        assertNull(recorded.headers["X-Node-Token"])
        val body = Json.parseToJsonElement(transport.lastBody()).jsonObject
        assertEquals(setOf("expectedTaskRev", "runId", "epoch", "reason"), body.keys)
        assertEquals("5", body["expectedTaskRev"]!!.jsonPrimitive.content)
        assertEquals("run-1", body["runId"]!!.jsonPrimitive.content)
        assertEquals("1", body["epoch"]!!.jsonPrimitive.content)
        assertEquals("operator takeover", body["reason"]!!.jsonPrimitive.content)
    }

    @Test
    fun requestTakeoverRejectsLocalValidationAndGatingWithoutNetwork() = runBlocking {
        val transport = MockTransport()
        val service = TaskQueryService(devApi(transport))

        suspend fun errorFor(task: TaskDetail, reason: String?): ClientError =
            assertFailsWith<ClientError> { service.requestTakeover(task, reason) }

        assertTrue(errorFor(takeoverTask(), "   ").message.contains("non-empty"))
        assertTrue(errorFor(takeoverTask(), "x".repeat(1001)).message.contains("1000"))
        assertEquals("INVALID_TASK_STATE", errorFor(takeoverTask(phase = "RUNNING"), "operator").code)
        assertTrue(errorFor(takeoverTask(phase = "RUNNING"), "operator").message.contains("cancel/stop before takeover"))
        assertEquals("INVALID_TASK_STATE", errorFor(takeoverTask(phase = "QUEUED"), "operator").code)
        assertEquals("NO_ACTIVE_RUN", errorFor(takeoverTask(runId = null), "operator").code)
        assertEquals("CONTROL_IN_PROGRESS", errorFor(takeoverTask(latest = takeoverSteer("PENDING")), "operator").code)
        assertTrue(transport.requests.isEmpty())
    }

    @Test
    fun requestTakeoverPropagatesServerErrors() = runBlocking {
        for (code in listOf("INVALID_TASK_STATE", "REV_CONFLICT", "RUN_CONFLICT", "EPOCH_STALE", "KEY_REUSED", "FORBIDDEN", "NODE_FORBIDDEN")) {
            val status = if (code == "EPOCH_STALE") 412 else if (code == "FORBIDDEN" || code == "NODE_FORBIDDEN") 403 else 409
            val transport = MockTransport { errorResponse(status, code, "detail $code") }
            val error = assertFailsWith<ClientError> { TaskQueryService(devApi(transport)).requestTakeover(takeoverTask(), "operator") }
            assertEquals(code, error.code)
            val failure = TakeoverPlanner.failure(error)
            assertEquals(TakeoverPlanner.refreshCodes.contains(code), failure.shouldRefresh, code)
        }
    }

    @Test
    fun loadedTaskDetailExposesHandoffAndLatestTakeover() = runBlocking {
        val transport = MockTransport {
            jsonResponse(
                taskDetailJson(
                    taskId = "task-1",
                    phase = "RUNNING",
                    rev = "7",
                    currentRunId = "run-2",
                    currentRunEpoch = "2",
                    latestHandoff = handoffJson(toGoalVersion = "1", priorManifests = """{"count":1,"digests":["sha256:${"m".repeat(64)}"],"truncated":false}""", priorApprovals = emptyList()),
                    latestTakeover = takeoverRecordJson(state = "CLAIMED", toRunId = "run-2"),
                ),
            )
        }
        val detail = TaskQueryService(devApi(transport)).loadTaskDetail("task-1")
        assertNotNull(detail.latestHandoff)
        assertNotNull(detail.latestTakeover)
        val handoff = HandoffParser.decode(detail)
        assertTrue(handoff is HandoffState.Available)
        assertEquals("run-1", (handoff as HandoffState.Available).handoff.fromRunId)
        val record = TakeoverRecordParser.decode(detail)
        assertTrue(record is TakeoverRecordState.Available)
        assertEquals("CLAIMED", (record as TakeoverRecordState.Available).record.state)
        assertEquals("run-2", record.record.toRunId)
    }
}
