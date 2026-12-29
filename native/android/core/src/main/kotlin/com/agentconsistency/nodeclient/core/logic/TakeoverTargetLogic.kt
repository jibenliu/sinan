package com.agentconsistency.nodeclient.core.logic

import com.agentconsistency.nodeclient.core.models.NodeInfo
import com.agentconsistency.nodeclient.core.models.TakeoverOutcome
import com.agentconsistency.nodeclient.core.models.TakeoverRecord
import com.agentconsistency.nodeclient.core.models.TakeoverRecordState
import com.agentconsistency.nodeclient.core.models.TakeoverTargetOption
import com.agentconsistency.nodeclient.core.models.TakeoverTargetPickerState
import com.agentconsistency.nodeclient.core.models.TaskDetail
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

/**
 * Pure target-node picker logic for cross-node P6 takeover (parity with the
 * web client). No Compose/Android dependencies: node options, online/lastSeen
 * labels, current-node exclusion, selection resolution and info notices are
 * unit-testable in `:core`.
 *
 * - The default option is "Same node — fork workspace" (empty node id).
 * - Every other project node is offered for cross-node bundle transfer; the
 *   current node (`Q1 currentRunNodeId`, falling back to
 *   `latestTakeover.sourceNodeId` / locally tracked queued takeover's source)
 *   is excluded.
 * - Offline nodes (`online == false`) are shown but disabled; unknown/absent
 *   `online` stays selectable best-effort. The coordinator remains
 *   authoritative (`TARGET_NODE_UNAVAILABLE`).
 */
object TakeoverTargetPicker {
    const val SAME_NODE_ID = ""
    const val SAME_NODE_LABEL = "Same node — fork workspace"
    const val MISSING = "—"

    val KNOWN_PROGRESS_STATES: Set<String> = setOf("EXPORT_PENDING", "READY", "CLAIMED", "FAILED")

    /**
     * Current/source node: Q1 `currentRunNodeId`, falling back to
     * `latestTakeover.sourceNodeId` and then the locally tracked queued
     * takeover's source (for run-less QUEUED/progress states).
     */
    fun sourceNodeId(task: TaskDetail, queued: TakeoverOutcome? = null): String {
        task.currentRunNodeId?.trim()?.takeIf { it.isNotEmpty() }?.let { return bounded(it, 128) }
        latestProgress(task)?.sourceNodeId
            ?.trim()
            ?.takeIf { it.isNotEmpty() && it != MISSING }
            ?.let { return bounded(it, 128) }
        queued?.sourceNodeId?.trim()?.takeIf { it.isNotEmpty() }?.let { return bounded(it, 128) }
        return ""
    }

    fun projectId(task: TaskDetail, fallback: String = ""): String =
        task.projectId.trim().takeIf { it.isNotEmpty() }
            ?: fallback.trim().takeIf { it.isNotEmpty() }
            ?: "P9"

    fun statusLabel(online: Boolean?): String = when (online) {
        true -> "online"
        false -> "offline"
        null -> "online status unknown"
    }

    fun targetLabel(node: NodeInfo): String {
        val id = bounded(node.nodeId.trim(), 128).ifEmpty { MISSING }
        val lastSeen = bounded(node.lastSeen.trim(), 64).ifEmpty { MISSING }
        return "Target node $id — workspace bundle transfer · ${statusLabel(node.online)} · last seen $lastSeen"
    }

    /** Parsed Q1 latestTakeover record (only when available; malformed is handled separately). */
    fun latestProgress(task: TaskDetail): TakeoverRecord? =
        (TakeoverRecordParser.decode(task) as? TakeoverRecordState.Available)?.record

    /** True whenever raw `latestTakeover` is present (including malformed/unknown states). */
    fun hasLatestTakeover(task: TaskDetail): Boolean {
        val raw = task.latestTakeover ?: return false
        return raw !is JsonNull
    }

    /**
     * Progress state for gating/display: "" when absent, "MALFORMED" for a
     * non-object payload, "UNKNOWN" for an object without a usable state, or
     * the (trimmed, bounded) state string.
     */
    fun progressState(task: TaskDetail): String {
        if (!hasLatestTakeover(task)) return ""
        val raw = task.latestTakeover
        val obj = raw as? JsonObject ?: return "MALFORMED"
        val state = (obj["state"] as? JsonPrimitive)?.content?.trim().orEmpty()
        return bounded(state, 64).ifEmpty { "UNKNOWN" }
    }

    /** Target node id for progress display (`latestTakeover` first, then local 202). */
    fun progressTargetNodeId(task: TaskDetail, queued: TakeoverOutcome? = null): String {
        latestProgress(task)?.targetNodeId
            ?.trim()
            ?.takeIf { it.isNotEmpty() && it != MISSING }
            ?.let { return bounded(it, 128) }
        queued?.targetNodeId?.trim()?.takeIf { it.isNotEmpty() && it != "unknown" }?.let { return bounded(it, 128) }
        return ""
    }

    /**
     * Other project nodes offered as cross-node targets: excludes the current
     * node, empty/duplicate ids, and bounds display fields. Server order is
     * preserved; offline nodes remain in the list (shown disabled).
     */
    fun otherNodes(task: TaskDetail, nodes: List<NodeInfo>, queued: TakeoverOutcome? = null): List<NodeInfo> {
        val source = sourceNodeId(task, queued)
        val seen = mutableSetOf<String>()
        val result = mutableListOf<NodeInfo>()
        for (raw in nodes) {
            val id = raw.nodeId.trim()
            if (id.isEmpty() || id == source || !seen.add(id)) continue
            result += raw.copy(
                nodeId = bounded(id, 128),
                capabilityRef = bounded(raw.capabilityRef.trim(), 128),
                lastSeen = bounded(raw.lastSeen.trim(), 64),
                availableActions = raw.availableActions.take(16).map { bounded(it, 64) },
            )
        }
        return result
    }

