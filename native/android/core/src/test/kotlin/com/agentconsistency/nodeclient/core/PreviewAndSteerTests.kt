package com.agentconsistency.nodeclient.core

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.api.JsonSupport
import com.agentconsistency.nodeclient.core.logic.ApprovalPlanner
import com.agentconsistency.nodeclient.core.logic.ApprovalPreviewText
import com.agentconsistency.nodeclient.core.logic.ControlKind
import com.agentconsistency.nodeclient.core.logic.ControlPlanner
import com.agentconsistency.nodeclient.core.logic.PresentationTone
import com.agentconsistency.nodeclient.core.logic.PreviewLimits
import com.agentconsistency.nodeclient.core.logic.SafeText
import com.agentconsistency.nodeclient.core.logic.SteerPlanner
import com.agentconsistency.nodeclient.core.logic.TaskPresentation
import com.agentconsistency.nodeclient.core.logic.TaskQueryService
import com.agentconsistency.nodeclient.core.logic.WorkspacePreviewParser
import com.agentconsistency.nodeclient.core.models.Approval
import com.agentconsistency.nodeclient.core.models.ApprovalPreview
import com.agentconsistency.nodeclient.core.models.ControlCommand
import com.agentconsistency.nodeclient.core.models.ControlReceipt
import com.agentconsistency.nodeclient.core.models.TaskCommandAccepted
import com.agentconsistency.nodeclient.core.models.TaskCommandRequest
import com.agentconsistency.nodeclient.core.models.TaskDetail
import com.agentconsistency.nodeclient.core.models.WorkspacePreviewView
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject
import java.net.URI
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

// MARK: - Shared fixtures

private const val PREVIEW_DIGEST = "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"

private fun previewApproval(
    preview: String? = workspacePreviewJson(previewDigest = PREVIEW_DIGEST),
    kind: String = "CORRECTION",
    workspaceRev: String = "W0",
    boundWorkspaceRev: String? = null,
    executable: Boolean = true,
    state: String = "PENDING",
    extraFacts: Map<String, String> = emptyMap(),
    includePreviewKey: Boolean = true,
): Approval {
    val facts = linkedMapOf<String, JsonElement>(
        "taskId" to JsonPrimitive("task-1"),
        "runId" to JsonPrimitive("run-1"),
        "nodeId" to JsonPrimitive("N3"),
        "epoch" to JsonPrimitive("1"),
        "workspaceRev" to JsonPrimitive(boundWorkspaceRev ?: workspaceRev),
    )
    if (preview != null && includePreviewKey) facts["preview"] = Json.parseToJsonElement(preview) else if (preview == null && includePreviewKey) facts["preview"] = JsonNull
    for ((key, value) in extraFacts) facts[key] = JsonPrimitive(value)
    return Approval(
        approvalId = "appr-preview",
        taskId = "task-1",
        runId = "run-1",
        kind = kind,
        state = state,
        approvalRev = "2",
        taskRev = "5",
        boundDigest = "sha256:bound",
        expiresAt = "2026-12-23T09:30:00Z",
        choices = if (kind == "FINAL") listOf("ACCEPT", "RETURN") else listOf("CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"),
        remainingSeconds = 120,
        executable = executable,
        boundFacts = facts,
    )
}

private fun availablePreview(approval: Approval): WorkspacePreviewView {
    val decoded = WorkspacePreviewParser.decode(approval)
    assertTrue(decoded is ApprovalPreview.Available, "expected Available preview, got $decoded")
    return (decoded as ApprovalPreview.Available).preview
}

private fun steerTask(
    taskId: String = "task-1",
    phase: String = "RUNNING",
    rev: String = "7",
    runId: String? = "run-1",
    epoch: String? = "1",
    latest: ControlCommand? = null,
    approvals: List<Approval> = emptyList(),
): TaskDetail = taskDetail(
    taskId = taskId,
    phase = phase,
    rev = rev,
    runId = runId,
    epoch = epoch,
    latest = latest,
    approvals = approvals,
)

private fun steerReceipt(
    status: String = "APPLIED",
    reason: String? = "delivered to active turn",
    nativeRef: String? = "turn-7",
): ControlReceipt = ControlReceipt(
    receiptSeq = "1",
    status = status,
    nativeRef = nativeRef,
    observedAt = "2026-12-23T09:00:02Z",
    reason = reason,
)

private fun steerCommand(
    commandId: String = "cmd-steer-1",
    status: String = "PENDING",
    instruction: String? = "focus on the failing test",
    receipt: ControlReceipt? = null,
    createdAt: String? = "2026-12-23T09:00:00Z",
    runId: String? = "run-1",
    epoch: String? = "1",
    expectedPhase: String = "RUNNING",
): ControlCommand = ControlCommand(
    commandId = commandId,
    kind = "STEER_RUN",
    status = status,
    runId = runId,
    epoch = epoch,
    expectedPhase = expectedPhase,
    instruction = instruction,
    targetNodeId = "N3",
    claimedBy = null,
    nativeReceipt = receipt,
    createdAt = createdAt,
)

private fun hardCommand(
    commandId: String = "cmd-ctrl-1",
    kind: String = "REQUEST_STOP",
    status: String = "PENDING",
    expectedPhase: String = "STOPPING",
): ControlCommand = controlCommand(commandId = commandId, kind = kind, status = status, expectedPhase = expectedPhase)

// MARK: - Safe text

class SafeTextTests {
    @Test
    fun boundTruncatesWithEllipsisAndKeepsTotalLength() {
        val long = "x".repeat(1001)
        val bounded = SafeText.bound(long, 1000)
        assertEquals(1000, bounded.text.length)
        assertTrue(bounded.text.endsWith("…"))
        assertEquals(1001, bounded.totalLength)
        assertTrue(bounded.truncated)
        assertTrue(bounded.note.contains("1001"))
        assertEquals(1000, bounded.display.length)
        assertEquals(bounded.text, bounded.display)

        val short = SafeText.bound("hello", 1000)
        assertEquals("hello", short.text)
        assertEquals("hello", short.display)
        assertEquals(5, short.totalLength)
        assertFalse(short.truncated)
        assertEquals("", short.note)
    }

    @Test
    fun controlsAreStrippedButNewlinesAndTabsAreKeptForMultilineText() {
        assertEquals("abc\ndef\tghi", SafeText.stripControlCharacters("a\u0000b\u0007c\r\ndef\tghi"))
        assertEquals("abcdef", SafeText.stripControlCharacters("a\u0000b\u0007c\r\ndef", keepNewlines = false))
        // DEL (0x7F) is stripped; C1/unicode text is preserved.
        assertEquals("ok", SafeText.stripControlCharacters("ok\u007F"))
        assertEquals("héllo — 你好", SafeText.stripControlCharacters("héllo — 你好"))
    }

    @Test
    fun markupAndScriptLikeTextIsKeptLiterallyNeverInterpreted() {
        val payload = "<script>alert('x')</script> & <img src=x onerror=alert(1)>"
        val bounded = SafeText.bound(payload, 1000)
        assertEquals(payload, bounded.text)
        assertFalse(bounded.text.contains("&lt;"))
        assertEquals(payload, SafeText.field(payload))
        // No HTML escaping/interpretation is applied or needed; Compose Text renders literally.
        val instruction = SafeText.instruction("  <b>focus</b>\n\ton tests  ")
        assertTrue(instruction.text.contains("<b>focus</b>"))
    }

    @Test
    fun instructionAndReceiptReasonAreBoundedAndSanitized() {
        val longInstruction = "focus\n" + "y".repeat(1200)
        val bounded = SafeText.instruction(longInstruction)
        assertEquals(1200 + 6, bounded.totalLength)
        assertTrue(bounded.truncated)
        assertTrue(bounded.display.endsWith("…"))
        assertTrue(bounded.display.length <= SafeText.INSTRUCTION_DISPLAY_MAX + 1)
        assertTrue(bounded.note.contains("1206"))

        val reason = SafeText.receiptReason("echo\u0000ed " + "r".repeat(600))
        assertFalse(reason.contains("\u0000"))
        assertTrue(reason.length <= SafeText.RECEIPT_REASON_DISPLAY_MAX)
        assertTrue(reason.endsWith("…"))
    }
}

// MARK: - Workspace preview parser

class WorkspacePreviewParserTests {
    private val sample = previewApproval()

