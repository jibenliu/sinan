package com.agentconsistency.nodeclient.core

import com.agentconsistency.nodeclient.core.models.Approval
import com.agentconsistency.nodeclient.core.models.ApprovalKind
import com.agentconsistency.nodeclient.core.models.Goal
import com.agentconsistency.nodeclient.core.models.GoalClause
import com.agentconsistency.nodeclient.core.models.GoalParseException
import com.agentconsistency.nodeclient.core.models.GoalSourceRef
import com.agentconsistency.nodeclient.core.models.GoalText
import com.agentconsistency.nodeclient.core.models.GoalValidator
import com.agentconsistency.nodeclient.core.models.TaskDetail
import com.agentconsistency.nodeclient.core.models.TaskListPage
import com.agentconsistency.nodeclient.core.models.TaskPhase
import com.agentconsistency.nodeclient.core.models.TaskSummary
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

class GoalTests {
    @Test
    fun sampleGoalIsValidAndRoundTrips() {
        val sample = GoalText.sample()
        assertEquals(emptyList(), GoalValidator.validate(sample))
        val json = GoalText.prettyJson(sample)
        val parsed = GoalText.parse(json)
        assertEquals(sample, parsed)
        assertTrue(json.contains("\"instructionRef\""))
        assertTrue(json.contains("\"sourceRefs\""))
        assertTrue(json.contains("\"ref\": \"user-message:demo:instruction\""))
    }

    @Test
    fun acceptsStringAndObjectSourceRefsAndEncodesObjects() {
        val withStrings = GoalText.parse(
            """
            {
              "instructionRef": "Do the thing",
              "allow": [],
              "deny": [],
              "acceptanceRefs": ["AC01"],
              "sourceRefs": ["user-message:demo:instruction", {"ref": "repo:file", "locator": "web/index.html"}]
            }
            """.trimIndent(),
        )
        assertEquals("user-message:demo:instruction", withStrings.sourceRefs[0].ref)
        assertNull(withStrings.sourceRefs[0].locator)
        assertEquals("repo:file", withStrings.sourceRefs[1].ref)
        assertEquals("web/index.html", withStrings.sourceRefs[1].locator)

        val encoded = Json.parseToJsonElement(GoalText.prettyJson(withStrings)).jsonObject
        val sourceRefs = encoded["sourceRefs"]!!.jsonArray
        assertEquals("user-message:demo:instruction", sourceRefs[0].jsonObject["ref"]!!.jsonPrimitive.content)
        assertFalse(sourceRefs[0].jsonObject.containsKey("locator"))
        assertEquals("web/index.html", sourceRefs[1].jsonObject["locator"]!!.jsonPrimitive.content)
        assertFalse(encoded.containsKey("sopRef"))
        assertFalse(encoded.containsKey("digest"))
    }

    @Test
    fun rejectsEmptyAndMalformedGoalJson() {
        assertFailsWith<GoalParseException.Empty> { GoalText.parse("   ") }
        val invalid = assertFailsWith<GoalParseException.InvalidJson> { GoalText.parse("{not json") }
        assertTrue(invalid.message!!.startsWith("Goal JSON is invalid:"))
        val missingRef = assertFailsWith<GoalParseException.InvalidJson> {
            GoalText.parse("""{"instructionRef":"x","allow":[],"deny":[],"acceptanceRefs":["AC01"],"sourceRefs":[]}""".replace("\"sourceRefs\":[]", "\"sourceRefs\":[{}]"))
        }
        assertTrue(missingRef.message!!.contains("ref"))
    }

    @Test
    fun validationCollectsSemanticIssues() {
        val goal = Goal(
            instructionRef = " ",
            allow = listOf(
                GoalClause(
                    clauseId = "C1",
                    sourceRef = "src",
                    subject = "ROBOT",
                    polarity = "DENY",
                    objectRef = "path:a",
                    action = "write",
                    conditions = listOf(""),
                ),
            ),
            deny = listOf(
                GoalClause(
                    clauseId = "C1",
                    sourceRef = "src",
                    subject = "DEVELOPMENT",
                    polarity = "ALLOW",
                    objectRef = "path:b",
                    action = "write",
                ),
            ),
            acceptanceRefs = listOf("AC01", "AC01", ""),
            sourceRefs = listOf(GoalSourceRef(" "), GoalSourceRef("ok", " ")),
            sopRef = " ",
        )
        val issues = GoalValidator.validate(goal)
        assertTrue(issues.any { it.contains("goal.instructionRef") })
        assertTrue(issues.any { it.contains("goal.acceptanceRefs[1] duplicates") })
        assertTrue(issues.any { it.contains("goal.acceptanceRefs[2]") })
        assertTrue(issues.any { it.contains("goal.sourceRefs[0].ref") })
        assertTrue(issues.any { it.contains("goal.sourceRefs[1].locator") })
        assertTrue(issues.any { it.contains("goal.allow[0].subject") })
        assertTrue(issues.any { it.contains("goal.allow[0].polarity must be 'ALLOW'") })
        assertTrue(issues.any { it.contains("goal.deny[0].polarity must be 'DENY'") })
        assertTrue(issues.any { it.contains("duplicated across allow/deny") })
        assertTrue(issues.any { it.contains("goal.allow[0].conditions[0]") })
        assertTrue(issues.any { it.contains("goal.sopRef") })
    }