    /**
     * Resolve the effective picker selection. While safe, the user's choice is
     * kept only if it is an existing selectable target (offline/removed/current
     * resets to same-node); outside safe phases the progress target is shown
     * when it is still in the project node list.
     */
    fun effectiveSelection(
        safePhase: Boolean,
        requestedTarget: String?,
        otherNodes: List<NodeInfo>,
        progressTarget: String?,
    ): String {
        val requested = requestedTarget?.trim().orEmpty()
        if (safePhase) {
            return if (requested.isNotEmpty() && otherNodes.any { it.nodeId == requested && it.online != false }) {
                requested
            } else {
                SAME_NODE_ID
            }
        }
        val progress = progressTarget?.trim().orEmpty()
        return if (progress.isNotEmpty() && otherNodes.any { it.nodeId == progress }) progress else SAME_NODE_ID
    }

    fun targetNodeFor(nodes: List<NodeInfo>, targetNodeId: String?): NodeInfo? {
        val id = targetNodeId?.trim().orEmpty()
        if (id.isEmpty()) return null
        return nodes.firstOrNull { it.nodeId.trim() == id }
    }

    /**
     * Build the complete pure picker view for the Run takeover card.
     *
     * @param nodes project nodes fetched for `task.projectId` (caller filters
     *   by loaded project so a different project's list is never offered).
     * @param loading true while the project node fetch is in flight.
     * @param error node fetch error for this project, or null.
     * @param requestedTarget raw local selection state (empty = same-node).
     * @param queued locally tracked 202 takeover (fallback for progress/source).
     * @param safePhase true when the task is in a safe/idle takeover phase.
     */
    fun build(
        task: TaskDetail,
        nodes: List<NodeInfo>,
        loading: Boolean,
        error: String?,
        requestedTarget: String?,
        queued: TakeoverOutcome? = null,
        safePhase: Boolean,
        projectIdFallback: String = "",
    ): TakeoverTargetPickerState {
        val project = projectId(task, projectIdFallback)
        val source = sourceNodeId(task, queued)
        val other = otherNodes(task, nodes, queued)
        val progressTarget = progressTargetNodeId(task, queued)
        val selected = effectiveSelection(safePhase, requestedTarget, other, progressTarget)
        val selectedNode = other.firstOrNull { it.nodeId == selected }
        val options = mutableListOf<TakeoverTargetOption>()
        options += TakeoverTargetOption(
            nodeId = SAME_NODE_ID,
            label = SAME_NODE_LABEL,
            online = null,
            lastSeen = MISSING,
            enabled = safePhase,
            isSameNode = true,
        )
        for (node in other) {
            options += TakeoverTargetOption(
                nodeId = node.nodeId,
                label = targetLabel(node),
                online = node.online,
                lastSeen = node.lastSeen.ifEmpty { MISSING },
                enabled = safePhase && node.online != false,
                isSameNode = false,
            )
        }
        val loadingHint = if (loading) " Loading project nodes…" else ""
        val infoText = if (safePhase) {
            if (selected.isNotEmpty()) {
                val targetNote = selectedNode?.let { node ->
                    " Target status: ${statusLabel(node.online)}; last seen ${node.lastSeen.ifEmpty { MISSING }}."
                } ?: " Target node $selected is not in the loaded project node list; refresh nodes (the coordinator validates availability)."
                "Cross-node takeover selected: source node ${source.ifEmpty { "unknown" }} exports the workspace as a bundle → " +
                    "coordinator relay → target node $selected imports it before starting the new run/thread." +
                    targetNote + loadingHint
            } else {
                val sourceLabel = source.ifEmpty { "unknown" }
                val extra = when {
                    loading -> loadingHint
                    error != null -> " Project nodes unavailable; only same-node is offered until Refresh nodes succeeds."
                    other.isEmpty() -> if (source.isNotEmpty()) {
                        " No other project nodes are available for cross-node takeover (current node: $source)."
                    } else {
                        " No project nodes are available for cross-node takeover."
                    }

                    else -> " ${other.size} other project node(s) available for cross-node takeover."
                }
                "Same-node takeover selected: node $sourceLabel forks the workspace via handoff (no bundle relay)." + extra
            }
        } else {
            val targetLabel = progressTarget.ifEmpty { MISSING }
            "Source node: ${source.ifEmpty { MISSING }} · target node: $targetLabel."
        }
        return TakeoverTargetPickerState(
            projectId = project,
            sourceNodeId = source,
            sourceNodeLabel = source.ifEmpty { "unknown" },
            options = options,
            otherNodes = other,
            selectedTargetNodeId = selected,
            selectedTargetNode = selectedNode,
            loading = loading,
            error = error,
            infoText = infoText,
            otherNodeCount = other.size,
            selectedIsCrossNode = selected.isNotEmpty(),
        )
    }

    fun bundleBytesLabel(bundleSize: String): String =
        if (bundleSize.isBlank() || bundleSize == MISSING) MISSING else "$bundleSize bytes"

    private fun bounded(value: String, max: Int): String {
        val clean = SafeText.stripControlCharacters(value, keepNewlines = false)
        return if (clean.length > max) clean.take(max - 1) + "…" else clean
    }
}
