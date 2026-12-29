package com.agentconsistency.nodeclient.core

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.api.NodeClientApi
import com.agentconsistency.nodeclient.core.logic.ProjectTaskTools
import com.agentconsistency.nodeclient.core.logic.TaskCreateDraft
import com.agentconsistency.nodeclient.core.logic.TaskCreatePlanner
import com.agentconsistency.nodeclient.core.logic.TaskQueryService
import com.agentconsistency.nodeclient.core.models.GoalText
import com.agentconsistency.nodeclient.core.models.NodeEnvironmentInfo
import com.agentconsistency.nodeclient.core.models.NodeInfo
import com.agentconsistency.nodeclient.core.state.ClientUiState
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class ProjectTaskToolsTests {
    private val writer = NodeInfo(
        nodeId = "N3", capabilityRef = "K1", online = true,
        environment = NodeEnvironmentInfo("opencode"), availableActions = listOf("read", "write"),
    )
    private val reader = writer.copy(nodeId = "N4", environment = NodeEnvironmentInfo("dsh"),
                                     availableActions = listOf("read"))
    private val draft = TaskCreateDraft.sample(projectId = "P9", harness = "opencode")
    private val tools = ProjectTaskTools("P9", listOf(writer, reader))

    @Test
    fun catalogRequiresCurrentOnlineProjectNodeAndExplicitChoice() {
        val state = ClientUiState(nodesProjectId = "P9", nodes = listOf(
            writer, reader, writer.copy(nodeId = "N5"),
            writer.copy(nodeId = "N6", online = false, environment = NodeEnvironmentInfo("offline")),
            writer.copy(nodeId = "N7", online = null, environment = NodeEnvironmentInfo("uncertain")),
            writer.copy(nodeId = "N8", availableActions = listOf("draft"), environment = NodeEnvironmentInfo("draft")),
            writer.copy(nodeId = "N9", environment = NodeEnvironmentInfo("../../unsafe")),
        ))
        assertEquals(listOf("codex", "claude", "opencode", "dsh"), state.taskTools.options("P9"))
        assertEquals(TaskCreateDraft.harnessOptions, state.taskTools.options("P8"))
        assertEquals(TaskCreateDraft.harnessOptions, state.copy(isLoadingNodes = true).taskTools.options("P9"))
        assertEquals(TaskCreateDraft.harnessOptions, state.copy(nodesError = "error").taskTools.options("P9"))
        assertEquals("", TaskCreateDraft.sample().selectNode(writer).harness)
        assertEquals("opencode", draft.selectNode(reader).harness)
        for (bad in listOf(draft.selectNode(reader), draft.copy(projectId = "P7"),
                           draft.copy(capabilityRef = "old"), draft.copy(nodeId = "N6"),
                           draft.copy(mode = "unknown"), draft.copy(harness = "custom"))) {
            assertTrue(TaskCreatePlanner.validate(bad, state.taskTools).isNotEmpty())
            assertFailsWith<ClientError> { TaskCreatePlanner.prepare(bad, state.taskTools) }
        }
        assertFailsWith<ClientError> { TaskCreatePlanner.prepare(draft) }
        val manual = draft.copy(harness = "codex", nodeId = "unknown-node")
        assertTrue(TaskCreatePlanner.validate(manual).isEmpty())
        assertFailsWith<ClientError> { TaskCreatePlanner.prepare(manual, state.taskTools) }
    }

    @Test
    fun readOnlyIsCheckedOnSelectedNodeRatherThanMergedByHarness() {
        val otherWriter = writer.copy(environment = reader.environment)
        val directory = ProjectTaskTools("P9", listOf(otherWriter, reader))
        val read = draft.selectNode(reader).copy(harness = "dsh", mode = "READ_ONLY")
        assertTrue(directory.readOnly(read, "dsh"))
        assertTrue(TaskCreatePlanner.validate(read, directory).contains(ProjectTaskTools.READ_ONLY_MESSAGE))
        val safe = read.copy(goalText = GoalText.prettyJson(GoalText.sample().copy(allow = emptyList())))
        val request = TaskCreatePlanner.prepare(safe, directory).request
        assertTrue(NodeClientApi.validateCreateRequest(request, directory).isEmpty())
        assertTrue(NodeClientApi.validateCreateRequest(request).isNotEmpty())
        for (bad in listOf(request.copy(mode = "MANAGED_WRITE"), request.copy(goal = GoalText.sample()),
                           request.copy(mode = "OTHER"))) {
            assertTrue(NodeClientApi.validateCreateRequest(bad, directory).isNotEmpty())
        }
        val builtinReader = reader.copy(environment = NodeEnvironmentInfo("codex"))
        val legacyTools = ProjectTaskTools("P9", listOf(builtinReader))
        assertFailsWith<ClientError> {
            TaskCreatePlanner.prepare(read.copy(harness = "codex"), legacyTools)
        }
    }

    @Test
    fun p1RecheckedBeforeOneP2PostWithNoCatalogInBody() = runBlocking {
        val transport = MockTransport { request ->
            if (request.method == "GET") jsonResponse(
                """{"nodes":[{"nodeId":"N3","online":true,"capabilityRef":"K1",
                   "environment":{"harness":"opencode"},"availableActions":["read","write"]}]}""",
            ) else jsonResponse(
                """{"taskId":"task-1","goalVersion":"1","taskRev":"1","phase":"QUEUED","commandId":"cmd-1"}""",
            )
        }
        val service = TaskQueryService(devApi(transport))
        val created = service.createTask(draft, tools)
        assertEquals("task-1", created.accepted.taskId)
        assertEquals(listOf("GET", "POST"), transport.requests.map { it.method })
        assertTrue(transport.requests.first().url.endsWith("/projects/P9/nodes?harness=opencode&requiredMode=MANAGED_WRITE"))
        assertFalse("Idempotency-Key" in transport.requests.first().headers)
        val posted = Json.parseToJsonElement(transport.lastBody()).jsonObject
        assertEquals("opencode", posted["harness"]?.jsonPrimitive?.content)
        assertFalse("availableActions" in transport.lastBody())
    }

    @Test
    fun staleOrUnapprovedRouteNeverPosts() = runBlocking {
        for (response in listOf(
            """{"nodes":[]}""",
            """{"nodes":[{"nodeId":"N3","online":false,"capabilityRef":"K1",
               "environment":{"harness":"opencode"},"availableActions":["write"]}]}""",
            """{"nodes":[{"nodeId":"N3","online":true,"capabilityRef":"K1",
               "environment":{"harness":"opencode"},"availableActions":["read"]}]}""",
        )) {
            val transport = MockTransport { jsonResponse(response) }
            val service = TaskQueryService(devApi(transport))
            assertFailsWith<ClientError> { service.createTask(draft) }
            assertTrue(transport.requests.isEmpty())
            assertFailsWith<ClientError> { service.createTask(draft, tools) }
            assertEquals(listOf("GET"), transport.requests.map { it.method })
        }
    }
}
