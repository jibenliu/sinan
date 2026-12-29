package com.agentconsistency.nodeclient.core

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.api.JsonSupport
import com.agentconsistency.nodeclient.core.config.BaseUrl
import com.agentconsistency.nodeclient.core.logic.TaskWebLinks
import com.agentconsistency.nodeclient.core.models.TaskDetail
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.decodeFromString
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertNull
import kotlin.test.assertTrue

/** Regression tests for additive Q1 task metadata and Web evidence deep links. */
class TaskDetailMetadataTests {
    @Test
    fun decodesExecutionMetadataFromTaskDetail() = runBlocking {
        val transport = MockTransport {
            jsonResponse(
                taskDetailJson(
                    taskId = "task-meta",
                    phase = "RUNNING",
                    rev = "4",
                    deliveryType = "analysis",
                    workspaceMode = "isolated_copy",
                    developmentSession = "iter-1",
                ),
            )
        }
        val detail = devApi(transport).fetchTask("task-meta")
        assertEquals("analysis", detail.deliveryType)
        assertEquals("isolated_copy", detail.workspaceMode)
        assertEquals("iter-1", detail.developmentSession)
        assertEquals("analysis", detail.effectiveDeliveryType)
        assertEquals("isolated_copy", detail.effectiveWorkspaceMode)
        assertEquals("RUNNING", detail.phase)
        assertEquals("4", detail.rev)
    }

    @Test
    fun legacyOrNullMetadataDecodesWithoutBreakingExistingFields() = runBlocking {
        val legacyTransport = MockTransport { jsonResponse(taskDetailJson(taskId = "legacy-1")) }
        val legacy = devApi(legacyTransport).fetchTask("legacy-1")
        assertNull(legacy.deliveryType)
        assertNull(legacy.workspaceMode)
        assertNull(legacy.developmentSession)
        assertEquals("code", legacy.effectiveDeliveryType)
        assertEquals("auto", legacy.effectiveWorkspaceMode)
        assertEquals("legacy-1", legacy.taskId)
        assertEquals("3", legacy.rev)

        val nullTransport = MockTransport {
            jsonResponse(
                """{"taskId":"legacy-2","projectId":"P9","creator":"actor:U7","clientTaskId":"id-2","goalVersion":"1","phase":"HOLDING","rev":"5",
                   "deliveryType":null,"workspaceMode":null,"developmentSession":null,"futureMetadata":{"anything":true}}""",
            )
        }
        val explicitNull = devApi(nullTransport).fetchTask("legacy-2")
        assertNull(explicitNull.deliveryType)
        assertNull(explicitNull.workspaceMode)
        assertNull(explicitNull.developmentSession)
        assertEquals("code", explicitNull.effectiveDeliveryType)
        assertEquals("auto", explicitNull.effectiveWorkspaceMode)
        assertEquals("HOLDING", explicitNull.phase)

        val blankTransport = MockTransport {
            jsonResponse(
                """{"taskId":"blank-1","goalVersion":"1","phase":"RUNNING","rev":"2","deliveryType":"  ","workspaceMode":"","developmentSession":" "}""",
            )
        }
        val blank = devApi(blankTransport).fetchTask("blank-1")
        assertEquals("code", blank.effectiveDeliveryType)
        assertEquals("auto", blank.effectiveWorkspaceMode)

        val direct = JsonSupport.json.decodeFromString<TaskDetail>(
            """{"taskId":"direct-1","goalVersion":"1","phase":"DONE","rev":"9","deliveryType":"code","workspaceMode":"git_worktree","developmentSession":"sess-1"}""",
        )
        assertEquals("code", direct.deliveryType)
        assertEquals("git_worktree", direct.workspaceMode)
        assertEquals("sess-1", direct.developmentSession)
    }
}

