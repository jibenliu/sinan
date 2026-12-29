package com.agentconsistency.nodeclient.core.models

import com.agentconsistency.nodeclient.core.api.FlexibleStringSerializer
import com.agentconsistency.nodeclient.core.logic.MutationFailure
import com.agentconsistency.nodeclient.core.logic.PresentationTone
import kotlinx.serialization.Serializable

/**
 * P6 run takeover request (F25).
 *
 * Same-node: `{expectedTaskRev, runId, epoch, reason}` with `targetNodeId`
 * omitted. Cross-node: the same body plus `targetNodeId` (a non-empty target
 * different from the current run's node). Unknown fields are rejected by the
 * coordinator.
 */
@Serializable
data class TakeoverRequest(
    val expectedTaskRev: String,
    val runId: String,
    val epoch: String,
    val reason: String,
    val targetNodeId: String? = null,
)

/**
 * 202 response for a queued takeover. `phase` is always `QUEUED`; the
 * takeover is not complete until the node(s) finish the takeover (same-node:
 * the node claims the new `START_RUN`; cross-node: export → bundle upload →
 * target claim). Cross-node 202 additionally carries `takeoverId` and
 * `state: "EXPORT_PENDING"` (`commandId` is the `EXPORT_WORKSPACE` command);
 * same-node responses omit both fields.
 */
@Serializable
data class TakeoverAccepted(
    val taskId: String? = null,
    val fromRunId: String = "",
    val targetNodeId: String = "",
    val commandId: String = "",
    val phase: String = "QUEUED",
    @Serializable(with = FlexibleStringSerializer::class) val taskRev: String = "",
    @Serializable(with = FlexibleStringSerializer::class) val goalVersion: String = "",
    val reason: String = "",
    val takeoverId: String? = null,
    val state: String? = null,
)

/** Server-confirmed queued takeover outcome (HTTP 202 means queued, never complete). */
data class TakeoverOutcome(
    val taskId: String,
    val fromRunId: String,
    val targetNodeId: String,
    val commandId: String,
    val phase: String,
    val taskRev: String,
    val goalVersion: String,
    val reason: String,
    val tone: PresentationTone,
    val title: String,
    val message: String,
    /** True for cross-node bundle relay; false/absent for same-node fork. */
    val crossNode: Boolean = false,
    /** Cross-node takeover id (`takeover-*`); export command id is `commandId`. */
    val takeoverId: String? = null,
    /** Cross-node progress state right after 202 (EXPORT_PENDING). */
    val state: String? = null,
    /** Node that owns the closed prior run (source of the workspace bundle). */
    val sourceNodeId: String? = null,
    /** Same as `commandId` for cross-node (EXPORT_WORKSPACE); null for same-node. */
    val exportCommandId: String? = null,
)

/** Result of a takeover attempt: queued success with refreshed snapshot, or a typed failure. */
sealed interface TakeoverResult {
    data class Success(val outcome: TakeoverOutcome, val refreshedTask: TaskDetail?) : TakeoverResult
    data class Failure(val failure: MutationFailure, val refreshedTask: TaskDetail? = null) : TakeoverResult
}

/**
 * Optional Q1 `latestTakeover` record (cross-node `takeover_requests`
 * projection; `null` for same-node/no takeover). The Android client decodes it
 * permissively and renders it read-only as takeover progress; bundle bytes and
 * archives are never read or displayed.
 */
data class TakeoverRecord(
    val takeoverId: String,
    val taskId: String,
    val state: String,
    val fromRunId: String,
    val fromEpoch: String,
    val fromGoalVersion: String,
    val sourceNodeId: String,
    val targetNodeId: String,
    val exportCommandId: String,
    val startCommandId: String,
    val toRunId: String,
    val bundleDigest: String,
    val bundleSize: String,
    val error: String,
    val reason: String,
    val createdAt: String,
    val updatedAt: String,
    val warnings: List<String>,
)

sealed interface TakeoverRecordState {
    data object Absent : TakeoverRecordState
    data class Malformed(val reason: String) : TakeoverRecordState
    data class Available(val record: TakeoverRecord) : TakeoverRecordState
}

data class TakeoverRecordRow(
    val label: String,
    val value: String,
)

data class TakeoverRecordBadge(
    val text: String,
    val tone: PresentationTone,
)

/** One selectable target row in the Run takeover picker. */
data class TakeoverTargetOption(
    /** Empty string for the default same-node option. */
    val nodeId: String,
    val label: String,
    /** Coordinator online flag (null = unknown/absent, selectable best-effort). */
    val online: Boolean?,
    val lastSeen: String,
    val enabled: Boolean,
    val isSameNode: Boolean,
)

/** Pure picker/gating view for the cross-node target selection section. */
data class TakeoverTargetPickerState(
    val projectId: String,
    val sourceNodeId: String,
    val sourceNodeLabel: String,
    val options: List<TakeoverTargetOption>,
    val otherNodes: List<NodeInfo>,
    val selectedTargetNodeId: String,
    val selectedTargetNode: NodeInfo?,
    val loading: Boolean,
    val error: String?,
    val infoText: String,
    val otherNodeCount: Int,
    val selectedIsCrossNode: Boolean,
)
