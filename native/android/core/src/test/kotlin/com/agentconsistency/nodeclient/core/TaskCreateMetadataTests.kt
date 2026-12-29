package com.agentconsistency.nodeclient.core

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.api.JsonSupport
import com.agentconsistency.nodeclient.core.api.NodeClientApi
import com.agentconsistency.nodeclient.core.logic.TaskCreateDraft
import com.agentconsistency.nodeclient.core.logic.TaskCreatePlanner
import com.agentconsistency.nodeclient.core.models.GoalText
import com.agentconsistency.nodeclient.core.models.TaskAccepted
import com.agentconsistency.nodeclient.core.models.TaskApprovalPolicyRequest
import com.agentconsistency.nodeclient.core.models.TaskCreateRequest
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.decodeFromString
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

/** Regression tests for optional P2 execution metadata and approval policy. */
class TaskCreateMetadataTests {
    private fun encoded(request: TaskCreateRequest): JsonObject =
        Json.parseToJsonElement(JsonSupport.json.encodeToString(request)).jsonObject

    private fun legacyRequest(
        harness: String = "codex",
        deliveryType: String? = null,
        workspaceMode: String? = null,
        developmentSession: String? = null,
        approvalPolicy: TaskApprovalPolicyRequest? = null,
    ): TaskCreateRequest = TaskCreateRequest(
        clientTaskId = "android-task-metadata",
        projectId = "P9",
        nodeId = "N3",
        harness = harness,
        mode = "MANAGED_WRITE",
        capabilityRef = "K1",
        sopRef = "timeline-change@1",
        goal = GoalText.sample(),
        deliveryType = deliveryType,
        workspaceMode = workspaceMode,
        developmentSession = developmentSession,
        approvalPolicy = approvalPolicy,
    )

    @Test
    fun defaultsPreserveLegacyBehaviorAndWirePayload() {
        val fresh = TaskCreateDraft()
        assertEquals("code", fresh.deliveryType)
        assertEquals("auto", fresh.workspaceMode)
        assertEquals("", fresh.developmentSession)
        assertFalse(fresh.makerChecker)
        assertEquals(1, fresh.requiredApprovals)
        assertNull(fresh.approvalPolicyRequest)
        assertNull(fresh.approvalPolicyForValidation)
        assertEquals(listOf("code", "analysis"), TaskCreateDraft.deliveryTypeOptions)
        assertEquals(listOf("auto", "isolated_copy", "git_worktree"), TaskCreateDraft.workspaceModeOptions)

        val draft = TaskCreateDraft.sample(harness = "codex")
        assertTrue(TaskCreatePlanner.validate(draft).isEmpty(), "legacy defaults must validate: ${TaskCreatePlanner.validate(draft)}")
        val prepared = TaskCreatePlanner.prepare(draft)
        assertNull(prepared.request.deliveryType)
        assertNull(prepared.request.workspaceMode)
        assertNull(prepared.request.developmentSession)
        assertNull(prepared.request.approvalPolicy)
        assertTrue(NodeClientApi.validateCreateRequest(prepared.request).isEmpty())

        val body = encoded(prepared.request)
        assertEquals(
            setOf("clientTaskId", "projectId", "nodeId", "harness", "mode", "capabilityRef", "sopRef", "goal"),
            body.keys,
            "default/legacy requests must keep the 8-field wire shape",
        )
        assertFalse(body.containsKey("deliveryType"))
        assertFalse(body.containsKey("workspaceMode"))
        assertFalse(body.containsKey("developmentSession"))
        assertFalse(body.containsKey("approvalPolicy"))
    }

