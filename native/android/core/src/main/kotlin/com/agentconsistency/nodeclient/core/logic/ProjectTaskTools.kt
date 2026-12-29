package com.agentconsistency.nodeclient.core.logic

import com.agentconsistency.nodeclient.core.models.NodeInfo

/** P1 observations stay scoped to their project and never enter the P2 payload. */
class ProjectTaskTools(
    private val projectId: String? = null,
    private val nodes: List<NodeInfo> = emptyList(),
) {
    private fun candidates(project: String): List<NodeInfo> =
        if (projectId != null && projectId == project.trim()) nodes else emptyList()

    private fun advertised(node: NodeInfo): Boolean =
        node.online == true && node.nodeId.isNotBlank() && node.capabilityRef.isNotBlank() &&
            idPattern.matches(node.environment?.harness.orEmpty()) &&
            node.availableActions.any { it == "read" || it == "write" }

    fun options(project: String): List<String> =
        (TaskCreateDraft.harnessOptions + candidates(project).filter(::advertised).mapNotNull {
            it.reportedHarness
        }).distinct()

    fun readOnly(draft: TaskCreateDraft, harness: String): Boolean {
        val node = candidates(draft.projectId).singleOrNull { it.nodeId == draft.nodeId.trim() }
        return node != null && node.reportedHarness == harness &&
            "read" in node.availableActions && "write" !in node.availableActions
    }

    fun issue(draft: TaskCreateDraft, hasGrants: Boolean = false): String? =
        issue(draft.projectId, draft.nodeId, draft.capabilityRef, draft.harness, draft.mode, hasGrants)

    /** Do not combine actions from other nodes, even if they share a harness ID. */
    fun issue(
        project: String, nodeId: String, capabilityRef: String, harness: String,
        mode: String, hasGrants: Boolean,
    ): String? {
        val name = harness.trim()
        if (name.isEmpty()) return TaskCreatePlanner.MISSING_HARNESS_MESSAGE
        if (!idPattern.matches(name)) return TaskCreatePlanner.INVALID_HARNESS_MESSAGE
        val builtin = name in TaskCreateDraft.harnessOptions
        val matches = candidates(project).filter { it.nodeId == nodeId.trim() }
        // A manual Codex/Claude route is available before loading this project's directory.
        if (builtin && projectId != project.trim()) return null
        val node = matches.singleOrNull() ?: return TaskCreatePlanner.INVALID_HARNESS_MESSAGE
        if ((!builtin && !advertised(node)) || node.online == false ||
            (node.reportedHarness != null && node.reportedHarness != name) ||
            (node.capabilityRef.isNotBlank() && node.capabilityRef != capabilityRef.trim())
        ) return TaskCreatePlanner.INVALID_HARNESS_MESSAGE

        val read = "read" in node.availableActions
        val write = "write" in node.availableActions
        if (read && !write && (mode.trim() != "READ_ONLY" || hasGrants)) return READ_ONLY_MESSAGE
        if (!builtin) {
            val supported = when (mode.trim()) {
                "READ_ONLY" -> read && !hasGrants
                "MANAGED_WRITE", "IMPLEMENT" -> write
                else -> false
            }
            if (!supported) return "Choose a supported mode. READ_ONLY requires an empty goal.allow."
        }
        return null
    }

    companion object {
        private val idPattern = Regex("[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
        const val READ_ONLY_MESSAGE = "This node is read-only. Set mode to READ_ONLY and goal.allow to []."
    }
}
