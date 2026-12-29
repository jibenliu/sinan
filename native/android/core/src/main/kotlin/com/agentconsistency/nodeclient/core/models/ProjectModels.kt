package com.agentconsistency.nodeclient.core.models

import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement

/**
 * One accessible project from `GET /api/v1/projects` (operation PR1,
 * `Project` schema).
 *
 * The coordinator already filters the list for the caller's identity/claims;
 * it only returns bounded display metadata (never Host filesystem paths).
 * Optional fields are nullable/defaulted so older or partial deployments
 * still decode. [displayLabel] falls back to `projectId` when a display name
 * is absent or blank.
 */
@Serializable
data class ProjectSummary(
    val projectId: String = "",
    val displayName: String = "",
    val kind: String = "unknown",
    val registered: Boolean = false,
    val sourceLabel: String = "",
    val hostId: String = "",
    val hostLabel: String = "",
    val workerNodeId: String? = null,
    val workerOnline: Boolean? = null,
    val gitRemoteIdentity: String? = null,
    val profileSummary: Map<String, JsonElement> = emptyMap(),
    val nodeCount: Int = 0,
    val onlineNodeCount: Int = 0,
    val createdAt: String? = null,
    val updatedAt: String? = null,
) {
    /** Human-readable label; falls back to the project id when `displayName` is blank. */
    val displayLabel: String
        get() = displayName.trim().ifEmpty { projectId.trim() }

    /** False only for legacy node projects without a Host registration. */
    val isLegacy: Boolean get() = !registered

    /** Bounded host label (never a Host path); falls back to the opaque host id. */
    val hostDisplayLabel: String
        get() = hostLabel.trim().ifEmpty { hostId.trim() }

    val kindLabel: String
        get() = when (kind.trim().lowercase()) {
            "git" -> "git"
            "folder" -> "folder"
            else -> "unknown"
        }
}

@Serializable
data class ProjectListResponse(
    val projects: List<ProjectSummary> = emptyList(),
)