class TaskWebLinksTests {
    @Test
    fun buildsTaskEvidenceUrlForDevAndTrustedOrigins() {
        assertEquals(
            "http://127.0.0.1:8081/?project=P9&task=task-1&tab=evidence",
            TaskWebLinks.evidenceUrl("http://127.0.0.1:8081", "P9", "task-1"),
        )
        assertEquals(
            "https://sinan.example.com/?project=P9&task=task-1&tab=evidence",
            TaskWebLinks.evidenceUrl("https://sinan.example.com", projectId = "P9", taskId = "task-1"),
        )
        assertEquals(
            "https://sinan.example.com/?project=P9&task=task-1&tab=evidence",
            TaskWebLinks.evidenceUrl(BaseUrl.parse("https://sinan.example.com"), "P9", "task-1"),
        )
        assertEquals(
            "http://127.0.0.1:8081/?project=P9&task=task-1",
            TaskWebLinks.taskUrl("http://127.0.0.1:8081", "P9", "task-1"),
        )
        assertEquals(
            "http://127.0.0.1:8081/?project=P9&task=task-1&tab=overview",
            TaskWebLinks.taskUrl("http://127.0.0.1:8081", "P9", "task-1", tab = "overview"),
        )
        assertEquals(
            "http://127.0.0.1:8081/?project=P9&task=task-1",
            TaskWebLinks.taskUrl("http://127.0.0.1:8081", "P9", "task-1", tab = "   "),
            "blank tab is omitted",
        )
    }

    @Test
    fun percentEncodesProjectTaskAndTabParameters() {
        val url = TaskWebLinks.evidenceUrl(
            "https://sinan.example.com",
            projectId = " P 9/ä&x=1 ",
            taskId = "task/1?x=1&y=2#frag",
        )
        assertEquals(
            "https://sinan.example.com/?project=P%209%2F%C3%A4%26x%3D1&task=task%2F1%3Fx%3D1%26y%3D2%23frag&tab=evidence",
            url,
        )
        assertTrue(url.contains("project=P%209%2F%C3%A4%26x%3D1"))
        assertTrue(url.contains("task=task%2F1%3Fx%3D1%26y%3D2%23frag"))
        assertTrue(!url.contains("+"), "spaces must be encoded as %20, not +")

        assertEquals(
            "http://127.0.0.1:8081/?project=P9&task=task%201&tab=evidence%20%26%20sop",
            TaskWebLinks.taskUrl("http://127.0.0.1:8081", "P9", "task 1", tab = "evidence & sop"),
        )
        // Trimming happens before validation/encoding for project/task ids.
        assertEquals(
            "http://127.0.0.1:8081/?project=P9&task=task-1&tab=evidence",
            TaskWebLinks.evidenceUrl(" http://127.0.0.1:8081 ", " P9 ", " task-1 "),
        )
    }

    @Test
    fun rejectsInvalidOriginAndIdentifiers() {
        val badOrigin = assertFailsWith<ClientError> {
            TaskWebLinks.evidenceUrl("ftp://example.com", "P9", "task-1")
        }
        assertEquals(ClientError.Kind.CONFIGURATION, badOrigin.kind)
        assertTrue(badOrigin.message.contains("Base URL is invalid"))

        val pathOrigin = assertFailsWith<ClientError> {
            TaskWebLinks.evidenceUrl("https://example.com/console", "P9", "task-1")
        }
        assertEquals(ClientError.Kind.CONFIGURATION, pathOrigin.kind)

        for (bad in listOf("", "   ", "P\t9")) {
            val projectError = assertFailsWith<ClientError> {
                TaskWebLinks.evidenceUrl("http://127.0.0.1:8081", bad, "task-1")
            }
            assertEquals(ClientError.Kind.INVALID_REQUEST, projectError.kind)
            val taskError = assertFailsWith<ClientError> {
                TaskWebLinks.evidenceUrl("http://127.0.0.1:8081", "P9", bad)
            }
            assertEquals(ClientError.Kind.INVALID_REQUEST, taskError.kind)
        }
        val tabError = assertFailsWith<ClientError> {
            TaskWebLinks.taskUrl("http://127.0.0.1:8081", "P9", "task-1", tab = "evi\tdence")
        }
        assertEquals(ClientError.Kind.INVALID_REQUEST, tabError.kind)
    }

    @Test
    fun baseUrlWebUrlBuildsRootUrlsWithEncodedQueries() {
        val base = BaseUrl.parse("http://127.0.0.1:8081")
        assertEquals("http://127.0.0.1:8081/", base.webUrl())
        assertEquals(
            "http://127.0.0.1:8081/?project=P9&task=task-1&tab=evidence",
            base.webUrl("/", listOf("project" to "P9", "task" to "task-1", "tab" to "evidence")),
        )
        assertEquals(
            "http://127.0.0.1:8081/?project=P%209&task=task%2F1",
            base.webUrl(query = listOf("project" to "P 9", "task" to "task/1")),
        )
        assertEquals(
            "http://127.0.0.1:8081/api/v1/tasks?projectId=P%209",
            base.apiUrl("/v1/tasks", listOf("projectId" to "P 9")),
            "apiUrl encoding must stay unchanged",
        )
    }
}