    @Test
    fun validationRequiresAcceptanceAndSourceRefs() {
        val goal = Goal(
            instructionRef = "Do it",
            acceptanceRefs = emptyList(),
            sourceRefs = emptyList(),
        )
        val issues = GoalValidator.validate(goal)
        assertTrue(issues.any { it.contains("goal.acceptanceRefs must contain") })
        assertTrue(issues.any { it.contains("goal.sourceRefs must contain") })
    }

    @Test
    fun validationErrorsSurfaceThroughParse() {
        val error = assertFailsWith<GoalParseException.Validation> {
            GoalText.parse("""{"instructionRef":"Do it","allow":[],"deny":[],"acceptanceRefs":[],"sourceRefs":[]}""")
        }
        assertTrue(error.issues.any { it.contains("acceptanceRefs") })
        assertTrue(error.message!!.startsWith("Goal needs attention:"))
    }
}

class ModelDecodingTests {
    private val tolerant = Json { ignoreUnknownKeys = true; coerceInputValues = true; explicitNulls = false }

    @Test
    fun decodesTaskSummaryAndListPageTolerantly() {
        val summary = tolerant.decodeFromString(TaskSummary.serializer(), taskSummaryJson(rev = "3"))
        assertEquals("task-1", summary.taskId)
        assertEquals("3", summary.rev)
        assertEquals(TaskPhase.RUNNING, summary.phaseValue)

        val page = tolerant.decodeFromString(
            TaskListPage.serializer(),
            """{"items":[${taskSummaryJson(rev = "4")}],"hasMore":false,"nextCursor":null,"futureField":true}""",
        )
        assertEquals(1, page.items.size)
        assertEquals("4", page.items[0].rev)
        assertEquals("", page.nextCursor)
        assertFalse(page.hasMore)

        val legacyPage = tolerant.decodeFromString(TaskListPage.serializer(), """{"items":[]}""")
        assertEquals(emptyList(), legacyPage.items)
        assertEquals("", legacyPage.nextCursor)
    }

    @Test
    fun decodesNumericRevisionFieldsAndMissingOptionalFields() {
        val summary = tolerant.decodeFromString(
                TaskSummary.serializer(),
                """{"taskId":"t1","projectId":"P9","goalVersion":2,"phase":"DONE","rev":7}""",
            )
        assertEquals("2", summary.goalVersion)
        assertEquals("7", summary.rev)
        assertEquals("", summary.creator)
        assertNull(summary.currentRunId)
        assertEquals(TaskPhase.DONE, summary.phaseValue)
    }

    @Test
    fun decodesFullTaskDetailWithApprovalsAndControl() {
        val detail = tolerant.decodeFromString(
                TaskDetail.serializer(),
                taskDetailJson(
                    phase = "WAITING_DECISION",
                    rev = "6",
                    goalVersion = "2",
                    latestControlCommand = controlCommandJson(
                        kind = "REQUEST_REPLAN",
                        status = "APPLIED",
                        expectedPhase = "WAITING_DECISION",
                        receipt = receiptJson("APPLIED", "replan acknowledged"),
                    ),
                    approvals = listOf(
                        approvalJson(approvalId = "appr-1", kind = "CORRECTION", state = "DECIDED", executable = false),
                        approvalJson(approvalId = "appr-2", kind = "FINAL", state = "PENDING", taskRev = "6"),
                    ),
                    goal = GoalText.prettyJson(GoalText.sample()),
                ),
            )
        assertEquals("task-1", detail.taskId)
        assertEquals("6", detail.rev)
        assertEquals("2", detail.goalVersion)
        assertEquals(TaskPhase.WAITING_DECISION, detail.phaseValue)
        assertEquals("1", detail.currentRunEpoch)
        assertEquals(2, detail.approvals.size)
        assertEquals(listOf("appr-1", "appr-2"), detail.approvals.map { it.approvalId })
        assertEquals(ApprovalKind.CORRECTION, detail.approvals[0].kindValue)
        assertFalse(detail.approvals[0].isExecutable)
        assertTrue(detail.approvals[1].isExecutable)
        assertEquals(listOf("ACCEPT", "RETURN"), detail.approvals[1].choices)
        assertEquals("N3", detail.approvals[1].boundFacts!!["nodeId"]!!.jsonPrimitive.content)
        assertEquals(120, detail.approvals[1].remainingSeconds)
        val control = assertNotNull(detail.latestControlCommand)
        assertEquals("REQUEST_REPLAN", control.kind)
        assertEquals("APPLIED", control.status)
        assertEquals("replan acknowledged", control.nativeReceipt?.reason)
        assertEquals("7", control.nativeReceipt?.receiptSeq)
        assertEquals("Create or repla", detail.goal!!.instructionRef.take(15))
    }