    @Test
    fun validPreviewDecodesSummaryFilesAndAdvisoryWarnings() {
        val view = availablePreview(sample)
        assertEquals("1", view.schemaVersion)
        assertEquals("W0", view.workspaceRev)
        assertEquals("sha256:baseline", view.baselineDigest)
        assertEquals("2026-12-23T09:00:00Z", view.generatedAt)
        assertEquals(PREVIEW_DIGEST, view.previewDigest)
        assertEquals(2, view.fileCount)
        assertEquals(2, view.displayedFileCount)
        assertEquals("2", view.fileCountText)
        assertEquals(10, view.additions)
        assertEquals(23, view.deletions)
        assertEquals(2, view.redactions)
        assertEquals(1, view.protectedCount)
        assertEquals(1, view.outsideAllowCount)
        assertEquals(1, view.warningFileCount)
        assertEquals(0, view.malformedFileCount)
        assertEquals(0, view.fieldIssueCount)
        // File-level node truncation is reflected in the effective summary and per-file badge.
        assertTrue(view.truncated)
        assertFalse(view.nodeTruncated)
        assertFalse(view.filesCapped)
        assertEquals(2, view.files.size)

        val first = view.files[0]
        assertEquals("web/index.html", first.path)
        assertEquals("MODIFIED", first.status)
        assertEquals(10, first.additions)
        assertEquals(3, first.deletions)
        assertFalse(first.binary)
        assertFalse(first.protected)
        assertFalse(first.outsideAllow)
        assertFalse(first.truncated)
        assertFalse(first.diffTruncated)
        assertFalse(first.diffBudgetOmitted)
        assertEquals("@@ -1 +1 @@\n-old\n+new\n", first.diffText)
        assertNull(WorkspacePreviewParser.fileHint(first))
        assertNull(WorkspacePreviewParser.fileDetailNote(first))

        val second = view.files[1]
        assertEquals("ac/store.py", second.path)
        assertEquals("DELETED", second.status)
        assertTrue(second.protected)
        assertTrue(second.outsideAllow)
        assertTrue(second.truncated)
        assertFalse(second.hasDiff)
        assertTrue(WorkspacePreviewParser.fileHint(second)!!.contains("truncated by the node"))
        assertEquals("Deleted", ApprovalPreviewText.statusLabel(second.status))
        assertEquals(PresentationTone.WARNING, ApprovalPreviewText.statusTone(second.status))

        assertTrue(view.warnings.any { it.contains("2 credential-like value(s) were redacted") })
        assertTrue(view.warnings.any { it.contains("Preview flags: 1 protected file(s), 1 outsideAllow file(s)") })
        assertTrue(view.warnings.any { it.contains("advisory and do not grant permissions") })

        val rows = WorkspacePreviewParser.summaryRows(view)
        assertEquals(
            listOf(
                "workspaceRev",
                "previewDigest",
                "generatedAt",
                "fileCount",
                "additions",
                "deletions",
                "truncated",
                "redactions",
                "baselineDigest",
                "schemaVersion",
            ),
            rows.map { it.label },
        )
        assertEquals("W0", rows.first { it.label == "workspaceRev" }.value)
        assertEquals(PREVIEW_DIGEST, rows.first { it.label == "previewDigest" }.value)
        assertEquals("2", rows.first { it.label == "fileCount" }.value)
        assertEquals("10", rows.first { it.label == "additions" }.value)
        assertEquals("23", rows.first { it.label == "deletions" }.value)
        assertEquals("true", rows.first { it.label == "truncated" }.value)
        assertEquals("2", rows.first { it.label == "redactions" }.value)
        assertEquals("Workspace rev", ApprovalPreviewText.summaryRowLabel("workspaceRev"))

        val badges = WorkspacePreviewParser.badges(view)
        assertEquals(listOf("schema v1", "truncated", "redactions: 2", "1 warning file(s)"), badges.map { it.text })
        assertEquals(PresentationTone.WARNING, badges.last().tone)
    }

    @Test
    fun decoderKeepsOnlyKnownAdvisoryFieldsAndDropsUnknownSecrets() {
        val files = listOf(
            previewFileJson(
                extra = """{"cookie":"session-cookie-file-secret","token":"bearer-token-file-secret","unknownFileField":"unknown-file-value"}""",
            ),
            previewFileJson(path = "ac/store.py", status = "DELETED", deletions = 20, diff = null),
        )
        val raw = workspacePreviewJson(
            files = files,
            extra = """{"cookie":"session-cookie-top-secret","token":"bearer-token-top-secret","unknownField":"unknown-value"}""",
            previewDigest = PREVIEW_DIGEST,
        )
        assertTrue(raw.contains("session-cookie-top-secret"))
        assertTrue(raw.contains("session-cookie-file-secret"))
        val approval = previewApproval(preview = raw)
        val view = availablePreview(approval)
        val rendered = listOf(
            view.toString(),
            view.warnings.joinToString("\n"),
            WorkspacePreviewParser.summaryRows(view).joinToString("\n"),
            WorkspacePreviewParser.badges(view).joinToString("\n"),
            view.files.joinToString("\n"),
        ).joinToString("\n")
        for (secret in listOf(
            "session-cookie-top-secret",
            "bearer-token-top-secret",
            "session-cookie-file-secret",
            "bearer-token-file-secret",
            "unknown-value",
            "unknown-file-value",
            "unknownField",
            "unknownFileField",
        )) {
            assertFalse(rendered.contains(secret), "preview model/rendered helpers leaked '$secret': $rendered")
        }
        // Known preview metadata and node-provided diff text are retained; only unknown keys are dropped.
        assertEquals("web/index.html", view.files[0].path)
        assertTrue(view.files[0].diffText.contains("@@ -1 +1 @@"))
        assertEquals(10, view.files[0].additions)
        assertEquals(3, view.files[0].deletions)
    }

    @Test
    fun absentMissingAndNullPreviewsAreReportedWithoutMalformedWarning() {
        val noFacts = Approval(
            approvalId = "appr-none",
            taskId = "task-1",
            kind = "CORRECTION",
            state = "PENDING",
            approvalRev = "2",
            taskRev = "5",
            boundDigest = "sha256:bound",
            choices = listOf("CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"),
            executable = true,
        )
        assertEquals(ApprovalPreview.Absent, WorkspacePreviewParser.decode(noFacts))
        assertEquals(ApprovalPreview.Absent, WorkspacePreviewParser.parse(null, requireDigest = false))
        assertEquals(ApprovalPreview.Absent, WorkspacePreviewParser.parse(emptyMap(), requireDigest = false))
        val nullKey = previewApproval(preview = "null")
        assertEquals(ApprovalPreview.Absent, WorkspacePreviewParser.decode(nullKey))
        val explicitNull = previewApproval(preview = null)
        assertEquals(ApprovalPreview.Absent, WorkspacePreviewParser.decode(explicitNull))
        assertTrue(WorkspacePreviewParser.ABSENT_MESSAGE.contains("No preview available"))
        assertTrue(WorkspacePreviewParser.ABSENT_MESSAGE.contains("decisions and authorization are unchanged"))
    }

    @Test
    fun malformedPreviewObjectsDegradeGracefully() {
        val notObject = previewApproval(preview = "\"just-a-string\"")
        val first = WorkspacePreviewParser.decode(notObject)
        assertTrue(first is ApprovalPreview.Malformed)
        assertEquals("preview is not an object", (first as ApprovalPreview.Malformed).reason)
        assertTrue(WorkspacePreviewParser.malformedMessage(first.reason).contains("Preview unavailable: malformed preview data"))
        assertTrue(WorkspacePreviewParser.malformedMessage(first.reason).contains("No preview available"))
        assertTrue(WorkspacePreviewParser.malformedMessage(first.reason).contains("authorization are unchanged"))

        val noFiles = previewApproval(preview = """{"schemaVersion":"1","workspaceRev":"W0"}""")
        val second = WorkspacePreviewParser.decode(noFiles)
        assertTrue(second is ApprovalPreview.Malformed)
        assertEquals("preview.files is missing or not an array", (second as ApprovalPreview.Malformed).reason)

        val filesObject = previewApproval(preview = """{"files":{"0":{}}}""")
        val third = WorkspacePreviewParser.decode(filesObject)
        assertTrue(third is ApprovalPreview.Malformed)
        assertEquals("preview.files is missing or not an array", (third as ApprovalPreview.Malformed).reason)

        // Malformed previews never alter approval gating/executability.
        assertTrue(notObject.isExecutable)
        assertTrue(noFiles.isExecutable)
    }

    @Test
    fun malformedFileEntriesAndFieldsAreOmittedOrRenderedBestEffortWithWarnings() {
        val files = listOf(
            "42",
            """{"path":7,"status":"","additions":-1,"deletions":"x","binary":"yes","diff":5,"protected":true,"outsideAllow":false}""",
            previewFileJson(path = "ok.txt", diff = null),
        )
        val view = availablePreview(previewApproval(preview = workspacePreviewJson(files = files)))
        assertEquals(2, view.files.size)
        assertEquals(1, view.malformedFileCount)
        assertEquals(3, view.providedFileEntries)
        assertEquals(5, view.fieldIssueCount)
        assertTrue(view.warnings.any { it.contains("1 malformed file entry was omitted") })
        assertTrue(view.warnings.any { it.contains("5 malformed file field(s) were rendered best-effort") })
        assertTrue(view.warnings.any { it.contains("fileCount 3 differs from 3 file entries") } == false)
        assertEquals("(missing path)", view.files[0].path)
        assertEquals("UNKNOWN", view.files[0].status)
        assertEquals(0, view.files[0].additions)
        assertEquals(0, view.files[0].deletions)
        assertEquals("", view.files[0].diffText)
        assertFalse(view.files[0].binary)
        assertTrue(view.files[0].protected)
        assertEquals("ok.txt", view.files[1].path)
        assertEquals("No diff excerpt available for this file.", WorkspacePreviewParser.fileHint(view.files[1]))
    }