    @Test
    fun validExecutionAndApprovalCombinationsValidateAndPrepare() {
        val valid = listOf(
            TaskCreateDraft.sample(harness = "codex", deliveryType = "analysis", workspaceMode = "isolated_copy"),
            TaskCreateDraft.sample(harness = "codex", deliveryType = "analysis", workspaceMode = "auto"),
            TaskCreateDraft.sample(harness = "codex", deliveryType = "code", workspaceMode = "auto"),
            TaskCreateDraft.sample(harness = "codex", deliveryType = "code", workspaceMode = "git_worktree", developmentSession = "iter-1"),
            TaskCreateDraft.sample(harness = "claude", deliveryType = "code", workspaceMode = "isolated_copy"),
            TaskCreateDraft.sample(harness = "codex", developmentSession = "  iter-1  "),
            TaskCreateDraft.sample(harness = "codex", developmentSession = "   "),
            TaskCreateDraft.sample(harness = "codex", developmentSession = "a"),
            TaskCreateDraft.sample(harness = "codex", developmentSession = "A.b_c-9"),
            TaskCreateDraft.sample(harness = "codex", developmentSession = "a".repeat(64)),
            TaskCreateDraft.sample(harness = "codex", makerChecker = true, requiredApprovals = 1),
            TaskCreateDraft.sample(harness = "codex", makerChecker = true, requiredApprovals = 2),
            TaskCreateDraft.sample(harness = "codex", makerChecker = true, requiredApprovals = 5),
        )
        for (draft in valid) {
            assertTrue(
                TaskCreatePlanner.validate(draft).isEmpty(),
                "expected valid draft, got ${TaskCreatePlanner.validate(draft)} for $draft",
            )
            val prepared = TaskCreatePlanner.prepare(draft)
            assertTrue(
                NodeClientApi.validateCreateRequest(prepared.request).isEmpty(),
                "prepared request must validate: ${NodeClientApi.validateCreateRequest(prepared.request)}",
            )
        }

        val trimmed = TaskCreatePlanner.prepare(TaskCreateDraft.sample(harness = "codex", developmentSession = "  iter-1  ")).request
        assertEquals("iter-1", trimmed.developmentSession)
        val blank = TaskCreatePlanner.prepare(TaskCreateDraft.sample(harness = "codex", developmentSession = "   ")).request
        assertNull(blank.developmentSession)
    }

    @Test
    fun nonDefaultMetadataIsEncodedAndDefaultsAreOmitted() {
        val worktree = TaskCreatePlanner.prepare(
            TaskCreateDraft.sample(
                harness = "codex",
                workspaceMode = "git_worktree",
                developmentSession = " iter-1 ",
                makerChecker = true,
                requiredApprovals = 3,
            ),
        ).request
        val worktreeBody = encoded(worktree)
        assertFalse(worktreeBody.containsKey("deliveryType"), "code default is omitted")
        assertEquals("git_worktree", worktreeBody["workspaceMode"]!!.jsonPrimitive.content)
        assertEquals("iter-1", worktreeBody["developmentSession"]!!.jsonPrimitive.content)
        val policy = worktreeBody["approvalPolicy"]!!.jsonObject
        assertEquals(setOf("makerChecker", "requiredApprovals"), policy.keys)
        assertTrue(policy["makerChecker"]!!.jsonPrimitive.boolean)
        assertEquals(3, policy["requiredApprovals"]!!.jsonPrimitive.int)
        assertTrue(NodeClientApi.validateCreateRequest(worktree).isEmpty())

        val analysis = TaskCreatePlanner.prepare(
            TaskCreateDraft.sample(harness = "codex", deliveryType = "analysis", workspaceMode = "isolated_copy"),
        ).request
        val analysisBody = encoded(analysis)
        assertEquals("analysis", analysisBody["deliveryType"]!!.jsonPrimitive.content)
        assertEquals("isolated_copy", analysisBody["workspaceMode"]!!.jsonPrimitive.content)
        assertFalse(analysisBody.containsKey("developmentSession"))
        assertFalse(analysisBody.containsKey("approvalPolicy"))
        assertTrue(NodeClientApi.validateCreateRequest(analysis).isEmpty())

        val makerOne = TaskCreatePlanner.prepare(
            TaskCreateDraft.sample(harness = "codex", makerChecker = true, requiredApprovals = 1),
        ).request
        val makerOnePolicy = encoded(makerOne)["approvalPolicy"]!!.jsonObject
        assertEquals(setOf("makerChecker"), makerOnePolicy.keys, "default quorum 1 is omitted, matching the Web client")
        assertTrue(makerOnePolicy["makerChecker"]!!.jsonPrimitive.boolean)
        assertTrue(NodeClientApi.validateCreateRequest(makerOne).isEmpty())

        // A non-default delivery type without other metadata is still sent.
        val analysisOnly = TaskCreatePlanner.prepare(
            TaskCreateDraft.sample(harness = "codex", deliveryType = "analysis", workspaceMode = "auto"),
        ).request
        val analysisOnlyBody = encoded(analysisOnly)
        assertEquals("analysis", analysisOnlyBody["deliveryType"]!!.jsonPrimitive.content)
        assertFalse(analysisOnlyBody.containsKey("workspaceMode"))

        // Legacy 8-field request constructor still encodes cleanly.
        val legacy = encoded(legacyRequest())
        assertFalse(legacy.containsKey("deliveryType"))
        assertFalse(legacy.containsKey("approvalPolicy"))
    }

