package com.agentconsistency.nodeclient.core.logic

import com.agentconsistency.nodeclient.core.models.Approval
import com.agentconsistency.nodeclient.core.models.ApprovalPreview
import com.agentconsistency.nodeclient.core.models.PreviewBadge
import com.agentconsistency.nodeclient.core.models.WorkspacePreviewFile
import com.agentconsistency.nodeclient.core.models.WorkspacePreviewView
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.doubleOrNull
import kotlin.math.floor

/** A summary row rendered by the approval workspace-preview card. */
data class PreviewSummaryRow(
    val label: String,
    val value: String,
)

/**
 * Bounded, read-only presentation of `approval.boundFacts.preview` (A1/A2),
 * mirroring the web client's normalization:
 *
 * - unknown fields and unknown file fields are ignored (never copied);
 * - files are bounded to [PreviewLimits.MAX_FILES], field lengths bounded,
 *   diff excerpts bounded per file and across the whole preview;
 * - invalid/malformed fields are rendered best-effort with explicit notices;
 * - `preview` is advisory UI/audit data only. It never changes approval
 *   gating, decision requests or A4 authorization.
 */
object WorkspacePreviewParser {
    const val ADVISORY_NOTE =
        "Advisory only: this workspace preview is UI/audit information, not execution proof or approval. " +
            "A4 revalidates the workspace and approval boundDigest before applying; preview content may be " +
            "truncated or redacted by the node. Decision buttons remain gated by approval state and executability."

    const val ABSENT_MESSAGE =
        "No preview available. The approval does not include a workspace preview; decisions and authorization are unchanged."

    fun malformedMessage(reason: String): String =
        "Preview unavailable: malformed preview data ($reason) — No preview available. Decision buttons and authorization are unchanged."

    fun decode(approval: Approval): ApprovalPreview =
        parse(boundFacts = approval.boundFacts, requireDigest = approval.kind == "FINAL")

    /**
     * Decode the raw `preview` entry of an approval's boundFacts.
     *
     * [requireDigest] is true for FINAL approvals (the coordinator requires
     * `previewDigest` for E2-bound previews); A1 CORRECTION previews may omit
     * it, in which case the summary renders `—` without a warning.
     */
    fun parse(boundFacts: Map<String, JsonElement>?, requireDigest: Boolean): ApprovalPreview {
        val raw = boundFacts?.get("preview") ?: return ApprovalPreview.Absent
        if (raw is JsonNull) return ApprovalPreview.Absent
        if (raw !is JsonObject) return ApprovalPreview.Malformed("preview is not an object")
        val rawFilesElement = raw["files"]
        if (rawFilesElement !is JsonArray) {
            return ApprovalPreview.Malformed("preview.files is missing or not an array")
        }
        return ApprovalPreview.Available(normalize(raw, rawFilesElement, boundFacts, requireDigest))
    }