    @Test
    fun fileCountIsNormalizedAndMismatchesAreReported() {
        val mismatch = availablePreview(previewApproval(preview = workspacePreviewJson(fileCount = 5)))
        assertEquals(5, mismatch.fileCount)
        assertEquals("5 (showing 2)", mismatch.fileCountText)
        assertTrue(mismatch.warnings.any { it.contains("Preview fileCount 5 differs from 2 file entries") })

        val missing = availablePreview(previewApproval(preview = workspacePreviewJson(includeFileCount = false)))
        assertEquals(2, missing.fileCount)
        assertTrue(missing.warnings.any { it.contains("Preview fileCount is missing or invalid") })

        val invalid = availablePreview(
            previewApproval(preview = workspacePreviewJson(extra = """{"fileCount":"many"}""")),
        )
        assertEquals(2, invalid.fileCount)
        assertTrue(invalid.warnings.any { it.contains("Preview fileCount is missing or invalid") })

        val negative = availablePreview(
            previewApproval(preview = workspacePreviewJson(extra = """{"fileCount":-2}""")),
        )
        assertEquals(2, negative.fileCount)
        assertTrue(negative.warnings.any { it.contains("Preview fileCount is missing or invalid") })
    }

    @Test
    fun fileListIsBoundedTo24EntriesWithNotice() {
        val files = (0 until 30).map { index -> previewFileJson(path = "file-$index.txt", diff = null) }
        val view = availablePreview(previewApproval(preview = workspacePreviewJson(files = files, fileCount = 30)))
        assertEquals(24, view.files.size)
        assertEquals(24, view.displayedFileCount)
        assertEquals(30, view.fileCount)
        assertEquals(30, view.providedFileEntries)
        assertEquals("30 (showing 24)", view.fileCountText)
        assertTrue(view.filesCapped)
        assertTrue(view.truncated)
        assertTrue(view.warnings.any { it.contains("File list bounded to the first 24 of 30 entries") })
        assertEquals(240, view.additions)
        assertEquals(72, view.deletions)
    }

    @Test
    fun diffExcerptsAreBoundedByLinesCharsAndHardSlice() {
        val manyLines = (1..100).joinToString("\n") { "line-$it " + "x".repeat(60) }
        val lineView = availablePreview(
            previewApproval(preview = workspacePreviewJson(files = listOf(previewFileJson(diff = manyLines)))),
        )
        val lineFile = lineView.files.single()
        assertEquals(PreviewLimits.MAX_DIFF_LINES, lineFile.diffText.lines().size)
        assertTrue(lineFile.diffTruncated)
        assertTrue(lineFile.displayTruncated)
        assertEquals(1, lineView.diffCappedFiles)
        assertTrue(lineView.warnings.any { it.contains("Diff excerpt truncated for display in 1 file(s)") })
        assertTrue(WorkspacePreviewParser.fileDetailNote(lineFile)!!.contains("60 lines / 12000 characters"))
        assertTrue(lineView.truncated)

        val hugeLine = "y".repeat(50_000)
        val hugeView = availablePreview(
            previewApproval(preview = workspacePreviewJson(files = listOf(previewFileJson(diff = hugeLine)))),
        )
        val hugeFile = hugeView.files.single()
        assertEquals(PreviewLimits.MAX_DIFF_CHARS, hugeFile.diffText.length)
        assertTrue(hugeFile.diffTruncated)
        assertTrue(hugeView.warnings.any { it.contains("Diff excerpt truncated for display") })
    }

    @Test
    fun diffDisplayStripsControlsAndNormalizesLineEndings() {
        val diff = "a\u0000b\u0007c\r\n+d\te\rplain"
        val view = availablePreview(
            previewApproval(preview = workspacePreviewJson(files = listOf(previewFileJson(diff = diff)))),
        )
        val text = view.files.single().diffText
        assertEquals("abc\n+d\te\nplain", text)
        assertFalse(text.contains("\u0000"))
        assertFalse(text.contains("\u0007"))
        assertFalse(text.contains("\r"))
        assertTrue(text.contains("\t"))
    }

    @Test
    fun totalDiffBudgetOmitsExtraExcerptsWithNotice() {
        // Each file: 50 lines x ~200 chars ≈ 10k chars (under per-file caps, over 4x budget).
        val oneDiff = (1..50).joinToString("\n") { "line-$it " + "z".repeat(190) }
        val files = (0 until 5).map { index -> previewFileJson(path = "big-$index.txt", diff = oneDiff) }
        val view = availablePreview(previewApproval(preview = workspacePreviewJson(files = files, fileCount = 5)))
        assertEquals(5, view.files.size)
        assertEquals(1, view.diffBudgetOmittedFiles)
        assertEquals(0, view.diffCappedFiles)
        val omitted = view.files.last()
        assertTrue(omitted.diffBudgetOmitted)
        assertTrue(omitted.diffTruncated)
        assertEquals("", omitted.diffText)
        assertEquals(
            "Diff excerpt omitted: preview display budget reached.",
            WorkspacePreviewParser.fileHint(omitted),
        )
        assertTrue(view.warnings.any { it.contains("Diff display budget reached (${PreviewLimits.MAX_TOTAL_DIFF_CHARS} characters); 1 diff excerpt(s) omitted") })
        assertTrue(view.truncated)
    }

    @Test
    fun redactionMetadataIsCountedWithoutRetainingLabels() {
        fun redactions(value: Any?): Int = availablePreview(
            previewApproval(preview = workspacePreviewJson(redactions = value)),
        ).redactions

        assertEquals(3, redactions(3))
        assertEquals(4, redactions("4"))
        assertEquals(2, redactions(listOf("label-one", "label-two")))
        assertEquals(0, redactions("many"))
        assertEquals(0, redactions(-1))
        assertEquals(0, redactions(true))

        val objectView = availablePreview(
            previewApproval(preview = workspacePreviewJson(redactions = null, extra = """{"redactions":{"count":5}}""")),
        )
        assertEquals(5, objectView.redactions)

        val labelsView = availablePreview(
            previewApproval(preview = workspacePreviewJson(redactions = listOf("token-label-secret", "cookie-label-secret"))),
        )
        val rendered = labelsView.toString() + labelsView.warnings.joinToString("\n")
        assertFalse(rendered.contains("token-label-secret"))
        assertFalse(rendered.contains("cookie-label-secret"))
        assertTrue(labelsView.warnings.any { it.contains("2 credential-like value(s) were redacted") })
    }

    @Test
    fun digestAndSchemaRulesMatchA1VsFinalAndWarnOnMismatch() {
        val a1MissingDigest = previewApproval(
            preview = workspacePreviewJson(previewDigest = null),
            kind = "CORRECTION",
        )
        val a1 = availablePreview(a1MissingDigest)
        assertEquals("", a1.previewDigest)
        assertFalse(a1.warnings.any { it.contains("previewDigest") })
        assertEquals("—", WorkspacePreviewParser.summaryRows(a1).first { it.label == "previewDigest" }.value)

        val finalMissingDigest = previewApproval(
            preview = workspacePreviewJson(previewDigest = null),
            kind = "FINAL",
        )
        val fin = availablePreview(finalMissingDigest)
        assertTrue(fin.warnings.any { it.contains("Preview previewDigest is missing or not a string") })

        val mismatch = availablePreview(
            previewApproval(preview = workspacePreviewJson(workspaceRev = "W0"), boundWorkspaceRev = "W9"),
        )
        assertTrue(mismatch.warnings.any { it.contains("Preview workspaceRev W0 differs from approval boundFacts.workspaceRev W9") })
        assertTrue(mismatch.warnings.any { it.contains("A4 revalidation remains authoritative") })

        val schema = availablePreview(previewApproval(preview = workspacePreviewJson(schemaVersion = "2")))
        assertTrue(schema.warnings.any { it.contains("Unsupported preview schemaVersion \"2\"") })

        val missingFields = availablePreview(
            previewApproval(preview = workspacePreviewJson(workspaceRev = "", generatedAt = "")),
        )
        assertTrue(missingFields.warnings.any { it.contains("Preview workspaceRev is missing or not a string") })
        assertTrue(missingFields.warnings.any { it.contains("Preview generatedAt is missing or not a string") })
        assertEquals("—", WorkspacePreviewParser.summaryRows(missingFields).first { it.label == "workspaceRev" }.value)

        val nodeTruncated = availablePreview(previewApproval(preview = workspacePreviewJson(truncated = true)))
        assertTrue(nodeTruncated.nodeTruncated)
        assertTrue(nodeTruncated.truncated)
        assertTrue(nodeTruncated.warnings.any { it.contains("Preview is marked truncated") })
    }

