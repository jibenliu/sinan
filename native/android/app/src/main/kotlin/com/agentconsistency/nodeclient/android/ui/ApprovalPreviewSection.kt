package com.agentconsistency.nodeclient.android.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.agentconsistency.nodeclient.core.logic.ApprovalPreviewText
import com.agentconsistency.nodeclient.core.logic.PresentationTone
import com.agentconsistency.nodeclient.core.logic.WorkspacePreviewParser
import com.agentconsistency.nodeclient.core.models.Approval
import com.agentconsistency.nodeclient.core.models.ApprovalPreview
import com.agentconsistency.nodeclient.core.models.WorkspacePreviewFile
import com.agentconsistency.nodeclient.core.models.WorkspacePreviewView

private val previewDiffBackground = Color(0xFFF5F6F8)

/**
 * Read-only advisory workspace preview bound in `approval.boundFacts.preview`
 * (A1 CORRECTION / A2 FINAL). Renders the bounded summary, file rows, bounded
 * diff excerpts and notices. Missing/malformed previews render explicitly and
 * never alter approval state, executability or the decision request.
 */
@Composable
fun ApprovalPreviewSection(approval: Approval) {
    val decoded = remember(approval.approvalId, approval.kind, approval.boundFacts) {
        WorkspacePreviewParser.decode(approval)
    }
    Spacer(Modifier.height(8.dp))
    SectionHeader("Workspace preview (advisory)")
    Spacer(Modifier.height(4.dp))
    Text(
        text = WorkspacePreviewParser.ADVISORY_NOTE,
        fontSize = 11.sp,
        color = AppOnSurfaceVariant,
        lineHeight = 15.sp,
    )
    Spacer(Modifier.height(6.dp))
    when (decoded) {
        is ApprovalPreview.Absent -> {
            Text(
                text = WorkspacePreviewParser.ABSENT_MESSAGE,
                fontSize = 12.sp,
                color = AppOnSurfaceVariant,
                lineHeight = 17.sp,
            )
        }

        is ApprovalPreview.Malformed -> {
            ToneBanner(
                tone = PresentationTone.WARNING,
                title = "Preview unavailable",
                message = WorkspacePreviewParser.malformedMessage(decoded.reason),
            )
            Spacer(Modifier.height(4.dp))
            Text(text = "No preview available.", fontSize = 12.sp, color = AppOnSurfaceVariant)
        }

        is ApprovalPreview.Available -> PreviewBody(decoded.preview)
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun PreviewBody(preview: WorkspacePreviewView) {
    val badges = WorkspacePreviewParser.badges(preview)
    if (badges.isNotEmpty()) {
        FlowRow(
            horizontalArrangement = Arrangement.spacedBy(6.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
            modifier = Modifier.fillMaxWidth(),
        ) {
            for (badge in badges) StatusBadge(text = badge.text, tone = badge.tone)
        }
        Spacer(Modifier.height(6.dp))
    }
    for (row in WorkspacePreviewParser.summaryRows(preview)) {
        KeyValueRow(
            label = ApprovalPreviewText.summaryRowLabel(row.label),
            value = row.value,
            mono = row.label == "workspaceRev" || row.label == "previewDigest" ||
                row.label == "generatedAt" || row.label == "baselineDigest",
        )
    }
    if (preview.warnings.isNotEmpty()) {
        Spacer(Modifier.height(6.dp))
        ToneBanner(
            tone = PresentationTone.WARNING,
            title = "Preview notices",
            message = preview.warnings.joinToString("\n") { "• $it" },
        )
    }
    Spacer(Modifier.height(8.dp))
    SectionHeader("Changed files (${preview.displayedFileCount})")
    if (preview.files.isEmpty()) {
        Text(
            text = "No file entries were provided in the workspace preview.",
            fontSize = 12.sp,
            color = AppOnSurfaceVariant,
            modifier = Modifier.padding(top = 4.dp),
        )
    } else {
        for (file in preview.files) {
            PreviewFileRow(file = file)
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun PreviewFileRow(file: WorkspacePreviewFile) {
    var expanded by remember(file.path, file.status, file.additions, file.deletions, file.diffText) {
        mutableStateOf(false)
    }
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .padding(vertical = 5.dp),
    ) {
        Text(
            text = file.path,
            fontSize = 12.sp,
            fontFamily = FontFamily.Monospace,
            fontWeight = FontWeight.Medium,
            color = MaterialTheme.colorScheme.onSurface,
        )
        Spacer(Modifier.height(3.dp))
        FlowRow(
            horizontalArrangement = Arrangement.spacedBy(5.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
            modifier = Modifier.fillMaxWidth(),
        ) {
            for (badge in ApprovalPreviewText.fileBadges(file)) {
                StatusBadge(text = badge.text, tone = badge.tone)
            }
        }
        val hint = WorkspacePreviewParser.fileHint(file)
        if (hint != null) {
            Text(
                text = hint,
                fontSize = 11.sp,
                color = AppOnSurfaceVariant,
                lineHeight = 15.sp,
                modifier = Modifier.padding(top = 3.dp),
            )
        }
        if (file.hasDiff) {
            TextButton(
                onClick = { expanded = !expanded },
                contentPadding = PaddingValues(horizontal = 0.dp, vertical = 2.dp),
            ) {
                val label = if (expanded) "Hide diff excerpt" else "Show diff excerpt"
                val suffix = " (+${file.additions} / -${file.deletions})" + if (file.diffTruncated) " · bounded" else ""
                Text(text = label + suffix, fontSize = 12.sp)
            }
            if (expanded) {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .background(previewDiffBackground, RoundedCornerShape(8.dp))
                        .border(1.dp, AppOutline, RoundedCornerShape(8.dp))
                        .padding(8.dp),
                ) {
                    Text(
                        text = file.diffText,
                        fontSize = 11.sp,
                        fontFamily = FontFamily.Monospace,
                        lineHeight = 15.sp,
                        color = MaterialTheme.colorScheme.onSurface,
                    )
                }
                val detailNote = WorkspacePreviewParser.fileDetailNote(file)
                if (detailNote != null) {
                    Text(
                        text = detailNote,
                        fontSize = 11.sp,
                        color = AppOnSurfaceVariant,
                        lineHeight = 15.sp,
                        modifier = Modifier.padding(top = 3.dp),
                    )
                }
            }
        }
    }
}
