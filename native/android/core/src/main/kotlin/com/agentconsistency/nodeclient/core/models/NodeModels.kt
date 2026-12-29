package com.agentconsistency.nodeclient.core.models

import kotlinx.serialization.Serializable

@Serializable
data class HealthResponse(
    val status: String = "",
) {
    val isHealthy: Boolean get() = status.trim().lowercase() == "ok"
}

@Serializable
data class NodeEnvironmentInfo(
    val harness: String? = null,
    val deviceVersion: String? = null,
)

/** Node entry from `GET /api/v1/projects/{projectId}/nodes` (`NodeView`). */
@Serializable
data class NodeInfo(
    val nodeId: String,
    val capabilityRef: String = "",
    val lastSeen: String = "",
    /** Coordinator-computed online flag (null when absent/unknown; best-effort in the picker). */
    val online: Boolean? = null,
    val availableActions: List<String> = emptyList(),
    val environment: NodeEnvironmentInfo? = null,
) {
    val reportedHarness: String?
        get() = environment?.harness?.trim()?.takeIf { it.isNotEmpty() }
}

@Serializable
data class NodeDirectoryPage(
    val nodes: List<NodeInfo> = emptyList(),
)