    @Test
    fun invalidEnumsAndSessionPatternsAreRejectedLocally() {
        for (bad in listOf("other", "", "CODE", "unknown")) {
            val draft = TaskCreateDraft.sample(harness = "codex", deliveryType = bad)
            val issues = TaskCreatePlanner.validate(draft)
            assertTrue(
                issues.contains(TaskCreatePlanner.INVALID_DELIVERY_TYPE_MESSAGE),
                "deliveryType '$bad' issues: $issues",
            )
            val error = assertFailsWith<ClientError> { TaskCreatePlanner.prepare(draft) }
            assertEquals(ClientError.Kind.INVALID_REQUEST, error.kind)
        }
        for (bad in listOf("direct", "", "GIT_WORKTREE", "copy")) {
            val draft = TaskCreateDraft.sample(harness = "codex", workspaceMode = bad)
            val issues = TaskCreatePlanner.validate(draft)
            assertTrue(
                issues.contains(TaskCreatePlanner.INVALID_WORKSPACE_MODE_MESSAGE),
                "workspaceMode '$bad' issues: $issues",
            )
            val error = assertFailsWith<ClientError> { TaskCreatePlanner.prepare(draft) }
            assertEquals(ClientError.Kind.INVALID_REQUEST, error.kind)
        }
        for (bad in listOf("bad session", "-bad", ".bad", "_bad", "bad!", "bad/session", "ä", "a".repeat(65))) {
            val draft = TaskCreateDraft.sample(harness = "codex", developmentSession = bad)
            val issues = TaskCreatePlanner.validate(draft)
            assertTrue(
                issues.contains(TaskCreatePlanner.INVALID_DEVELOPMENT_SESSION_MESSAGE),
                "developmentSession '${bad.take(20)}' issues: $issues",
            )
            val error = assertFailsWith<ClientError> { TaskCreatePlanner.prepare(draft) }
            assertEquals(ClientError.Kind.INVALID_REQUEST, error.kind)
        }
    }

    @Test
    fun sessionCombinationRulesAreEnforcedLocally() {
        val analysis = TaskCreateDraft.sample(
            harness = "codex",
            deliveryType = "analysis",
            workspaceMode = "isolated_copy",
            developmentSession = "iter-1",
        )
        val analysisIssues = TaskCreatePlanner.validate(analysis)
        assertTrue(analysisIssues.contains(TaskCreatePlanner.SESSION_REQUIRES_CODE_MESSAGE), "issues: $analysisIssues")
        assertTrue(analysisIssues.contains(TaskCreatePlanner.SESSION_ISOLATED_COPY_MESSAGE), "issues: $analysisIssues")
        val analysisError = assertFailsWith<ClientError> { TaskCreatePlanner.prepare(analysis) }
        assertTrue(analysisError.message.contains(TaskCreatePlanner.SESSION_REQUIRES_CODE_MESSAGE))

        val analysisOnly = TaskCreateDraft.sample(harness = "codex", deliveryType = "analysis", developmentSession = "iter-1")
        assertTrue(TaskCreatePlanner.validate(analysisOnly).contains(TaskCreatePlanner.SESSION_REQUIRES_CODE_MESSAGE))

        val copy = TaskCreateDraft.sample(harness = "codex", workspaceMode = "isolated_copy", developmentSession = "iter-1")
        val copyIssues = TaskCreatePlanner.validate(copy)
        assertEquals(listOf(TaskCreatePlanner.SESSION_ISOLATED_COPY_MESSAGE), copyIssues)
        assertFailsWith<ClientError> { TaskCreatePlanner.prepare(copy) }

        val worktree = TaskCreateDraft.sample(harness = "codex", workspaceMode = "git_worktree", developmentSession = "iter-1")
        assertTrue(TaskCreatePlanner.validate(worktree).isEmpty())

        val analysisWorktree = TaskCreateDraft.sample(harness = "codex", deliveryType = "analysis", workspaceMode = "git_worktree")
        val worktreeIssues = TaskCreatePlanner.validate(analysisWorktree)
        assertEquals(listOf(TaskCreatePlanner.ANALYSIS_WORKTREE_MESSAGE), worktreeIssues)
        assertFailsWith<ClientError> { TaskCreatePlanner.prepare(analysisWorktree) }
    }