    @Test
    fun binaryAndFlaggedFilesGetExplicitHintsAndBadges() {
        val files = listOf(
            previewFileJson(
                path = "assets/logo.png",
                status = "ADDED",
                additions = 0,
                deletions = 0,
                binary = true,
                diff = "should-not-be-shown",
            ),
            previewFileJson(
                path = "secrets/.env",
                status = "MODIFIED",
                additions = 2,
                deletions = 1,
                protected = true,
                outsideAllow = true,
                diff = "@@ -1 +1 @@\n-A=1\n+A=2",
            ),
        )
        val view = availablePreview(previewApproval(preview = workspacePreviewJson(files = files)))
        val binary = view.files[0]
        assertTrue(binary.binary)
        assertEquals("Binary file — no diff excerpt displayed.", WorkspacePreviewParser.fileHint(binary))
        assertNull(WorkspacePreviewParser.fileDetailNote(binary))
        val badges = ApprovalPreviewText.fileBadges(binary)
        assertTrue(badges.any { it.text == "binary" })
        assertTrue(badges.any { it.text == "Added" })

        val flagged = view.files[1]
        val flaggedBadges = ApprovalPreviewText.fileBadges(flagged).map { it.text }
        assertTrue(flaggedBadges.containsAll(listOf("Modified", "+2", "-1", "protected", "outsideAllow")))
        assertTrue(view.warnings.any { it.contains("1 protected file(s), 1 outsideAllow file(s)") })
    }

    @Test
    fun boundFactsDoNotDumpRawPreviewJson() {
        val approval = previewApproval()
        val facts = TaskPresentation.boundFacts(approval)
        val labels = facts.map { it.label }
        assertFalse(labels.contains("preview"), "preview must be rendered by its dedicated card: $labels")
        assertTrue(labels.contains("Workspace rev"))
        assertTrue(labels.contains("Task"))
        val joined = facts.joinToString("\n") { "${it.label}=${it.value}" }
        assertFalse(joined.contains("web/index.html"))
        assertFalse(joined.contains("@@ -1 +1 @@"))
        assertFalse(joined.contains("session-cookie"))
        assertFalse(joined.contains("sha256:aaaaaaaa"))
    }

    @Test
    fun decisionGatingAndRequestPayloadAreUnaffectedByPreview() {
        for (approval in listOf(
            previewApproval(),
            previewApproval(preview = "not-an-object"),
            previewApproval(preview = null),
        )) {
            ApprovalPlanner.validate(approval, "CORRECT")
            val request = ApprovalPlanner.buildRequest(approval, "CORRECT", "  looks good  ")
            assertEquals("CORRECT", request.choice)
            assertEquals("5", request.expectedTaskRev)
            assertEquals("2", request.expectedApprovalRev)
            assertEquals("sha256:bound", request.boundDigest)
            assertEquals("looks good", request.reason)
            val encoded = JsonSupport.json.encodeToString(request)
            assertFalse(encoded.contains("preview"), "decision payload must not carry preview fields: $encoded")
            assertFalse(encoded.contains("boundFacts"))
            assertEquals(
                listOf("CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"),
                ApprovalPlanner.options(approval).map { it.choice },
            )
        }

        val notExecutable = previewApproval(executable = false)
        val error = assertFailsWith<ClientError> { ApprovalPlanner.validate(notExecutable, "CORRECT") }
        assertEquals("APPROVAL_NOT_EXECUTABLE", error.code)

        val decided = previewApproval(state = "DECIDED")
        val finalError = assertFailsWith<ClientError> { ApprovalPlanner.validate(decided, "CORRECT") }
        assertEquals("APPROVAL_FINAL", finalError.code)

        // The raw preview JSON stays untouched on the Approval model (boundDigest-covered data).
        val raw = previewApproval()
        assertNotNull(raw.boundFacts?.get("preview"))
        assertTrue((raw.boundFacts?.get("preview") as JsonElement).toString().contains("web/index.html"))
    }
}

// MARK: - Steer planner and status/gating

class SteerPlannerTests {
    @Test
    fun instructionValidationTrimsRejectsBlankNulAndOversizeAndAllows4000() {
        val trimmed = SteerPlanner.validateInstruction("  focus on the failing test  ")
        assertTrue(trimmed.isValid)
        assertEquals("focus on the failing test", trimmed.trimmed)
        assertEquals(29, trimmed.rawLength)

        val blank = SteerPlanner.validateInstruction("   \n\t ")
        assertFalse(blank.isValid)
        assertTrue(blank.error!!.contains("non-empty"))

        val nul = SteerPlanner.validateInstruction("focus\u0000now")
        assertFalse(nul.isValid)
        assertTrue(nul.error!!.contains("NUL"))

        val tooLong = SteerPlanner.validateInstruction("x".repeat(4001))
        assertFalse(tooLong.isValid)
        assertTrue(tooLong.error!!.contains("4001"))
        assertTrue(tooLong.error!!.contains("4000"))

        val exact = SteerPlanner.validateInstruction("x".repeat(4000))
        assertTrue(exact.isValid)
        assertEquals(4000, exact.trimmed.length)

        // Newlines/tabs are allowed; only outer whitespace is trimmed.
        val multiline = SteerPlanner.validateInstruction("\n  line1\nline2\t\n  ")
        assertTrue(multiline.isValid)
        assertEquals("line1\nline2", multiline.trimmed)

        assertTrue(SteerPlanner.validateInstruction(null).error!!.contains("non-empty"))
    }

    @Test
    fun prepareBuildsTrimmedSteerRequestAndDeterministicKey() {
        val task = steerTask(taskId = "task-9", phase = "RUNNING", rev = "7")
        val plan = SteerPlanner.prepare(task, "  focus on the failing test  ")
        assertEquals("task-9", plan.taskId)
        assertEquals("focus on the failing test", plan.instruction)
        assertEquals(SteerPlanner.DEFAULT_REASON, plan.reason)
        assertEquals("7", plan.request.expectedTaskRev)
        assertEquals("run-1", plan.request.runId)
        assertEquals("1", plan.request.epoch)
        assertEquals("STEER_RUN", plan.request.kind)
        assertEquals("focus on the failing test", plan.request.instruction)
        assertEquals("android client: steer active turn", plan.request.reason)
        assertTrue(plan.idempotencyKey.startsWith("androidclient-steer:task-9:7:run-1:1:none:"))
        assertEquals(plan.idempotencyKey, SteerPlanner.prepare(task, "focus on the failing test").idempotencyKey)
        assertEquals(plan.idempotencyKey, SteerPlanner.prepare(task, "  focus on the failing test  ", "  android client: steer active turn  ").idempotencyKey)

        val customReason = SteerPlanner.prepare(task, "focus on the failing test", "  operator note  ")
        assertEquals("operator note", customReason.reason)
        assertEquals("operator note", customReason.request.reason)
        assertTrue(customReason.idempotencyKey != plan.idempotencyKey, "reason is part of the key payload")

        val changedInstruction = SteerPlanner.prepare(task, "focus on another test")
        assertTrue(changedInstruction.idempotencyKey != plan.idempotencyKey)
        val changedRev = SteerPlanner.prepare(task.copy(rev = "8"), "focus on the failing test")
        assertTrue(changedRev.idempotencyKey != plan.idempotencyKey)
        val changedRun = SteerPlanner.prepare(task.copy(currentRunId = "run-2"), "focus on the failing test")
        assertTrue(changedRun.idempotencyKey != plan.idempotencyKey)
        val changedEpoch = SteerPlanner.prepare(task.copy(currentRunEpoch = "2"), "focus on the failing test")
        assertTrue(changedEpoch.idempotencyKey != plan.idempotencyKey)

        // After a terminal steer (or any latest command), the next attempt gets a fresh key.
        val afterTerminal = steerTask(
            taskId = "task-9",
            phase = "RUNNING",
            rev = "7",
            latest = steerCommand(commandId = "cmd-steer-old", status = "APPLIED"),
        )
        val next = SteerPlanner.prepare(afterTerminal, "focus on the failing test")
        assertTrue(next.idempotencyKey.contains(":cmd-steer-old:"))
        assertTrue(next.idempotencyKey != plan.idempotencyKey)

        val badReason = assertFailsWith<ClientError> { SteerPlanner.prepare(task, "ok", "bad\u0007reason") }
        assertEquals(ClientError.Kind.INVALID_REQUEST, badReason.kind)
        assertTrue(badReason.message.contains("control characters"))
    }