    private fun normalize(
        raw: JsonObject,
        rawFiles: JsonArray,
        boundFacts: Map<String, JsonElement>,
        requireDigest: Boolean,
    ): WorkspacePreviewView {
        val warnings = mutableListOf<String>()
        val schemaVersion = stringField(raw["schemaVersion"])?.let { SafeText.field(it, SafeText.PREVIEW_SCHEMA_MAX) }.orEmpty()
        val workspaceRev = stringField(raw["workspaceRev"])?.let { SafeText.field(it) }.orEmpty()
        val baselineDigest = stringField(raw["baselineDigest"])?.let { SafeText.field(it) }?.takeIf { it.isNotEmpty() }
        val generatedAt = stringField(raw["generatedAt"])?.let { SafeText.field(it) }.orEmpty()
        val previewDigest = stringField(raw["previewDigest"])?.let { SafeText.field(it) }.orEmpty()
        val nodeTruncated = boolField(raw["truncated"]) == true
        val redactions = redactionCount(raw["redactions"])
        val parsedFileCount = nonNegativeInt(raw["fileCount"])
        val fileCount = parsedFileCount ?: rawFiles.size

        if (schemaVersion.isNotEmpty() && schemaVersion != "1") {
            warnings += "Unsupported preview schemaVersion \"$schemaVersion\"; rendering best-effort."
        }
        if (workspaceRev.isEmpty()) warnings += "Preview workspaceRev is missing or not a string."
        if (previewDigest.isEmpty() && requireDigest) {
            warnings += "Preview previewDigest is missing or not a string."
        }
        if (generatedAt.isEmpty()) warnings += "Preview generatedAt is missing or not a string."
        if (parsedFileCount == null) {
            warnings += "Preview fileCount is missing or invalid; using the number of file entries."
        } else if (parsedFileCount != rawFiles.size) {
            warnings += "Preview fileCount $parsedFileCount differs from ${rawFiles.size} file entries."
        }

        val files = mutableListOf<WorkspacePreviewFile>()
        var malformedFiles = 0
        var fieldIssues = 0
        var diffCappedFiles = 0
        var diffBudgetOmitted = 0
        var totalDiffChars = 0
        val providedEntries = rawFiles.size
        for (entry in rawFiles.take(PreviewLimits.MAX_FILES)) {
            val parsed = parseFile(entry)
            if (parsed == null) {
                malformedFiles += 1
                continue
            }
            fieldIssues += parsed.issues
            var file = parsed.file
            if (file.diffTruncated) diffCappedFiles += 1
            if (file.diffText.isNotEmpty() && totalDiffChars + file.diffText.length > PreviewLimits.MAX_TOTAL_DIFF_CHARS) {
                file = file.copy(
                    diffText = "",
                    diffTruncated = true,
                    diffBudgetOmitted = true,
                )
                diffBudgetOmitted += 1
            } else {
                totalDiffChars += file.diffText.length
            }
            files += file
        }
        val filesCapped = providedEntries > PreviewLimits.MAX_FILES
        val effectiveTruncated = nodeTruncated || filesCapped || diffCappedFiles > 0 || diffBudgetOmitted > 0 ||
            files.any { it.truncated }

        if (malformedFiles > 0) {
            warnings += "$malformedFiles malformed file entr${if (malformedFiles == 1) "y was" else "ies were"} omitted."
        }
        if (fieldIssues > 0) {
            warnings += "$fieldIssues malformed file field(s) were rendered best-effort."
        }
        if (filesCapped) {
            warnings += "File list bounded to the first ${PreviewLimits.MAX_FILES} of $providedEntries entries."
        }
        if (diffCappedFiles > 0) {
            warnings += "Diff excerpt truncated for display in $diffCappedFiles file(s) " +
                "(limit ${PreviewLimits.MAX_DIFF_LINES} lines / ${PreviewLimits.MAX_DIFF_CHARS} characters)."
        }
        if (diffBudgetOmitted > 0) {
            warnings += "Diff display budget reached (${PreviewLimits.MAX_TOTAL_DIFF_CHARS} characters); " +
                "$diffBudgetOmitted diff excerpt(s) omitted."
        }
        if (nodeTruncated) {
            warnings += "Preview is marked truncated; file list or diff excerpts may be incomplete."
        }
        val boundWorkspaceRev = stringField(boundFacts["workspaceRev"]).orEmpty()
        if (workspaceRev.isNotEmpty() && boundWorkspaceRev.isNotEmpty() && workspaceRev != boundWorkspaceRev) {
            warnings += "Preview workspaceRev $workspaceRev differs from approval boundFacts.workspaceRev " +
                "$boundWorkspaceRev; A4 revalidation remains authoritative."
        }
        if (redactions > 0) {
            warnings += "$redactions credential-like value(s) were redacted in diff excerpts by the node."
        }
        val protectedCount = files.count { it.protected }
        val outsideCount = files.count { it.outsideAllow }
        if (protectedCount > 0 || outsideCount > 0) {
            warnings += "Preview flags: $protectedCount protected file(s), $outsideCount outsideAllow file(s). " +
                "These flags are advisory and do not grant permissions."
        }

        return WorkspacePreviewView(
            schemaVersion = schemaVersion,
            workspaceRev = workspaceRev,
            baselineDigest = baselineDigest,
            generatedAt = generatedAt,
            previewDigest = previewDigest,
            fileCount = fileCount,
            files = files,
            additions = files.sumOf { it.additions },
            deletions = files.sumOf { it.deletions },
            truncated = effectiveTruncated,
            nodeTruncated = nodeTruncated,
            filesCapped = filesCapped,
            providedFileEntries = providedEntries,
            diffCappedFiles = diffCappedFiles,
            diffBudgetOmittedFiles = diffBudgetOmitted,
            redactions = redactions,
            protectedCount = protectedCount,
            outsideAllowCount = outsideCount,
            malformedFileCount = malformedFiles,
            fieldIssueCount = fieldIssues,
            warnings = warnings,
        )
    }

    private data class ParsedFile(val file: WorkspacePreviewFile, val issues: Int)