    @Test
    fun approvalPolicyBoundsAndMakerCheckerToggleAreValidated() {
        for (bad in listOf(0, -1, 6, 99)) {
            val draft = TaskCreateDraft.sample(harness = "codex", makerChecker = true, requiredApprovals = bad)
            val issues = TaskCreatePlanner.validate(draft)
            assertTrue(
                issues.contains(TaskCreatePlanner.APPROVAL_QUORUM_BOUNDS_MESSAGE),
                "requiredApprovals $bad issues: $issues",
            )
            val error = assertFailsWith<ClientError> { TaskCreatePlanner.prepare(draft) }
            assertTrue(error.message.contains(TaskCreatePlanner.APPROVAL_QUORUM_BOUNDS_MESSAGE))
        }
        val toggleOff = TaskCreateDraft.sample(harness = "codex", makerChecker = false, requiredApprovals = 2)
        val toggleIssues = TaskCreatePlanner.validate(toggleOff)
        assertTrue(
            toggleIssues.contains(TaskCreatePlanner.APPROVAL_QUORUM_REQUIRES_MAKER_CHECKER_MESSAGE),
            "issues: $toggleIssues",
        )
        assertFailsWith<ClientError> { TaskCreatePlanner.prepare(toggleOff) }

        val toggleOffZero = TaskCreateDraft.sample(harness = "codex", makerChecker = false, requiredApprovals = 0)
        assertTrue(TaskCreatePlanner.validate(toggleOffZero).contains(TaskCreatePlanner.APPROVAL_QUORUM_BOUNDS_MESSAGE))
    }

    @Test
    fun requestLevelValidationMirrorsDraftRules() {
        val base = legacyRequest()
        assertTrue(NodeClientApi.validateCreateRequest(base).isEmpty())

        assertTrue(
            NodeClientApi.validateCreateRequest(base.copy(deliveryType = "other"))
                .contains(TaskCreatePlanner.INVALID_DELIVERY_TYPE_MESSAGE),
        )
        assertTrue(
            NodeClientApi.validateCreateRequest(base.copy(workspaceMode = "direct"))
                .contains(TaskCreatePlanner.INVALID_WORKSPACE_MODE_MESSAGE),
        )
        assertTrue(
            NodeClientApi.validateCreateRequest(base.copy(developmentSession = "bad session"))
                .contains(TaskCreatePlanner.INVALID_DEVELOPMENT_SESSION_MESSAGE),
        )
        assertTrue(
            NodeClientApi.validateCreateRequest(base.copy(developmentSession = ""))
                .contains(TaskCreatePlanner.INVALID_DEVELOPMENT_SESSION_MESSAGE),
        )
        assertTrue(
            NodeClientApi.validateCreateRequest(base.copy(developmentSession = "iter-1", deliveryType = "analysis"))
                .contains(TaskCreatePlanner.SESSION_REQUIRES_CODE_MESSAGE),
        )
        assertTrue(
            NodeClientApi.validateCreateRequest(base.copy(developmentSession = "iter-1", workspaceMode = "isolated_copy"))
                .contains(TaskCreatePlanner.SESSION_ISOLATED_COPY_MESSAGE),
        )
        assertTrue(
            NodeClientApi.validateCreateRequest(base.copy(deliveryType = "analysis", workspaceMode = "git_worktree"))
                .contains(TaskCreatePlanner.ANALYSIS_WORKTREE_MESSAGE),
        )
        assertTrue(
            NodeClientApi.validateCreateRequest(base.copy(approvalPolicy = TaskApprovalPolicyRequest(makerChecker = true, requiredApprovals = 6)))
                .contains(TaskCreatePlanner.APPROVAL_QUORUM_BOUNDS_MESSAGE),
        )
        assertTrue(
            NodeClientApi.validateCreateRequest(base.copy(approvalPolicy = TaskApprovalPolicyRequest(makerChecker = true, requiredApprovals = 0)))
                .contains(TaskCreatePlanner.APPROVAL_QUORUM_BOUNDS_MESSAGE),
        )
        assertTrue(
            NodeClientApi.validateCreateRequest(base.copy(approvalPolicy = TaskApprovalPolicyRequest(makerChecker = false, requiredApprovals = 2)))
                .contains(TaskCreatePlanner.APPROVAL_QUORUM_REQUIRES_MAKER_CHECKER_MESSAGE),
        )
        // Request defaults: omitted quorum means 1, and legacy false/1 policy is accepted.
        assertTrue(
            NodeClientApi.validateCreateRequest(base.copy(approvalPolicy = TaskApprovalPolicyRequest(makerChecker = true)))
                .isEmpty(),
        )
        assertTrue(
            NodeClientApi.validateCreateRequest(base.copy(approvalPolicy = TaskApprovalPolicyRequest(makerChecker = false, requiredApprovals = 1)))
                .isEmpty(),
        )
    }