    @Test
    fun phaseMatrixAllowsOnlyActiveTurnPhases() {
        for (phase in listOf("PREPARING", "CORRECTING", "RUNNING")) {
            val plan = SteerPlanner.prepare(steerTask(phase = phase), "focus")
            assertEquals("STEER_RUN", plan.request.kind)
            assertEquals(phase, steerTask(phase = phase).phase)
        }
        for (phase in listOf(
            "QUEUED",
            "HOLDING",
            "WAITING_DECISION",
            "VERIFYING",
            "AWAITING_ACCEPTANCE",
            "STOPPING",
            "DONE",
            "CANCELLED",
            "BLOCKED",
            "FAILED",
            "UNKNOWN_PHASE",
        )) {
            val error = assertFailsWith<ClientError> { SteerPlanner.prepare(steerTask(phase = phase), "focus") }
            assertEquals(ClientError.Kind.CONFLICT, error.kind, phase)
            assertEquals("INVALID_TASK_STATE", error.code, phase)
            assertTrue(error.message.contains(phase), "$phase message: ${error.message}")
        }
    }

    @Test
    fun runAndEpochGatingAndApprovalEpochFallback() {
        val noRun = assertFailsWith<ClientError> { SteerPlanner.prepare(steerTask(runId = null), "focus") }
        assertEquals("NO_ACTIVE_RUN", noRun.code)

        val noEpoch = assertFailsWith<ClientError> { SteerPlanner.prepare(steerTask(epoch = null), "focus") }
        assertEquals("EPOCH_UNAVAILABLE", noEpoch.code)
        assertTrue(noEpoch.message.contains("epoch"))

        // Older projections without currentRunEpoch may expose the epoch in a current-run approval.
        val fallback = steerTask(
            epoch = null,
            approvals = listOf(
                approval().copy(
                    boundFacts = mapOf(
                        "runId" to JsonPrimitive("run-1"),
                        "epoch" to JsonPrimitive("3"),
                    ),
                ),
            ),
        )
        val plan = SteerPlanner.prepare(fallback, "focus")
        assertEquals("3", plan.request.epoch)
    }

    @Test
    fun localGatingRejectsSteerInFlightAndHardControlInFlight() {
        for (status in listOf("PENDING", "DELIVERED", "ACCEPTED")) {
            val latest = steerCommand(status = status)
            val error = assertFailsWith<ClientError> { SteerPlanner.prepare(steerTask(latest = latest), "focus") }
            assertEquals("STEER_IN_PROGRESS", error.code, status)
            assertTrue(error.message.contains("cmd-steer-1"))
            assertTrue(error.message.contains(status))
        }
        for (status in listOf("APPLIED", "REJECTED", "UNSUPPORTED", "UNKNOWN", "EXPIRED")) {
            val latest = steerCommand(status = status)
            val plan = SteerPlanner.prepare(steerTask(latest = latest), "next focus")
            assertEquals("STEER_RUN", plan.request.kind)
        }

        // Synthetic active phase with a hard control still PENDING: steer locally disabled.
        for (kind in listOf("REQUEST_STOP", "CANCEL_RUN", "REQUEST_REPLAN")) {
            val latest = hardCommand(kind = kind, status = "PENDING")
            val error = assertFailsWith<ClientError> { SteerPlanner.prepare(steerTask(latest = latest), "focus") }
            assertEquals("CONTROL_IN_PROGRESS", error.code, kind)
            assertTrue(error.message.contains("Steer is disabled while"))
        }
        // A terminal hard control with a still-active phase is not "in flight".
        val terminalHard = hardCommand(kind = "REQUEST_STOP", status = "UNSUPPORTED")
        assertEquals("STEER_RUN", SteerPlanner.prepare(steerTask(latest = terminalHard), "focus").request.kind)
    }

    @Test
    fun stopAndCancelRemainAvailableWhileSteerPendingAndRetryIgnoresSteer() {
        val runningWithPendingSteer = steerTask(
            phase = "RUNNING",
            rev = "7",
            latest = steerCommand(status = "PENDING"),
        )
        assertEquals(
            listOf(ControlKind.REQUEST_STOP, ControlKind.CANCEL_RUN),
            ControlPlanner.options(runningWithPendingSteer).map { it.kind },
        )
        val stopPlan = ControlPlanner.plan(runningWithPendingSteer, ControlKind.REQUEST_STOP)
        assertEquals("REQUEST_STOP", stopPlan.request.kind)
        assertNull(stopPlan.request.instruction)
        assertEquals("androidclient-control:task-1:REQUEST_STOP:7:run-1:1", stopPlan.idempotencyKey)

        val state = SteerPlanner.evaluate(runningWithPendingSteer)
        assertTrue(state.stopCancelAvailableWhileSteerPending)

        // Stop-retry eligibility ignores STEER_RUN even if it happens to be the latest command.
        val stoppingWithPendingSteer = steerTask(
            phase = "STOPPING",
            latest = steerCommand(status = "PENDING"),
        )
        assertNotNull(ControlPlanner.retryableStoppingContext(stoppingWithPendingSteer))
        assertEquals(
            listOf(ControlKind.REQUEST_STOP, ControlKind.CANCEL_RUN),
            ControlPlanner.options(stoppingWithPendingSteer).map { it.kind },
        )
        val stoppingWithAppliedSteer = steerTask(
            phase = "STOPPING",
            latest = steerCommand(status = "APPLIED"),
        )
        assertNotNull(ControlPlanner.retryableStoppingContext(stoppingWithAppliedSteer))

        // Normal degraded hard-control gating still works.
        val stoppingDegradedHard = steerTask(
            phase = "STOPPING",
            latest = hardCommand(status = "UNSUPPORTED"),
        )
        val retryContext = assertNotNull(ControlPlanner.retryableStoppingContext(stoppingDegradedHard))
        assertEquals("cmd-ctrl-1", retryContext.latestControl?.commandId)
    }

    @Test
    fun queuedOutcomeNeverClaimsDeliveryOrStateChange() {
        val task = steerTask(taskId = "task-9", phase = "RUNNING", rev = "7")
        val accepted = TaskCommandAccepted(
            taskId = "task-9",
            commandId = "cmd-steer-9",
            kind = "STEER_RUN",
            status = "PENDING",
            phase = "RUNNING",
            taskRev = "7",
        )
        val outcome = SteerPlanner.outcome(accepted, task)
        assertEquals("Steer queued", outcome.title)
        assertEquals("STEER_RUN", outcome.kind)
        assertEquals("PENDING", outcome.status)
        assertEquals(PresentationTone.PENDING, outcome.tone)
        assertEquals("RUNNING", outcome.taskPhase)
        assertEquals("7", outcome.taskRev)
        assertTrue(outcome.message.contains("queued"))
        assertTrue(outcome.message.contains("NOT delivered yet"))
        assertTrue(outcome.message.contains("remains RUNNING"))
        assertTrue(outcome.message.contains("rev 7"))
        assertTrue(outcome.message.contains("no task phase, run, lease or approval changed"))
        assertTrue(outcome.message.contains("APPLIED control receipt"))
        assertFalse(outcome.message.contains("Steer delivered"))
        assertFalse(outcome.message.contains("was delivered"))
        assertFalse(outcome.message.contains("APPROVED"))

        // Blank status defaults to PENDING; task phase/rev are fallbacks when omitted.
        val fallback = SteerPlanner.outcome(
            TaskCommandAccepted(commandId = "cmd-x", status = "", phase = null, taskRev = null),
            task,
        )
        assertEquals("PENDING", fallback.status)
        assertEquals("RUNNING", fallback.taskPhase)
        assertEquals("7", fallback.taskRev)
        assertEquals("Steer queued", fallback.title)
    }

