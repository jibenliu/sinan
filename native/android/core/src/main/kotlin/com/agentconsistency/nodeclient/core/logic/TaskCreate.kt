package com.agentconsistency.nodeclient.core.logic

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.config.ClientConfiguration
import com.agentconsistency.nodeclient.core.config.ClientTaskId
import com.agentconsistency.nodeclient.core.models.Goal
import com.agentconsistency.nodeclient.core.models.GoalParseException
import com.agentconsistency.nodeclient.core.models.GoalText
import com.agentconsistency.nodeclient.core.models.NodeInfo
import com.agentconsistency.nodeclient.core.models.TaskAccepted
import com.agentconsistency.nodeclient.core.models.TaskApprovalPolicyRequest
import com.agentconsistency.nodeclient.core.models.TaskCreateRequest

/**
 * Form state for creating a task (P2). Kept as plain values so validation and
 * request building are testable without Compose/Android.
 *
 * Execution/approval defaults preserve legacy behavior: `code` delivery,
 * `auto` workspace mode, no development session and maker-checker off with
 * `requiredApprovals = 1`. Legacy requests therefore omit all new optional
 * wire fields.
 */
data class TaskCreateDraft(
    val clientTaskId: String = ClientTaskId.make(),
    val projectId: String = ClientConfiguration.Defaults.projectID,
    val nodeId: String = ClientConfiguration.Defaults.defaultNodeID,
    /** Empty until the user explicitly selects `codex` or `claude`; no default harness. */
    val harness: String = "",
    val mode: String = ClientConfiguration.Defaults.defaultMode,
    val capabilityRef: String = ClientConfiguration.Defaults.defaultCapabilityRef,
    val sopRef: String = ClientConfiguration.Defaults.defaultSOPRef,
    val goalText: String = GoalText.prettyJson(GoalText.sample()),
    /** Execution intent: `code` (default/legacy) or `analysis`. */
    val deliveryType: String = DEFAULT_DELIVERY_TYPE,
    /** Workspace request: `auto` (default/legacy), `isolated_copy` or `git_worktree`. */
    val workspaceMode: String = DEFAULT_WORKSPACE_MODE,
    /** Optional development session id; blank means none and is omitted on the wire. */
    val developmentSession: String = "",
    /** Maker-checker approval policy toggle; off preserves legacy behavior. */
    val makerChecker: Boolean = false,
    /** Required approvals (1..5); meaningful only when [makerChecker] is true. */
    val requiredApprovals: Int = 1,
) {
    /** True only after the user explicitly selects Codex or Claude. */
    val isHarnessSelected: Boolean
        get() = harness.trim() in harnessOptions

    /**
     * Applies a node-directory selection without inferring a harness. A node's
     * reported harness is informational only; an explicit selection is kept and
     * the user must still choose Codex or Claude.
     */
    fun selectNode(node: NodeInfo): TaskCreateDraft = copy(
        nodeId = node.nodeId,
        capabilityRef = node.capabilityRef.ifEmpty { capabilityRef },
    )

    /**
     * Validation view of the approval policy. Keeps an out-of-range or
     * maker-checker-off quorum visible so [TaskCreatePlanner] can report it
     * instead of silently dropping it.
     */
    val approvalPolicyForValidation: TaskApprovalPolicyRequest?
        get() = if (makerChecker || requiredApprovals != 1) {
            TaskApprovalPolicyRequest(
                makerChecker = makerChecker,
                requiredApprovals = requiredApprovals,
            )
        } else {
            null
        }

    /** Wire approval policy: sent only when maker-checker is on. */
    val approvalPolicyRequest: TaskApprovalPolicyRequest?
        get() = if (makerChecker) {
            TaskApprovalPolicyRequest(
                makerChecker = true,
                requiredApprovals = requiredApprovals.takeIf { it > 1 },
            )
        } else {
            null
        }

    companion object {
        const val DEFAULT_DELIVERY_TYPE = "code"
        const val DEFAULT_WORKSPACE_MODE = "auto"
        val harnessOptions: List<String> = listOf("codex", "claude")
        val deliveryTypeOptions: List<String> = listOf("code", "analysis")
        val workspaceModeOptions: List<String> = listOf("auto", "isolated_copy", "git_worktree")
        val developmentSessionPattern: Regex = Regex("^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

        fun sample(
            projectId: String = ClientConfiguration.Defaults.projectID,
            nodeId: String = ClientConfiguration.Defaults.defaultNodeID,
            harness: String = "",
            capabilityRef: String = ClientConfiguration.Defaults.defaultCapabilityRef,
            deliveryType: String = DEFAULT_DELIVERY_TYPE,
            workspaceMode: String = DEFAULT_WORKSPACE_MODE,
            developmentSession: String = "",
            makerChecker: Boolean = false,
            requiredApprovals: Int = 1,
        ): TaskCreateDraft = TaskCreateDraft(
            projectId = projectId,
            nodeId = nodeId,
            harness = harness,
            capabilityRef = capabilityRef,
            deliveryType = deliveryType,
            workspaceMode = workspaceMode,
            developmentSession = developmentSession,
            makerChecker = makerChecker,
            requiredApprovals = requiredApprovals,
        )
    }
}

data class TaskCreatePreparation(
    val request: TaskCreateRequest,
    val idempotencyKey: String,
    val goal: Goal,
)

object TaskCreatePlanner {
    const val MISSING_HARNESS_MESSAGE: String =
        "Select a harness explicitly (codex or claude); no default harness is applied."
    const val INVALID_HARNESS_MESSAGE: String = "harness must be codex or claude."
    const val INVALID_DELIVERY_TYPE_MESSAGE: String = "deliveryType must be code or analysis."
    const val INVALID_WORKSPACE_MODE_MESSAGE: String =
        "workspaceMode must be auto, isolated_copy or git_worktree."
    const val INVALID_DEVELOPMENT_SESSION_MESSAGE: String =
        "developmentSession must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$."
    const val SESSION_REQUIRES_CODE_MESSAGE: String =
        "developmentSession requires a code delivery."
    const val SESSION_ISOLATED_COPY_MESSAGE: String =
        "developmentSession cannot be combined with isolated_copy."
    const val ANALYSIS_WORKTREE_MESSAGE: String =
        "Analysis delivery cannot use workspaceMode git_worktree; use auto or isolated_copy."
    const val APPROVAL_QUORUM_BOUNDS_MESSAGE: String =
        "approvalPolicy.requiredApprovals must be between 1 and 5."
    const val APPROVAL_QUORUM_REQUIRES_MAKER_CHECKER_MESSAGE: String =
        "approvalPolicy.requiredApprovals > 1 requires makerChecker=true."

    /**
     * Validate the optional execution/approval metadata shared by drafts and
     * wire requests. `null` means omitted (server default: `code`, `auto`, no
     * session, legacy approval policy); an explicit empty enum value is invalid.
     */
    fun validateExecutionMetadata(
        deliveryType: String?,
        workspaceMode: String?,
        developmentSession: String?,
        approvalPolicy: TaskApprovalPolicyRequest?,
    ): List<String> {
        val issues = mutableListOf<String>()
        val delivery = deliveryType?.trim()
        if (delivery != null && delivery !in TaskCreateDraft.deliveryTypeOptions) {
            issues += INVALID_DELIVERY_TYPE_MESSAGE
        }
        val workspace = workspaceMode?.trim()
        if (workspace != null && workspace !in TaskCreateDraft.workspaceModeOptions) {
            issues += INVALID_WORKSPACE_MODE_MESSAGE
        }
        val effectiveDelivery: String? = when {
            delivery == null -> TaskCreateDraft.DEFAULT_DELIVERY_TYPE
            delivery in TaskCreateDraft.deliveryTypeOptions -> delivery
            else -> null
        }
        val effectiveWorkspace: String? = when {
            workspace == null -> TaskCreateDraft.DEFAULT_WORKSPACE_MODE
            workspace in TaskCreateDraft.workspaceModeOptions -> workspace
            else -> null
        }
        if (developmentSession != null) {
            val session = developmentSession.trim()
            if (session.isEmpty() || !TaskCreateDraft.developmentSessionPattern.matches(session)) {
                issues += INVALID_DEVELOPMENT_SESSION_MESSAGE
            } else {
                if (effectiveDelivery == "analysis") issues += SESSION_REQUIRES_CODE_MESSAGE
                if (effectiveWorkspace == "isolated_copy") issues += SESSION_ISOLATED_COPY_MESSAGE
            }
        }
        if (effectiveDelivery == "analysis" && effectiveWorkspace == "git_worktree") {
            issues += ANALYSIS_WORKTREE_MESSAGE
        }
        if (approvalPolicy != null) {
            val required = approvalPolicy.requiredApprovals ?: 1
            if (required !in 1..5) {
                issues += APPROVAL_QUORUM_BOUNDS_MESSAGE
            } else if (required > 1 && !approvalPolicy.makerChecker) {
                issues += APPROVAL_QUORUM_REQUIRES_MAKER_CHECKER_MESSAGE
            }
        }
        return issues
    }

    /**
     * Deterministic idempotency key for P2: retrying the same clientTaskId with
     * the same payload replays the original response; using the same id with
     * a different payload returns `KEY_REUSED` (rotate the id after success).
     */
    fun idempotencyKey(clientTaskId: String): String =
        "androidclient-task:${clientTaskId.trim()}"

    /** All form-level issues, including goal JSON parse/validation messages. */
    fun validate(draft: TaskCreateDraft): List<String> {
        val issues = mutableListOf<String>()
        fun check(value: String, label: String) {
            val trimmed = value.trim()
            if (trimmed.isEmpty()) {
                issues += "$label must not be empty."
            } else if (trimmed.any { it.code < 0x20 || it.code == 0x7F }) {
                issues += "$label must not contain control characters."
            }
        }
        check(draft.clientTaskId, "clientTaskId")
        check(draft.projectId, "projectId")
        check(draft.nodeId, "nodeId")
        val harness = draft.harness.trim()
        if (harness.isEmpty()) {
            issues += MISSING_HARNESS_MESSAGE
        } else if (harness.any { it.code < 0x20 || it.code == 0x7F }) {
            issues += "harness must not contain control characters."
        } else if (harness !in TaskCreateDraft.harnessOptions) {
            issues += INVALID_HARNESS_MESSAGE
        }
        check(draft.mode, "mode")
        check(draft.capabilityRef, "capabilityRef")
        check(draft.sopRef, "sopRef")
        issues += validateExecutionMetadata(
            deliveryType = draft.deliveryType,
            workspaceMode = draft.workspaceMode,
            developmentSession = draft.developmentSession.trim().ifEmpty { null },
            approvalPolicy = draft.approvalPolicyForValidation,
        )

        if (draft.goalText.isBlank()) {
            issues += "Goal JSON must not be empty."
        } else {
            try {
                GoalText.parse(draft.goalText)
            } catch (error: GoalParseException) {
                when (error) {
                    is GoalParseException.Validation -> issues += error.issues
                    is GoalParseException.Empty -> issues += "Goal JSON must not be empty."
                    is GoalParseException.InvalidJson -> issues += error.message ?: "Goal JSON is invalid."
                }
            } catch (error: Exception) {
                issues += "Goal JSON is invalid: ${error.message ?: "unexpected error"}"
            }
        }
        return issues
    }

    /**
     * Build the validated P2 request + idempotency key. Throws
     * [GoalParseException] when the goal JSON is malformed so the form can
     * highlight the goal field, and [ClientError] for other invalid fields.
     */
    fun prepare(draft: TaskCreateDraft): TaskCreatePreparation {
        val goal = GoalText.parse(draft.goalText)

        val issues = mutableListOf<String>()
        fun trimmed(value: String, label: String): String? {
            val text = value.trim()
            if (text.isEmpty()) {
                issues += "$label must not be empty."
                return null
            }
            if (text.any { it.code < 0x20 || it.code == 0x7F }) {
                issues += "$label must not contain control characters."
                return null
            }
            return text
        }
        val clientTaskId = trimmed(draft.clientTaskId, "clientTaskId")
        val projectId = trimmed(draft.projectId, "projectId")
        val nodeId = trimmed(draft.nodeId, "nodeId")
        val rawHarness = draft.harness.trim()
        val harness: String? = when {
            rawHarness.isEmpty() -> {
                issues += MISSING_HARNESS_MESSAGE
                null
            }
            rawHarness.any { it.code < 0x20 || it.code == 0x7F } -> {
                issues += "harness must not contain control characters."
                null
            }
            rawHarness !in TaskCreateDraft.harnessOptions -> {
                issues += INVALID_HARNESS_MESSAGE
                null
            }
            else -> rawHarness
        }
        val mode = trimmed(draft.mode, "mode")
        val capabilityRef = trimmed(draft.capabilityRef, "capabilityRef")
        val sopRef = trimmed(draft.sopRef, "sopRef")
        val deliveryType = draft.deliveryType.trim()
        val workspaceMode = draft.workspaceMode.trim()
        val developmentSession = draft.developmentSession.trim().ifEmpty { null }
        issues += validateExecutionMetadata(
            deliveryType = deliveryType,
            workspaceMode = workspaceMode,
            developmentSession = developmentSession,
            approvalPolicy = draft.approvalPolicyForValidation,
        )
        if (issues.isNotEmpty() ||
            clientTaskId == null || projectId == null || nodeId == null || harness == null ||
            mode == null || capabilityRef == null || sopRef == null
        ) {
            throw ClientError.invalidRequest(issues.joinToString(" "))
        }

        val request = TaskCreateRequest(
            clientTaskId = clientTaskId,
            projectId = projectId,
            nodeId = nodeId,
            harness = harness,
            mode = mode,
            capabilityRef = capabilityRef,
            sopRef = sopRef,
            goal = goal,
            deliveryType = deliveryType.takeIf { it != TaskCreateDraft.DEFAULT_DELIVERY_TYPE },
            workspaceMode = workspaceMode.takeIf { it != TaskCreateDraft.DEFAULT_WORKSPACE_MODE },
            developmentSession = developmentSession,
            approvalPolicy = draft.approvalPolicyRequest,
        )
        return TaskCreatePreparation(
            request = request,
            idempotencyKey = idempotencyKey(clientTaskId),
            goal = goal,
        )
    }
}

data class TaskCreated(
    val accepted: TaskAccepted,
    val clientTaskId: String,
    val idempotencyKey: String,
)

/** Result of a P2 create attempt, surfaced to the create form. */
sealed interface CreateResult {
    data class Success(val created: TaskCreated) : CreateResult
    data class Failure(
        val message: String,
        val goalIssues: List<String> = emptyList(),
        val code: String? = null,
    ) : CreateResult
}