    private fun parseFile(entry: JsonElement): ParsedFile? {
        val obj = entry as? JsonObject ?: return null
        var issues = 0
        val path = stringField(obj["path"])?.takeIf { it.isNotEmpty() }?.let { SafeText.field(it) }
            ?: run { issues += 1; "(missing path)" }
        val status = stringField(obj["status"])?.trim()?.takeIf { it.isNotEmpty() }?.let { SafeText.field(it, SafeText.PREVIEW_STATUS_MAX) }
            ?: run { issues += 1; "UNKNOWN" }
        val additions = nonNegativeInt(obj["additions"]) ?: run { issues += 1; 0 }
        val deletions = nonNegativeInt(obj["deletions"]) ?: run { issues += 1; 0 }
        val binary = boolField(obj["binary"]) == true
        val protected = boolField(obj["protected"]) == true
        val outsideAllow = boolField(obj["outsideAllow"]) == true
        val truncated = boolField(obj["truncated"]) == true
        val rawDiff: String = when (val diff = obj["diff"]) {
            null, is JsonNull -> ""
            is JsonPrimitive -> if (diff.isString) diff.content else run { issues += 1; "" }
            else -> run { issues += 1; "" }
        }
        val bounded = boundDiff(rawDiff)
        return ParsedFile(
            file = WorkspacePreviewFile(
                path = path,
                status = status,
                additions = additions,
                deletions = deletions,
                binary = binary,
                protected = protected,
                outsideAllow = outsideAllow,
                truncated = truncated,
                diffText = bounded.text,
                diffTruncated = bounded.truncated,
                diffBudgetOmitted = false,
            ),
            issues = issues,
        )
    }

    private data class BoundedDiff(val text: String, val truncated: Boolean)

    /**
     * Bound a diff excerpt before rendering: hard-slice the raw string first
     * (so a hostile/huge payload cannot freeze the UI), strip disallowed
     * control characters (newlines/tabs retained), then cap lines and chars.
     */
    private fun boundDiff(source: String): BoundedDiff {
        if (source.isEmpty()) return BoundedDiff("", false)
        var working = source
        var truncated = false
        if (working.length > PreviewLimits.HARD_DIFF_SLICE) {
            working = working.take(PreviewLimits.HARD_DIFF_SLICE)
            truncated = true
        }
        // Normalize CRLF/CR line endings first (the web client splits on all three),
        // then strip remaining disallowed control characters while keeping newlines/tabs.
        working = working.replace("\r\n", "\n").replace('\r', '\n')
        working = SafeText.stripControlCharacters(working, keepNewlines = true)
        val lines = working.split("\n")
        var shown = lines.take(PreviewLimits.MAX_DIFF_LINES).joinToString("\n")
        if (lines.size > PreviewLimits.MAX_DIFF_LINES) truncated = true
        if (shown.length > PreviewLimits.MAX_DIFF_CHARS) {
            shown = shown.take(PreviewLimits.MAX_DIFF_CHARS)
            truncated = true
        }
        return BoundedDiff(shown, truncated)
    }

    // MARK: - Render helpers (pure; unit-tested)

    fun summaryRows(preview: WorkspacePreviewView): List<PreviewSummaryRow> {
        val rows = mutableListOf(
            PreviewSummaryRow("workspaceRev", preview.workspaceRev.ifBlank { "—" }),
            PreviewSummaryRow("previewDigest", preview.previewDigest.ifBlank { "—" }),
            PreviewSummaryRow("generatedAt", preview.generatedAt.ifBlank { "—" }),
            PreviewSummaryRow("fileCount", preview.fileCountText),
            PreviewSummaryRow("additions", preview.additions.toString()),
            PreviewSummaryRow("deletions", preview.deletions.toString()),
            PreviewSummaryRow("truncated", if (preview.truncated) "true" else "false"),
            PreviewSummaryRow("redactions", preview.redactions.toString()),
        )
        preview.baselineDigest?.takeIf { it.isNotBlank() }?.let { rows += PreviewSummaryRow("baselineDigest", it) }
        preview.schemaVersion.takeIf { it.isNotBlank() }?.let { rows += PreviewSummaryRow("schemaVersion", it) }
        return rows
    }

    fun badges(preview: WorkspacePreviewView): List<PreviewBadge> {
        val badges = mutableListOf<PreviewBadge>()
        if (preview.schemaVersion.isNotBlank()) {
            badges += PreviewBadge("schema v${preview.schemaVersion}", PresentationTone.NEUTRAL)
        }
        if (preview.truncated) badges += PreviewBadge("truncated", PresentationTone.PENDING)
        if (preview.redactions > 0) badges += PreviewBadge("redactions: ${preview.redactions}", PresentationTone.PENDING)
        if (preview.warningFileCount > 0) {
            badges += PreviewBadge("${preview.warningFileCount} warning file(s)", PresentationTone.WARNING)
        }
        return badges
    }