    @Test
    fun statusViewsCoverEveryReceiptStateWithReasonAndInstruction() {
        val cases = listOf(
            Triple("PENDING", PresentationTone.PENDING, "NOT delivered yet"),
            Triple("DELIVERED", PresentationTone.PENDING, "delivery is not confirmed yet"),
            Triple("ACCEPTED", PresentationTone.PENDING, "delivery is not confirmed yet"),
            Triple("APPLIED", PresentationTone.SUCCESS, "Steer delivered"),
            Triple("REJECTED", PresentationTone.ERROR, "Steer rejected"),
            Triple("UNSUPPORTED", PresentationTone.WARNING, "Steer unsupported"),
            Triple("UNKNOWN", PresentationTone.WARNING, "Steer outcome unknown"),
            Triple("EXPIRED", PresentationTone.WARNING, "Steer expired"),
        )
        for ((status, tone, snippet) in cases) {
            val receipt = when (status) {
                "APPLIED" -> steerReceipt("APPLIED", "delivered to active turn")
                "REJECTED" -> steerReceipt("REJECTED", "F10 stale: turn ended before delivery", nativeRef = null)
                "UNSUPPORTED" -> steerReceipt("UNSUPPORTED", "native active-turn steer unsupported", nativeRef = null)
                else -> null
            }
            val view = SteerPlanner.status(steerCommand(status = status, receipt = receipt))
            assertEquals(tone, view.tone, status)
            assertTrue(view.detail.contains(snippet), "$status detail: ${view.detail}")
            assertTrue(view.detail.contains("cmd-steer-1"), status)
            assertTrue(view.detail.contains("Queued at 2026-12-23T09:00:00Z"), status)
            assertEquals(status == "APPLIED", view.delivered, status)
            if (status == "APPLIED") {
                assertTrue(view.detail.contains("not goal approval or execution proof"))
                assertTrue(view.detail.contains("receipt APPLIED"))
                assertTrue(view.detail.contains("reason: delivered to active turn"))
                assertTrue(view.detail.contains("nativeRef: turn-7"))
            }
            if (status == "REJECTED") {
                assertTrue(view.detail.contains("F10 stale: turn ended before delivery"))
                assertTrue(view.detail.contains("not applied to the active turn"))
            }
            if (status == "UNSUPPORTED") {
                assertTrue(view.detail.contains("no instruction was delivered"))
            }
            assertTrue(view.instructionHeadline.startsWith("Latest steer instruction:"), status)
            assertEquals("focus on the failing test", view.instructionText)
            assertFalse(view.instructionTruncated)
        }

        val unknownStatus = SteerPlanner.status(steerCommand(status = "WEIRD"))
        assertEquals(PresentationTone.INFO, unknownStatus.tone)
        assertTrue(unknownStatus.detail.contains("WEIRD"))
        assertFalse(unknownStatus.delivered)

        val noInstruction = SteerPlanner.status(steerCommand(instruction = null))
        assertEquals("", noInstruction.instructionHeadline)
        assertEquals(0, noInstruction.instructionTotalLength)

        val longInstruction = SteerPlanner.status(steerCommand(instruction = "z".repeat(1200)))
        assertTrue(longInstruction.instructionTruncated)
        assertEquals(1200, longInstruction.instructionTotalLength)
        assertTrue(longInstruction.instructionHeadline.contains("1200 characters total; display bounded"))
        assertTrue(longInstruction.instructionHeadline.length < 1300)
    }

    @Test
    fun evaluateGatesInputAcrossPhasesFlightsAndUnknownRun() {
        val active = steerTask(phase = "RUNNING", rev = "7")
        val activeState = SteerPlanner.evaluate(active)
        assertTrue(activeState.visible)
        assertTrue(activeState.activePhase)
        assertTrue(activeState.hasRun)
        assertTrue(activeState.showInput)
        assertTrue(activeState.inputAvailable)
        assertTrue(activeState.clearAvailable)
        assertNull(activeState.status)
        assertTrue(activeState.stateText!!.contains("Active turn (RUNNING)"))
        assertTrue(activeState.stateText!!.contains("Request stop / Cancel run remain available independently"))
        assertTrue(activeState.stopCancelAvailableWhileSteerPending)
        assertEquals(PresentationTone.INFO, activeState.stateTone)

        val holding = steerTask(phase = "HOLDING")
        val holdingState = SteerPlanner.evaluate(holding)
        assertFalse(holdingState.visible)
        assertFalse(holdingState.showInput)
        assertFalse(holdingState.inputAvailable)
        assertNull(holdingState.status)
        assertTrue(holdingState.stateText!!.contains("Task is HOLDING"))
        assertTrue(holdingState.stateText!!.contains("Showing the latest steer outcome"))
        assertEquals(PresentationTone.NEUTRAL, holdingState.stateTone)

        val holdingWithOutcome = steerTask(
            phase = "HOLDING",
            latest = steerCommand(status = "APPLIED", receipt = steerReceipt()),
        )
        val holdingOutcomeState = SteerPlanner.evaluate(holdingWithOutcome)
        assertTrue(holdingOutcomeState.visible)
        assertFalse(holdingOutcomeState.showInput)
        assertFalse(holdingOutcomeState.inputAvailable)
        assertEquals(PresentationTone.SUCCESS, holdingOutcomeState.status!!.tone)
        assertTrue(holdingOutcomeState.status!!.delivered)
        assertTrue(holdingOutcomeState.stateText!!.contains("Showing the latest steer outcome"))

        val pendingSteer = steerTask(phase = "RUNNING", latest = steerCommand(status = "PENDING"))
        val pendingState = SteerPlanner.evaluate(pendingSteer)
        assertTrue(pendingState.visible)
        assertTrue(pendingState.steerInFlight)
        assertFalse(pendingState.inputAvailable)
        assertTrue(pendingState.clearAvailable)
        assertTrue(pendingState.showInput)
        assertEquals(PresentationTone.PENDING, pendingState.status!!.tone)
        assertTrue(pendingState.stateText!!.contains("awaiting node confirmation"))
        assertTrue(pendingState.stateText!!.contains("Request stop / Cancel run remain available"))
        assertTrue(pendingState.stopCancelAvailableWhileSteerPending)

        val requestInFlight = SteerPlanner.evaluate(active, steerRequestInFlight = true)
        assertFalse(requestInFlight.inputAvailable)
        assertFalse(requestInFlight.clearAvailable)
        assertTrue(requestInFlight.stateText!!.contains("Sending steer instruction"))

        val controlInFlight = SteerPlanner.evaluate(active, controlRequestInFlight = true)
        assertFalse(controlInFlight.inputAvailable)
        assertFalse(controlInFlight.clearAvailable)
        assertTrue(controlInFlight.stateText!!.contains("disabled while a task control request is in flight"))

        val hardPending = steerTask(
            phase = "RUNNING",
            latest = hardCommand(kind = "REQUEST_STOP", status = "PENDING"),
        )
        val hardState = SteerPlanner.evaluate(hardPending)
        assertTrue(hardState.hardControlInFlight)
        assertFalse(hardState.inputAvailable)
        assertTrue(hardState.stateText!!.contains("Steer is disabled while Request stop command cmd-ctrl-1 (PENDING) is in flight"))

        val noRun = steerTask(phase = "RUNNING", runId = null)
        val noRunState = SteerPlanner.evaluate(noRun)
        assertTrue(noRunState.visible)
        assertFalse(noRunState.hasRun)
        assertFalse(noRunState.inputAvailable)
        assertTrue(noRunState.stateText!!.contains("current run or epoch is not known"))

        val epochFromApproval = steerTask(
            phase = "RUNNING",
            epoch = null,
            approvals = listOf(
                approval().copy(
                    boundFacts = mapOf(
                        "runId" to JsonPrimitive("run-1"),
                        "epoch" to JsonPrimitive("3"),
                    ),
                ),
            ),
        )
        assertTrue(SteerPlanner.evaluate(epochFromApproval).hasRun)
    }

    @Test
    fun failureMappingCoversEveryDocumentedCodeAndRefreshSemantics() {
        val refresh = listOf(
            Triple(409, "STEER_IN_PROGRESS", ClientError.Kind.CONFLICT),
            Triple(409, "CONTROL_IN_PROGRESS", ClientError.Kind.CONFLICT),
            Triple(409, "INVALID_TASK_STATE", ClientError.Kind.CONFLICT),
            Triple(409, "REV_CONFLICT", ClientError.Kind.CONFLICT),
            Triple(409, "RUN_CONFLICT", ClientError.Kind.CONFLICT),
            Triple(409, "KEY_REUSED", ClientError.Kind.CONFLICT),
            Triple(412, "EPOCH_STALE", ClientError.Kind.PRECONDITION_FAILED),
            Triple(409, "NO_ACTIVE_RUN", ClientError.Kind.CONFLICT),
        )
        for ((status, code, kind) in refresh) {
            val error = ClientError(kind = kind, status = status, code = code, message = "server detail")
            val failure = SteerPlanner.failure(error)
            assertEquals("Steer not sent", failure.title)
            assertTrue(failure.message.contains(code), "$code message: ${failure.message}")
            assertEquals(code, failure.code)
            assertTrue(failure.shouldRefresh, "$code should refresh")
            assertNotNull(failure.hint)
        }
        assertTrue(
            SteerPlanner.failure(
                ClientError(ClientError.Kind.CONFLICT, status = 409, code = "STEER_IN_PROGRESS", message = "x"),
            ).message.startsWith("Steer not sent (STEER_IN_PROGRESS):"),
        )

        val forbidden = SteerPlanner.failure(
            ClientError(ClientError.Kind.FORBIDDEN, status = 403, code = "FORBIDDEN", message = "not task creator"),
        )
        assertTrue(forbidden.message.contains("FORBIDDEN"))
        assertFalse(forbidden.shouldRefresh)
        assertTrue(forbidden.hint!!.contains("not authorized"))

        val local = SteerPlanner.localFailure(ClientError.invalidRequest("Enter a non-empty steer instruction"))
        assertEquals("Steer not sent", local.title)
        assertTrue(local.message.contains("non-empty"))
        assertNull(local.code)
        assertFalse(local.shouldRefresh)
        assertNull(local.hint)

        val epochUnavailable = SteerPlanner.failure(
            ClientError(ClientError.Kind.CONFLICT, code = "EPOCH_UNAVAILABLE", message = "epoch missing"),
        )
        assertTrue(epochUnavailable.message.contains("epoch"))
        assertFalse(epochUnavailable.shouldRefresh)

        val generic = SteerPlanner.failure(
            ClientError(ClientError.Kind.SERVER, status = 500, code = "INTERNAL", message = "HTTP 500"),
        )
        assertTrue(generic.message.contains("HTTP 500"))
        assertFalse(generic.shouldRefresh)
    }

