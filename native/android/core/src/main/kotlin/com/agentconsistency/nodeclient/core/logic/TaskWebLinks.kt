package com.agentconsistency.nodeclient.core.logic

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.config.BaseUrl
import com.agentconsistency.nodeclient.core.config.BaseUrlException

/**
 * Builds Web-console deep links for task views that remain Web-only.
 *
 * The Web console opens a task from
 * `<origin>/?project=<projectId>&task=<taskId>` and lands on the
 * Evidence & SOP tab when `tab=evidence` is present (tab ids: `overview`,
 * `approvals`, `evidence`, `goal`). Project, task and tab values are
 * percent-encoded as UTF-8 query components (spaces as `%20`).
 *
 * These links are outbound only: the app opens the browser/WebView through the
 * platform URI handler and never parses or trusts Web-console state in return.
 */
object TaskWebLinks {
    /** Tab id for the Web console Evidence & SOP view. */
    const val TAB_EVIDENCE = "evidence"

    /**
     * Build a task-specific Web URL from a validated Web origin (for example
     * `https://sinan.example.com` or `http://127.0.0.1:8081`).
     *
     * @throws ClientError CONFIGURATION when [origin] is not a valid origin.
     * @throws ClientError INVALID_REQUEST when project/task/tab are empty or
     *   contain control characters.
     */
    fun taskUrl(origin: String, projectId: String, taskId: String, tab: String? = null): String {
        val base = try {
            BaseUrl.parse(origin)
        } catch (error: BaseUrlException) {
            throw ClientError.configuration("Base URL is invalid for Web console links: ${error.error.message}")
        }
        return taskUrl(base, projectId, taskId, tab)
    }

    /** Typed-origin variant of [taskUrl]; no string parsing is performed. */
    fun taskUrl(base: BaseUrl, projectId: String, taskId: String, tab: String? = null): String {
        val project = required(projectId, "Project id")
        val task = required(taskId, "Task id")
        val query = mutableListOf(
            "project" to project,
            "task" to task,
        )
        val normalizedTab = tab?.trim().orEmpty()
        if (normalizedTab.isNotEmpty()) {
            if (normalizedTab.any { it.code < 0x20 || it.code == 0x7F }) {
                throw ClientError.invalidRequest("tab must not contain control characters.")
            }
            query += "tab" to normalizedTab
        }
        return base.webUrl("/", query)
    }

    /** Task-specific Web URL landing on the Evidence & SOP tab. */
    fun evidenceUrl(origin: String, projectId: String, taskId: String): String =
        taskUrl(origin, projectId, taskId, tab = TAB_EVIDENCE)

    /** Typed-origin variant of [evidenceUrl]. */
    fun evidenceUrl(base: BaseUrl, projectId: String, taskId: String): String =
        taskUrl(base, projectId, taskId, tab = TAB_EVIDENCE)

    private fun required(value: String, label: String): String {
        val trimmed = value.trim()
        if (trimmed.isEmpty()) throw ClientError.invalidRequest("$label must not be empty.")
        if (trimmed.any { it.code < 0x20 || it.code == 0x7F }) {
            throw ClientError.invalidRequest("$label must not contain control characters.")
        }
        return trimmed
    }
}
