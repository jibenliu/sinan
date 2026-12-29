package com.agentconsistency.nodeclient.core.models

/**
 * Bounded, summary-only view of `approval.boundFacts.preview` (A1/A2).
 *
 * The coordinator validates and bounds the raw WorkspacePreview; the native
 * client re-applies display bounds defensively (files, diff excerpts, total
 * diff budget, field lengths) and keeps only the known advisory fields. Raw
 * evidence contents, credentials, cookies and unknown keys are never copied
 * into these models.
 */
data class WorkspacePreviewFile(
    val path: String,
    val status: String,
    val additions: Int,
    val deletions: Int,
    val binary: Boolean,
    val protected: Boolean,
    val outsideAllow: Boolean,
    val truncated: Boolean,
    val diffText: String,
    val diffTruncated: Boolean,
    val diffBudgetOmitted: Boolean,
) {
    /** Protected/outsideAllow flags are advisory warnings, never permission decisions. */
    val isWarningFile: Boolean get() = protected || outsideAllow

    val hasDiff: Boolean get() = diffText.isNotEmpty()

    val displayTruncated: Boolean get() = truncated || diffTruncated
}

/**
 * Normalized workspace preview for display. `files` and diffs are already
 * bounded; `warnings` explains any downgrade (truncation, malformed entries,
 * redactions, advisory flags, workspaceRev mismatch).
 */
data class WorkspacePreviewView(
    val schemaVersion: String,
    val workspaceRev: String,
    val baselineDigest: String?,
    val generatedAt: String,
    val previewDigest: String,
    /** Raw `fileCount` from the preview (may exceed the displayed rows). */
    val fileCount: Int,
    val files: List<WorkspacePreviewFile>,
    /** Sum of additions/deletions across displayed files only. */
    val additions: Int,
    val deletions: Int,
    /** Effective display truncation: node truncated, file cap, diff cap or diff budget omission. */
    val truncated: Boolean,
    /** Raw `preview.truncated` flag as sent by the node. */
    val nodeTruncated: Boolean,
    val filesCapped: Boolean,
    val providedFileEntries: Int,
    val diffCappedFiles: Int,
    val diffBudgetOmittedFiles: Int,
    val redactions: Int,
    val protectedCount: Int,
    val outsideAllowCount: Int,
    val malformedFileCount: Int,
    val fieldIssueCount: Int,
    val warnings: List<String>,
) {
    val displayedFileCount: Int get() = files.size

    val warningFileCount: Int get() = files.count { it.isWarningFile }

    val fileCountText: String
        get() = if (fileCount == files.size) fileCount.toString() else "$fileCount (showing ${files.size})"
}

/** Decoded `boundFacts.preview` state for an approval card. */
sealed interface ApprovalPreview {
    /** No preview was bound (absent or null). */
    data object Absent : ApprovalPreview

    /** The bound preview was not a usable WorkspacePreview object; decisions are unaffected. */
    data class Malformed(val reason: String) : ApprovalPreview

    /** A bounded preview is available for advisory display. */
    data class Available(val preview: WorkspacePreviewView) : ApprovalPreview
}

/**
 * Badge model for the preview card (schema, truncation, redactions, warning
 * files). Tones reuse [com.agentconsistency.nodeclient.core.logic.PresentationTone].
 */
data class PreviewBadge(
    val text: String,
    val tone: com.agentconsistency.nodeclient.core.logic.PresentationTone,
)