    @Test
    fun presentationAndLatestControlSummaryRenderSteerSeparatelyFromHardControls() {
        assertEquals("Steer active turn", TaskPresentation.controlKindLabel("STEER_RUN"))

        val pending = steerTask(phase = "RUNNING", latest = steerCommand(status = "PENDING"))
        val pendingSummary = assertNotNull(TaskPresentation.controlSummary(pending))
        assertEquals(PresentationTone.PENDING, pendingSummary.tone)
        assertTrue(pendingSummary.headline.contains("Steer queued"))
        assertTrue(pendingSummary.headline.contains("not delivered"))
        assertTrue(pendingSummary.detail!!.contains("NOT delivered yet"))

        val applied = steerTask(phase = "HOLDING", latest = steerCommand(status = "APPLIED", receipt = steerReceipt()))
        val appliedSummary = assertNotNull(TaskPresentation.controlSummary(applied))
        assertEquals(PresentationTone.SUCCESS, appliedSummary.tone)
        assertTrue(appliedSummary.headline.contains("Steer delivered"))
        assertTrue(appliedSummary.detail!!.contains("not goal approval or execution proof"))

        val rejected = steerTask(
            phase = "RUNNING",
            latest = steerCommand(status = "REJECTED", receipt = steerReceipt("REJECTED", "stale turn")),
        )
        val rejectedSummary = assertNotNull(TaskPresentation.controlSummary(rejected))
        assertEquals(PresentationTone.ERROR, rejectedSummary.tone)
        assertTrue(rejectedSummary.detail!!.contains("stale turn"))

        // Hard-control presentation is unchanged.
        val stopping = steerTask(phase = "STOPPING", latest = hardCommand(status = "PENDING"))
        val stoppingSummary = assertNotNull(TaskPresentation.controlSummary(stopping))
        assertEquals(PresentationTone.PENDING, stoppingSummary.tone)
        assertTrue(stoppingSummary.headline.contains("Stop/cancel pending"))

        val unsupported = steerTask(phase = "STOPPING", latest = hardCommand(status = "UNSUPPORTED"))
        assertTrue(assertNotNull(TaskPresentation.controlSummary(unsupported)).headline.contains("UNSUPPORTED"))
    }
}

// MARK: - Steer API validation / conflicts

class SteerApiTests {
    private val steerRequest = TaskCommandRequest(
        expectedTaskRev = "7",
        runId = "run-1",
        epoch = "1",
        kind = "STEER_RUN",
        reason = "android client: steer active turn",
        instruction = "focus on the failing test",
    )

    @Test
    fun requestCommandSendsSteerBodyWithInstructionAndDevActor() = runBlocking {
        val transport = MockTransport { jsonResponse(steerAcceptedJson(taskId = "task-9", commandId = "cmd-s"), status = 202) }
        val accepted = devApi(transport).requestCommand(
            taskID = "task-9",
            request = steerRequest,
            idempotencyKey = "androidclient-steer:k",
        )
        assertEquals("task-9", accepted.taskId)
        assertEquals("cmd-s", accepted.commandId)
        assertEquals("STEER_RUN", accepted.kind)
        assertEquals("PENDING", accepted.status)
        assertEquals("RUNNING", accepted.phase)
        assertEquals("3", accepted.taskRev)

        val recorded = transport.last()
        assertEquals("POST", recorded.method)
        assertEquals("/api/v1/tasks/task-9/commands", URI(recorded.url).path)
        assertEquals("actor:U7", recorded.headers["X-Actor"])
        assertNull(recorded.headers["Cookie"])
        assertNull(recorded.headers["X-Node-Id"], "P4 is a user endpoint")
        assertNull(recorded.headers["X-Node-Token"], "P4 is a user endpoint")
        assertEquals("androidclient-steer:k", recorded.headers["Idempotency-Key"])
        val body = Json.parseToJsonElement(transport.lastBody()).jsonObject
        assertEquals("7", body["expectedTaskRev"]!!.toString().trim('"'))
        assertEquals("run-1", body["runId"]!!.toString().trim('"'))
        assertEquals("1", body["epoch"]!!.toString().trim('"'))
        assertEquals("STEER_RUN", body["kind"]!!.toString().trim('"'))
        assertEquals("focus on the failing test", body["instruction"]!!.toString().trim('"'))
        assertEquals("android client: steer active turn", body["reason"]!!.toString().trim('"'))
    }

    @Test
    fun requestCommandTrustedModeUsesCookieAndOmitsActorAndNodeHeaders() = runBlocking {
        val transport = MockTransport { jsonResponse(steerAcceptedJson(), status = 202) }
        trustedApi(transport, cookie = "__Host-sinan_sso=session-cookie-value").requestCommand(
            taskID = "task-9",
            request = steerRequest,
            idempotencyKey = "k-steer",
        )
        val recorded = transport.last()
        assertEquals("__Host-sinan_sso=session-cookie-value", recorded.headers["Cookie"])
        assertNull(recorded.headers["X-Actor"], "trusted mode never sends X-Actor")
        assertNull(recorded.headers["X-Node-Id"])
        assertNull(recorded.headers["X-Node-Token"])
        assertEquals("k-steer", recorded.headers["Idempotency-Key"])
    }

    @Test
    fun nonSteerCommandOmitsInstructionOnTheWire() = runBlocking {
        val transport = MockTransport {
            jsonResponse(
                """{"taskId":"task-1","commandId":"cmd-1","kind":"REQUEST_STOP","status":"PENDING","phase":"STOPPING","taskRev":"8","commandUrl":"/v1/commands/cmd-1"}""",
                status = 202,
            )
        }
        val stop = TaskCommandRequest(
            expectedTaskRev = "7",
            runId = "run-1",
            epoch = "1",
            kind = "REQUEST_STOP",
            reason = "android client: request stop",
        )
        devApi(transport).requestCommand("task-1", stop, "k-stop")
        val body = transport.lastBody()
        assertFalse(body.contains("instruction"), "non-steer P4 payloads must stay unchanged: $body")
        assertTrue(body.contains("REQUEST_STOP"))
    }

    @Test
    fun requestCommandValidatesBeforeNetwork() = runBlocking {
        val transport = MockTransport()
        val api = devApi(transport)

        val missing = assertFailsWith<ClientError> {
            api.requestCommand("task-9", steerRequest.copy(instruction = null), "k")
        }
        assertTrue(missing.message.contains("instruction is required for STEER_RUN"))

        val blank = assertFailsWith<ClientError> {
            api.requestCommand("task-9", steerRequest.copy(instruction = "   "), "k")
        }
        assertTrue(blank.message.contains("instruction is required for STEER_RUN"))

        val nul = assertFailsWith<ClientError> {
            api.requestCommand("task-9", steerRequest.copy(instruction = "focus\u0000now"), "k")
        }
        assertTrue(nul.message.contains("instruction must not contain NUL"))

        val tooLong = assertFailsWith<ClientError> {
            api.requestCommand("task-9", steerRequest.copy(instruction = "x".repeat(4001)), "k")
        }
        assertTrue(tooLong.message.contains("at most 4000 characters"))

        val nonSteerInstruction = assertFailsWith<ClientError> {
            api.requestCommand(
                "task-9",
                TaskCommandRequest("7", "run-1", "1", "REQUEST_STOP", "reason", instruction = "focus"),
                "k",
            )
        }
        assertTrue(nonSteerInstruction.message.contains("instruction is only valid for STEER_RUN"))

        val unknownKind = assertFailsWith<ClientError> {
            api.requestCommand("task-9", steerRequest.copy(kind = "STEER"), "k")
        }
        assertTrue(unknownKind.message.contains("kind must be one of"))

        val blankKey = assertFailsWith<ClientError> {
            api.requestCommand("task-9", steerRequest, "   ")
        }
        assertTrue(blankKey.message.contains("Idempotency-Key"))

        assertTrue(transport.requests.isEmpty(), "validation failures must not touch the network")
    }