    @Test
    fun createTaskSendsMetadataAndAcceptsDevelopmentSession() = runBlocking {
        val transport = MockTransport {
            jsonResponse(
                """{"taskId":"task-9","goalVersion":"1","taskRev":"1","phase":"QUEUED","commandId":"cmd-1","developmentSession":"iter-1"}""",
            )
        }
        val api = devApi(transport)
        val prepared = TaskCreatePlanner.prepare(
            TaskCreateDraft.sample(
                harness = "codex",
                workspaceMode = "git_worktree",
                developmentSession = "iter-1",
                makerChecker = true,
                requiredApprovals = 2,
            ),
        )
        val accepted = api.createTask(prepared.request, prepared.idempotencyKey)
        assertEquals("iter-1", accepted.developmentSession)
        val sent = transport.last()
        assertEquals("POST", sent.method)
        assertEquals("http://127.0.0.1:8081/api/v1/tasks", sent.url)
        assertEquals("androidclient-task:${prepared.request.clientTaskId}", sent.headers["Idempotency-Key"])
        val body = Json.parseToJsonElement(sent.body!!.decodeToString()).jsonObject
        assertFalse(body.containsKey("deliveryType"))
        assertEquals("git_worktree", body["workspaceMode"]!!.jsonPrimitive.content)
        assertEquals("iter-1", body["developmentSession"]!!.jsonPrimitive.content)
        val policy = body["approvalPolicy"]!!.jsonObject
        assertTrue(policy["makerChecker"]!!.jsonPrimitive.boolean)
        assertEquals(2, policy["requiredApprovals"]!!.jsonPrimitive.int)

        // Invalid execution metadata is rejected before any network call.
        val before = transport.requests.size
        val badRequest = prepared.request.copy(developmentSession = "bad session")
        val error = assertFailsWith<ClientError> { api.createTask(badRequest, "key-bad") }
        assertEquals(ClientError.Kind.INVALID_REQUEST, error.kind)
        assertTrue(error.message.contains(TaskCreatePlanner.INVALID_DEVELOPMENT_SESSION_MESSAGE))
        val badPolicy = prepared.request.copy(
            approvalPolicy = TaskApprovalPolicyRequest(makerChecker = false, requiredApprovals = 3),
        )
        val policyError = assertFailsWith<ClientError> { api.createTask(badPolicy, "key-bad-policy") }
        assertTrue(policyError.message.contains(TaskCreatePlanner.APPROVAL_QUORUM_REQUIRES_MAKER_CHECKER_MESSAGE))
        assertEquals(before, transport.requests.size)
    }

    @Test
    fun taskAcceptedDecodesDevelopmentSessionAndToleratesAbsence() = runBlocking {
        val withSession = JsonSupport.json.decodeFromString<TaskAccepted>(
            """{"taskId":"task-1","goalVersion":"1","taskRev":"1","phase":"QUEUED","commandId":"cmd-1","developmentSession":"sess-abc"}""",
        )
        assertEquals("sess-abc", withSession.developmentSession)

        val legacy = JsonSupport.json.decodeFromString<TaskAccepted>(
            """{"taskId":"task-1","goalVersion":"1","taskRev":"1","phase":"QUEUED","commandId":"cmd-1"}""",
        )
        assertNull(legacy.developmentSession)

        val explicitNull = JsonSupport.json.decodeFromString<TaskAccepted>(
            """{"taskId":"task-1","goalVersion":"1","taskRev":"1","phase":"QUEUED","commandId":"cmd-1","developmentSession":null,"futureField":{"a":1}}""",
        )
        assertNull(explicitNull.developmentSession)
        assertEquals("task-1", explicitNull.taskId)

        val transport = MockTransport {
            jsonResponse("""{"taskId":"task-2","goalVersion":"2","taskRev":"3","phase":"PREPARING","commandId":"cmd-2"}""")
        }
        val accepted = devApi(transport).createTask(legacyRequest(), "key-1")
        assertNull(accepted.developmentSession)
    }
}
