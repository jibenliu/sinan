package com.agentconsistency.nodeclient.core.models

import com.agentconsistency.nodeclient.core.api.FlexibleNullableStringSerializer
import com.agentconsistency.nodeclient.core.api.FlexibleStringSerializer
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement

/** Task phases from `contracts/policy/v1/workflow.schema.json`. */
enum class TaskPhase(val wire: String, val displayName: String) {
    QUEUED("QUEUED", "Queued"),
    PREPARING("PREPARING", "Preparing"),
    RUNNING("RUNNING", "Running"),
    HOLDING("HOLDING", "Holding"),
    WAITING_DECISION("WAITING_DECISION", "Waiting decision"),
    CORRECTING("CORRECTING", "Correcting"),
    VERIFYING("VERIFYING", "Verifying"),
    AWAITING_ACCEPTANCE("AWAITING_ACCEPTANCE", "Awaiting acceptance"),
    DONE("DONE", "Done"),
    BLOCKED("BLOCKED", "Blocked"),
    STOPPING("STOPPING", "Stopping"),
    CANCELLED("CANCELLED", "Cancelled"),
    FAILED("FAILED", "Failed");

    /** Phases where a CORRECTION or FINAL approval may be pending/actionable. */
    val requiresApproval: Boolean get() = this == WAITING_DECISION || this == AWAITING_ACCEPTANCE

    companion object {
        fun fromWire(value: String): TaskPhase? = entries.firstOrNull { it.wire == value }
    }
}

enum class ApprovalKind(val wire: String) {
    CORRECTION("CORRECTION"),
    FINAL("FINAL");

    companion object {
        fun fromWire(value: String): ApprovalKind? = entries.firstOrNull { it.wire == value }
    }
}

@Serializable
data class TaskSummary(
    val taskId: String,
    val projectId: String = "",
    val creator: String = "",
    val clientTaskId: String = "",
    @Serializable(with = FlexibleStringSerializer::class) val goalVersion: String,
    val phase: String,
    @Serializable(with = FlexibleStringSerializer::class) val rev: String,
    @Serializable(with = FlexibleNullableStringSerializer::class) val currentRunId: String? = null,
    val createdAt: String? = null,
    val updatedAt: String? = null,
) {
    val phaseValue: TaskPhase? get() = TaskPhase.fromWire(phase)
}

@Serializable
data class TaskListPage(
    val items: List<TaskSummary> = emptyList(),
    val nextCursor: String = "",
    val hasMore: Boolean = false,
)

@Serializable
data class Approval(
    val approvalId: String,
    val taskId: String? = null,
    val runId: String? = null,
    val kind: String,
    val state: String,
    @Serializable(with = FlexibleStringSerializer::class) val approvalRev: String,
    @Serializable(with = FlexibleStringSerializer::class) val taskRev: String,
    val boundDigest: String = "",
    val expiresAt: String = "",
    val choices: List<String> = emptyList(),
    val remainingSeconds: Int? = null,
    val executable: Boolean? = null,
    val boundFacts: Map<String, JsonElement>? = null,
    val evidence: JsonElement? = null,
    val decisionRef: String? = null,
    val actor: String? = null,
    val choice: String? = null,
) {
    val kindValue: ApprovalKind? get() = ApprovalKind.fromWire(kind)
    val isPending: Boolean get() = state == "PENDING"
    val isExecutable: Boolean get() = isPending && executable == true
}

@Serializable
data class ControlReceipt(
    @Serializable(with = FlexibleNullableStringSerializer::class) val receiptSeq: String? = null,
    val status: String? = null,
    val nativeRef: String? = null,
    val observedAt: String? = null,
    val reason: String? = null,
)

/**
 * Latest control command projection on a task (P4 REQUEST_STOP / CANCEL_RUN /
 * REQUEST_REPLAN / STEER_RUN or approval-bound A3 CANCEL_RUN / REQUEST_REPLAN).
 *
 * For `STEER_RUN`, [instruction] is the trimmed steer instruction and
 * [createdAt] is the steer queue time; both are `null` for other kinds.
 */
@Serializable
data class ControlCommand(
    val commandId: String,
    val kind: String,
    val status: String,
    @Serializable(with = FlexibleNullableStringSerializer::class) val runId: String? = null,
    @Serializable(with = FlexibleNullableStringSerializer::class) val epoch: String? = null,
    val expectedPhase: String? = null,
    val instruction: String? = null,
    val targetNodeId: String? = null,
    val claimedBy: String? = null,
    val nativeReceipt: ControlReceipt? = null,
    val createdAt: String? = null,
    val updatedAt: String? = null,
)