    @Test
    fun steerConflictAndErrorResponsesMapToTypedClientErrors() = runBlocking {
        val cases = listOf(
            Triple(409, "STEER_IN_PROGRESS", ClientError.Kind.CONFLICT),
            Triple(409, "CONTROL_IN_PROGRESS", ClientError.Kind.CONFLICT),
            Triple(409, "INVALID_TASK_STATE", ClientError.Kind.CONFLICT),
            Triple(409, "REV_CONFLICT", ClientError.Kind.CONFLICT),
            Triple(409, "RUN_CONFLICT", ClientError.Kind.CONFLICT),
            Triple(409, "KEY_REUSED", ClientError.Kind.CONFLICT),
            Triple(412, "EPOCH_STALE", ClientError.Kind.PRECONDITION_FAILED),
            Triple(403, "FORBIDDEN", ClientError.Kind.FORBIDDEN),
            Triple(404, "NOT_FOUND", ClientError.Kind.NOT_FOUND),
        )
        for ((status, code, kind) in cases) {
            val transport = MockTransport { errorResponse(status, code, "detail for $code") }
            val error = assertFailsWith<ClientError> {
                devApi(transport).requestCommand("task-9", steerRequest, "k")
            }
            assertEquals(code, error.code, code)
            assertEquals(kind, error.kind, code)
            assertEquals(status, error.status, code)
            val failure = SteerPlanner.failure(error)
            assertTrue(failure.message.contains(code), "$code: ${failure.message}")
            assertEquals(code in SteerPlanner.refreshCodes, failure.shouldRefresh, code)
        }
    }

    @Test
    fun errorRecoveryHintsCoverSteerCodes() {
        val steer = ClientError(ClientError.Kind.CONFLICT, status = 409, code = "STEER_IN_PROGRESS", message = "busy")
        assertTrue(steer.recoverySuggestion!!.contains("steer"))
        assertTrue(steer.recoverySuggestion!!.contains("already in flight"))
        val control = ClientError(ClientError.Kind.CONFLICT, status = 409, code = "CONTROL_IN_PROGRESS", message = "busy")
        assertTrue(control.recoverySuggestion!!.contains("control command"))
        val epoch = ClientError(ClientError.Kind.CONFLICT, code = "EPOCH_UNAVAILABLE", message = "missing")
        assertTrue(epoch.recoverySuggestion!!.contains("epoch"))
    }
}

// MARK: - Service-level steer + preview decode

class SteerTaskQueryServiceTests {
    @Test
    fun requestSteerTrimsInstructionUsesDeterministicKeyAndReturnsQueuedOutcome() = runBlocking {
        val transport = MockTransport {
            jsonResponse(steerAcceptedJson(taskId = "task-9", commandId = "cmd-steer-9", phase = "PREPARING", taskRev = "4"), status = 202)
        }
        val task = steerTask(taskId = "task-9", phase = "PREPARING", rev = "4")
        val service = TaskQueryService(devApi(transport))
        val outcome = service.requestSteer(task, "  focus on the failing test  ")

        assertEquals("Steer queued", outcome.title)
        assertEquals("cmd-steer-9", outcome.commandId)
        assertEquals("PENDING", outcome.status)
        assertEquals("PREPARING", outcome.taskPhase)
        assertEquals("4", outcome.taskRev)
        assertTrue(outcome.message.contains("NOT delivered yet"))
        assertEquals(PresentationTone.PENDING, outcome.tone)

        val recorded = transport.last()
        assertEquals("/api/v1/tasks/task-9/commands", URI(recorded.url).path)
        assertEquals(
            SteerPlanner.idempotencyKey(task, "focus on the failing test", "android client: steer active turn"),
            recorded.headers["Idempotency-Key"],
        )
        val body = Json.parseToJsonElement(transport.lastBody()).jsonObject
        assertEquals("STEER_RUN", body["kind"]!!.toString().trim('"'))
        assertEquals("focus on the failing test", body["instruction"]!!.toString().trim('"'))
        assertEquals("android client: steer active turn", body["reason"]!!.toString().trim('"'))
        assertEquals("4", body["expectedTaskRev"]!!.toString().trim('"'))
        assertEquals("run-1", body["runId"]!!.toString().trim('"'))
        assertEquals("1", body["epoch"]!!.toString().trim('"'))
        assertNull(recorded.headers["X-Node-Id"])
        assertNull(recorded.headers["X-Node-Token"])
    }

    @Test
    fun requestSteerRejectsLocalValidationAndGatingWithoutNetwork() = runBlocking {
        val transport = MockTransport()
        val service = TaskQueryService(devApi(transport))

        val empty = assertFailsWith<ClientError> { service.requestSteer(steerTask(), "   ") }
        assertTrue(empty.message.contains("non-empty"))

        val nonActive = assertFailsWith<ClientError> { service.requestSteer(steerTask(phase = "HOLDING"), "focus") }
        assertEquals("INVALID_TASK_STATE", nonActive.code)

        val pendingSteer = assertFailsWith<ClientError> {
            service.requestSteer(steerTask(latest = steerCommand(status = "PENDING")), "focus")
        }
        assertEquals("STEER_IN_PROGRESS", pendingSteer.code)

        val hardPending = assertFailsWith<ClientError> {
            service.requestSteer(steerTask(latest = hardCommand(kind = "REQUEST_STOP", status = "PENDING")), "focus")
        }
        assertEquals("CONTROL_IN_PROGRESS", hardPending.code)

        val noRun = assertFailsWith<ClientError> { service.requestSteer(steerTask(runId = null), "focus") }
        assertEquals("NO_ACTIVE_RUN", noRun.code)

        assertTrue(transport.requests.isEmpty())
    }

    @Test
    fun requestSteerPropagatesServerConflictCodes() = runBlocking {
        for (code in listOf("STEER_IN_PROGRESS", "CONTROL_IN_PROGRESS", "INVALID_TASK_STATE", "REV_CONFLICT", "RUN_CONFLICT", "KEY_REUSED")) {
            val transport = MockTransport { errorResponse(409, code, "detail") }
            val error = assertFailsWith<ClientError> {
                TaskQueryService(devApi(transport)).requestSteer(steerTask(), "focus")
            }
            assertEquals(code, error.code)
            assertTrue(SteerPlanner.failure(error).shouldRefresh)
        }
        val transport = MockTransport { errorResponse(412, "EPOCH_STALE", "stale epoch") }
        val stale = assertFailsWith<ClientError> { TaskQueryService(devApi(transport)).requestSteer(steerTask(), "focus") }
        assertEquals(ClientError.Kind.PRECONDITION_FAILED, stale.kind)
        assertEquals("EPOCH_STALE", stale.code)
    }

    @Test
    fun approvalsDecodeBoundPreviewFromTaskAndApprovalReads() = runBlocking {
        val previewJson = workspacePreviewJson(previewDigest = PREVIEW_DIGEST)
        val approvalJson = approvalJson(approvalId = "appr-p", kind = "CORRECTION", preview = previewJson)
        val taskTransport = MockTransport {
            jsonResponse(taskDetailJson(taskId = "task-1", phase = "WAITING_DECISION", approvals = listOf(approvalJson)))
        }
        val detail = devApi(taskTransport).fetchTask("task-1")
        val approval = detail.approvals.single()
        assertNotNull(approval.boundFacts?.get("preview"))
        val view = availablePreview(approval)
        assertEquals("W0", view.workspaceRev)
        assertEquals(PREVIEW_DIGEST, view.previewDigest)
        assertEquals(2, view.files.size)
        assertTrue(view.warnings.any { it.contains("credential-like") })

        val approvalTransport = MockTransport { jsonResponse(approvalJson) }
        val fetched = devApi(approvalTransport).fetchApproval("appr-p")
        assertEquals(PREVIEW_DIGEST, availablePreview(fetched).previewDigest)
        assertEquals("/api/v1/approvals/appr-p", URI(approvalTransport.last().url).path)
        assertNull(approvalTransport.last().headers["Idempotency-Key"], "A2 read sends no Idempotency-Key")
        assertNull(approvalTransport.last().headers["X-Node-Id"])

        val malformedTransport = MockTransport {
            jsonResponse(
                taskDetailJson(
                    taskId = "task-2",
                    phase = "WAITING_DECISION",
                    approvals = listOf(approvalJson(approvalId = "appr-m", taskId = "task-2", preview = "\"bad\"")),
                ),
            )
        }
        val malformed = devApi(malformedTransport).fetchTask("task-2").approvals.single()
        assertTrue(WorkspacePreviewParser.decode(malformed) is ApprovalPreview.Malformed)

        val noPreviewTransport = MockTransport {
            jsonResponse(
                taskDetailJson(
                    taskId = "task-3",
                    phase = "WAITING_DECISION",
                    approvals = listOf(approvalJson(approvalId = "appr-n", taskId = "task-3")),
                ),
            )
        }
        val absent = devApi(noPreviewTransport).fetchTask("task-3").approvals.single()
        assertEquals(ApprovalPreview.Absent, WorkspacePreviewParser.decode(absent))
    }
}

