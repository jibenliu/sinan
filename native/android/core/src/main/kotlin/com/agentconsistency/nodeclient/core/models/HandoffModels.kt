package com.agentconsistency.nodeclient.core.models

import com.agentconsistency.nodeclient.core.logic.PresentationTone

/**
 * Summary-only, bounded view of Q1 `latestHandoff` (the coordinator-built
 * run-to-run handoff for the current run).
 *
 * Handoffs are advisory prior-run context only: they carry refs, digests,
 * counts, states and choices — never workspace contents, diffs, prompts, raw
 * manifests, assertion actual/expected values, approval boundFacts or secrets.
 * The Android parser re-applies display bounds and drops unknown fields.
 */
data class HandoffAssertions(
    val total: Int,
    val pass: Int,
    val fail: Int,
    val unknown: Int,
    val missing: Int,
    val missingAssertionIds: List<String>,
)

data class HandoffApproval(
    val approvalId: String,
    val kind: String,
    val state: String,
    val choice: String,
    val decisionRef: String,
    val approvalRev: String,
    val createdAt: String,
    val updatedAt: String,
)

data class HandoffManifests(
    val count: Int,
    val digests: List<String>,
    val truncated: Boolean,
)

data class HandoffInstructionRefs(
    val prior: String,
    val new: String,
)

data class RunHandoffView(
    val handoffId: String,
    val taskId: String,
    val fromRunId: String,
    val fromEpoch: String,
    val fromGoalVersion: String,
    val toRunId: String,
    val toEpoch: String,
    val toGoalVersion: String,
    val priorWorkspaceRev: String,
    val priorBundleId: String,
    val priorBundleRef: String,
    val priorArtifactRef: String,
    val priorBundleEligible: String,
    val priorBundleDigest: String,
    val assertions: HandoffAssertions,
    val priorApprovals: List<HandoffApproval>,
    val priorApprovalCount: Int,
    val manifests: HandoffManifests,
    val instructionRefs: HandoffInstructionRefs,
    val unresolvedEffects: List<String>,
    val handoffDigest: String,
    val createdAt: String,
    val truncated: Boolean,
    val warnings: List<String>,
) {
    val approvalCount: Int get() = priorApprovals.size
    val manifestCount: Int get() = manifests.count
    val manifestDigests: List<String> get() = manifests.digests
    val unresolvedEffectCount: Int get() = unresolvedEffects.size
}

/** Decoded Q1 `latestHandoff` state for the Run handoff card. */
sealed interface HandoffState {
    /** No handoff is attached (first run, pre-claim QUEUED after P3/takeover, or absent). */
    data object Absent : HandoffState

    /** `latestHandoff` was present but not a usable object; controls are unaffected. */
    data class Malformed(val reason: String) : HandoffState

    /** A bounded, summary-only handoff is available for advisory display. */
    data class Available(val handoff: RunHandoffView) : HandoffState
}

/** Summary row rendered by the Run handoff card. */
data class HandoffSummaryRow(
    val label: String,
    val value: String,
)

/** Badge rendered by the Run handoff card. */
data class HandoffBadge(
    val text: String,
    val tone: PresentationTone,
)