    @Test
    fun decodesNullableTaskDetailFields() {
        val json = """{"taskId":"t1","projectId":"P9","goalVersion":"1","phase":"QUEUED","rev":"1","currentRunId":null,"currentRunEpoch":null,"latestControlCommand":null,"goal":null}"""
        val detail = tolerant.decodeFromString(TaskDetail.serializer(), json)
        assertEquals("QUEUED", detail.phase)
        assertNull(detail.currentRunId)
        assertNull(detail.currentRunEpoch)
        assertNull(detail.latestControlCommand)
        assertNull(detail.goal)
        assertEquals(emptyList(), detail.approvals)
    }

    @Test
    fun decodesApprovalWithMissingOptionalFields() {
        val json = """{"approvalId":"a1","kind":"FINAL","state":"PENDING","approvalRev":"1","taskRev":"2","boundDigest":"d","expiresAt":"2026-12-23T10:00:00Z"}"""
        val approval = tolerant.decodeFromString(Approval.serializer(), json)
        assertEquals("a1", approval.approvalId)
        assertTrue(approval.isPending)
        assertFalse(approval.isExecutable)
        assertEquals(emptyList(), approval.choices)
        assertNull(approval.boundFacts)
    }

    @Test
    fun decodesWriteResponses() {
        val accepted = tolerant.decodeFromString(
                com.agentconsistency.nodeclient.core.models.TaskAccepted.serializer(),
                """{"taskId":"task-9","goalVersion":1,"taskRev":1,"phase":"QUEUED","commandId":"cmd-1"}""",
            )
        assertEquals("task-9", accepted.taskId)
        assertEquals("1", accepted.goalVersion)
        assertEquals("1", accepted.taskRev)

        val decision = tolerant.decodeFromString(
                com.agentconsistency.nodeclient.core.models.ApprovalDecisionResponse.serializer(),
                """{"decisionId":"dec-1","taskRev":"7","taskPhase":"CANCELLED","choice":"CANCEL","commandId":"cmd-ctrl-9","approvalRev":2}""",
            )
        assertEquals("dec-1", decision.decisionId)
        assertEquals("7", decision.taskRev)
        assertEquals("CANCELLED", decision.taskPhase)
        assertEquals("2", decision.approvalRev)

        val command = tolerant.decodeFromString(
                com.agentconsistency.nodeclient.core.models.TaskCommandAccepted.serializer(),
                """{"taskId":"task-9","commandId":"cmd-ctrl-9","kind":"REQUEST_STOP","status":"PENDING","phase":"STOPPING","taskRev":"7"}""",
            )
        assertEquals("cmd-ctrl-9", command.commandId)
        assertEquals("PENDING", command.status)
        assertEquals("STOPPING", command.phase)
        assertEquals("7", command.taskRev)

        val nodes = tolerant.decodeFromString(
                com.agentconsistency.nodeclient.core.models.NodeDirectoryPage.serializer(),
                """{"nodes":[{"nodeId":"N3","capabilityRef":"K1","lastSeen":"2026-12-23T08:00:00Z","availableActions":["START_RUN","REQUEST_STOP"],"environment":{"harness":"codex","deviceVersion":"1.0"}}]}""",
            )
        assertEquals(1, nodes.nodes.size)
        assertEquals("codex", nodes.nodes[0].reportedHarness)
    }

    @Test
    fun requiredTaskFieldsAreEnforced() {
        assertFailsWith<Exception> {
            Json.Default.decodeFromString(TaskSummary.serializer(), """{"projectId":"P9","phase":"QUEUED"}""")
        }
    }
}