@Serializable
data class TaskDetail(
    val taskId: String,
    val projectId: String = "",
    val creator: String = "",
    val clientTaskId: String = "",
    @Serializable(with = FlexibleStringSerializer::class) val goalVersion: String,
    val phase: String,
    @Serializable(with = FlexibleStringSerializer::class) val rev: String,
    @Serializable(with = FlexibleNullableStringSerializer::class) val currentRunId: String? = null,
    @Serializable(with = FlexibleNullableStringSerializer::class) val currentRunEpoch: String? = null,
    /** Q1 node owning `currentRunId` (null without a current run); labels the same-node target. */
    @Serializable(with = FlexibleNullableStringSerializer::class) val currentRunNodeId: String? = null,
    val latestControlCommand: ControlCommand? = null,
    /** Q1 run handoff summary for the current run (advisory; parsed defensively by HandoffParser). */
    val latestHandoff: JsonElement? = null,
    /** Optional Q1 takeover status record (cross-node, parsed by TakeoverRecordParser). */
    val latestTakeover: JsonElement? = null,
    val goal: Goal? = null,
    val approvals: List<Approval> = emptyList(),
    /**
     * Optional task execution metadata (Q1 additive fields). Absent/null for
     * legacy tasks created before the fields existed.
     */
    val deliveryType: String? = null,
    val workspaceMode: String? = null,
    val developmentSession: String? = null,
    /** Q1 output report is optional and parsed separately from the task itself. */
    val outputReceipt: JsonElement? = null,
    /** Q1 project-apply state; parsed defensively by OutputApplyPresentation. */
    val outputApply: JsonElement? = null,
    /** Newest RETRY_OUTPUT_APPLY command projection for the task. */
    val latestOutputApplyRetry: JsonElement? = null,
) {
    val phaseValue: TaskPhase? get() = TaskPhase.fromWire(phase)

    /** Explicit delivery type, or the legacy default `code` when absent. */
    val effectiveDeliveryType: String
        get() = deliveryType?.trim()?.takeIf { it.isNotEmpty() } ?: "code"

    /** Explicit workspace mode, or the legacy default `auto` when absent. */
    val effectiveWorkspaceMode: String
        get() = workspaceMode?.trim()?.takeIf { it.isNotEmpty() } ?: "auto"
}

/**
 * Task list row enriched with pending approvals from task detail.
 *
 * `pendingApprovals == null` means the detail lookup failed (mirrors the web
 * client's "approvals unavailable" state); `[]` means the phase cannot have
 * pending approvals or the detail reported none.
 */
data class TaskListItem(
    val summary: TaskSummary,
    val phase: String = summary.phase,
    val rev: String = summary.rev,
    val pendingApprovals: List<Approval>? = null,
    val approvalsUnavailableReason: String? = null,
) {
    val taskId: String get() = summary.taskId

    val pendingApprovalCount: Int? get() = pendingApprovals?.size

    val pendingApprovalKinds: List<String>
        get() {
            val pending = pendingApprovals ?: return emptyList()
            val seen = mutableSetOf<String>()
            val kinds = mutableListOf<String>()
            for (approval in pending) {
                if (seen.add(approval.kind)) kinds += approval.kind
            }
            return kinds
        }

    val hasActionableApproval: Boolean
        get() = pendingApprovals?.any { it.isExecutable } == true
}

@Serializable
data class TaskApprovalPolicyRequest(
    val makerChecker: Boolean,
    val requiredApprovals: Int? = null,
)

@Serializable
data class TaskCreateRequest(
    val clientTaskId: String,
    val projectId: String,
    val nodeId: String,
    val harness: String,
    val mode: String,
    val capabilityRef: String,
    val sopRef: String,
    val goal: Goal,
    /** Optional execution fields: omitted (`null`) for legacy/default requests. */
    val deliveryType: String? = null,
    val workspaceMode: String? = null,
    val developmentSession: String? = null,
    val approvalPolicy: TaskApprovalPolicyRequest? = null,
)

@Serializable
data class TaskAccepted(
    val taskId: String,
    @Serializable(with = FlexibleStringSerializer::class) val goalVersion: String,
    @Serializable(with = FlexibleStringSerializer::class) val taskRev: String,
    val phase: String,
    val commandId: String,
    /** Present when the coordinator resolved/assigned a development session. */
    val developmentSession: String? = null,
)

@Serializable
data class ApprovalDecisionRequest(
    val choice: String,
    val expectedTaskRev: String,
    val expectedApprovalRev: String,
    val boundDigest: String,
    val reason: String? = null,
)

@Serializable
data class ApprovalDecisionResponse(
    val decisionId: String,
    @Serializable(with = FlexibleStringSerializer::class) val taskRev: String,
    val taskPhase: String? = null,
    val approvalId: String? = null,
    @Serializable(with = FlexibleNullableStringSerializer::class) val approvalRev: String? = null,
    val approvalState: String? = null,
    val choice: String? = null,
    val commandId: String? = null,
    val taskId: String? = null,
)

/**
 * P4 request: REQUEST_STOP, CANCEL_RUN, REQUEST_REPLAN and STEER_RUN are
 * accepted. [instruction] is required only for STEER_RUN and is omitted from
 * the wire JSON for other kinds (`explicitNulls = false`).
 */
@Serializable
data class TaskCommandRequest(
    val expectedTaskRev: String,
    val runId: String,
    val epoch: String,
    val kind: String,
    val reason: String,
    val instruction: String? = null,
)

/**
 * 202 response for a queued task command. `status` is normally `PENDING`;
 * support is confirmed only by a later node receipt and task refresh.
 */
@Serializable
data class TaskCommandAccepted(
    val taskId: String? = null,
    val commandId: String,
    val kind: String? = null,
    val status: String = "PENDING",
    val phase: String? = null,
    @Serializable(with = FlexibleNullableStringSerializer::class) val taskRev: String? = null,
)