    /** Note shown instead of a diff excerpt for binary/empty/omitted files. */
    fun fileHint(file: WorkspacePreviewFile): String? = when {
        file.binary -> "Binary file — no diff excerpt displayed."
        file.hasDiff -> null
        file.diffBudgetOmitted -> "Diff excerpt omitted: preview display budget reached."
        file.truncated -> "No diff excerpt available (truncated by the node)."
        else -> "No diff excerpt available for this file."
    }

    /** Note shown under a displayed diff excerpt when it was bounded/truncated. */
    fun fileDetailNote(file: WorkspacePreviewFile): String? = when {
        file.binary -> null
        !file.hasDiff -> null
        file.diffTruncated ->
            "Diff excerpt truncated for display at ${PreviewLimits.MAX_DIFF_LINES} lines / ${PreviewLimits.MAX_DIFF_CHARS} characters."

        file.truncated -> "The node marked this diff excerpt as truncated."
        else -> null
    }

    // MARK: - Defensive scalar parsing

    private fun stringField(element: JsonElement?): String? {
        val primitive = element as? JsonPrimitive ?: return null
        if (!primitive.isString) return null
        return primitive.content
    }

    private fun boolField(element: JsonElement?): Boolean? {
        val primitive = element as? JsonPrimitive ?: return null
        if (primitive.isString) return null
        return primitive.booleanOrNull
    }

    private fun nonNegativeInt(element: JsonElement?): Int? {
        val primitive = element as? JsonPrimitive ?: return null
        if (primitive.isString) return null
        val value = primitive.doubleOrNull ?: return null
        if (!value.isFinite() || value < 0 || value > Int.MAX_VALUE || value != floor(value)) return null
        return value.toInt()
    }

    /**
     * Redaction metadata may be a non-negative count (preferred), a numeric
     * string, a bounded list of labels, or an object with `count`/`patterns`.
     * Only the count is retained; label/secret values never enter the model.
     */
    private fun redactionCount(element: JsonElement?): Int {
        return when (element) {
            null, is JsonNull -> 0
            is JsonArray -> element.size
            is JsonObject -> {
                nonNegativeInt(element["count"])
                    ?: (element["patterns"] as? JsonArray)?.size
                    ?: element.size
            }

            is JsonPrimitive -> {
                val value = if (element.isString) {
                    element.content.trim().toDoubleOrNull()
                } else {
                    element.doubleOrNull
                }
                if (value != null && value.isFinite() && value >= 0) floor(value).toInt().coerceAtMost(Int.MAX_VALUE) else 0
            }
        }
    }
}

/** Display caps for the workspace preview (defensive client-side bounds). */
object PreviewLimits {
    const val MAX_FILES = 24
    const val MAX_DIFF_LINES = 60
    const val MAX_DIFF_CHARS = 12_000
    const val MAX_TOTAL_DIFF_CHARS = 48_000
    const val HARD_DIFF_SLICE = MAX_DIFF_CHARS * 2
}

/** Pure status/card helpers shared by preview tests and UI. */
object ApprovalPreviewText {
    fun summaryRowLabel(label: String): String = when (label) {
        "workspaceRev" -> "Workspace rev"
        "previewDigest" -> "Preview digest"
        "generatedAt" -> "Generated at"
        "fileCount" -> "File count"
        "additions" -> "Additions"
        "deletions" -> "Deletions"
        "truncated" -> "Truncated"
        "redactions" -> "Redactions"
        "baselineDigest" -> "Baseline digest"
        "schemaVersion" -> "Schema version"
        else -> label
    }

    fun statusLabel(status: String): String = when (status) {
        "ADDED" -> "Added"
        "MODIFIED" -> "Modified"
        "DELETED" -> "Deleted"
        "RENAMED" -> "Renamed"
        else -> status
    }

    fun statusTone(status: String): PresentationTone = when (status) {
        "ADDED" -> PresentationTone.SUCCESS
        "DELETED" -> PresentationTone.WARNING
        "MODIFIED" -> PresentationTone.PENDING
        "RENAMED" -> PresentationTone.INFO
        else -> PresentationTone.NEUTRAL
    }

    fun fileBadges(file: WorkspacePreviewFile): List<PreviewBadge> {
        val badges = mutableListOf(
            PreviewBadge(statusLabel(file.status), statusTone(file.status)),
            PreviewBadge("+${file.additions}", PresentationTone.NEUTRAL),
            PreviewBadge("-${file.deletions}", PresentationTone.NEUTRAL),
        )
        if (file.binary) badges += PreviewBadge("binary", PresentationTone.NEUTRAL)
        if (file.protected) badges += PreviewBadge("protected", PresentationTone.WARNING)
        if (file.outsideAllow) badges += PreviewBadge("outsideAllow", PresentationTone.WARNING)
        if (file.displayTruncated) badges += PreviewBadge("truncated", PresentationTone.PENDING)
        return badges
    }
}
