package com.agentconsistency.nodeclient.android.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.agentconsistency.nodeclient.core.logic.HandoffLimits
import com.agentconsistency.nodeclient.core.logic.HandoffParser
import com.agentconsistency.nodeclient.core.logic.PresentationTone
import com.agentconsistency.nodeclient.core.models.HandoffState
import com.agentconsistency.nodeclient.core.models.RunHandoffView
import com.agentconsistency.nodeclient.core.models.TaskDetail

/**
 * Read-only advisory Run handoff card rendered from Q1 `latestHandoff`.
 *
 * Hidden when no handoff is attached (first run, pre-claim QUEUED after P3 or
 * takeover, or absent). Malformed handoff data shows a warning and no fields;
 * task controls are unaffected. All text renders literally in Compose (never
 * HTML), unknown/raw fields are never read, and lists/long fields are bounded
 * with explicit notices.
 */
@Composable
fun RunHandoffCard(task: TaskDetail) {
    val state = remember(task.taskId, task.latestHandoff, task.currentRunId) { HandoffParser.decode(task) }
    if (state is HandoffState.Absent) return
    SectionCard(title = "Run handoff (advisory)") {
        Text(
            text = HandoffLimits.ADVISORY_NOTE,
            fontSize = 12.sp,
            color = AppOnSurfaceVariant,
            lineHeight = 17.sp,
        )
        Spacer(Modifier.height(6.dp))
        when (state) {
            is HandoffState.Absent -> Unit
            is HandoffState.Malformed -> {
                ToneBanner(
                    tone = PresentationTone.WARNING,
                    title = "Run handoff unavailable",
                    message = HandoffParser.malformedMessage(state.reason),
                )
            }

            is HandoffState.Available -> HandoffBody(state.handoff)
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun HandoffBody(handoff: RunHandoffView) {
    val badges = HandoffParser.badges(handoff)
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
    for (row in HandoffParser.summaryRows(handoff)) {
        KeyValueRow(
            label = row.label,
            value = row.value,
            mono = row.label == "handoffId" || row.label == "handoffDigest" ||
                row.label == "createdAt" || row.label == "fromRunId" || row.label == "toRunId",
        )
    }
    if (handoff.warnings.isNotEmpty()) {
        Spacer(Modifier.height(6.dp))
        ToneBanner(
            tone = PresentationTone.WARNING,
            title = "Handoff notices",
            message = handoff.warnings.joinToString("\n") { "• $it" },
        )
    }

    Spacer(Modifier.height(8.dp))
    SectionHeader("Prior bundle")
    if (HandoffParser.bundleEmpty(handoff)) {
        HandoffParagraph("No prior bundle recorded.")
    } else {
        for (row in HandoffParser.bundleRows(handoff)) {
            KeyValueRow(
                label = row.label,
                value = row.value,
                mono = row.label == "priorBundleId" || row.label == "priorBundleDigest",
            )
        }
    }

    Spacer(Modifier.height(8.dp))
    SectionHeader("Prior assertions")
    HandoffParagraph(HandoffParser.assertionsText(handoff.assertions))
    for (id in handoff.assertions.missingAssertionIds) {
        HandoffCodeLine(id)
    }

    Spacer(Modifier.height(8.dp))
    SectionHeader(HandoffParser.approvalsHeading(handoff))
    if (handoff.priorApprovals.isEmpty()) {
        HandoffParagraph("No prior approvals recorded.")
    } else {
        for (approval in handoff.priorApprovals) {
            Column(Modifier.fillMaxWidth().padding(vertical = 3.dp)) {
                Text(
                    text = HandoffParser.approvalMainText(approval),
                    fontSize = 12.sp,
                    fontWeight = FontWeight.Medium,
                    color = MaterialTheme.colorScheme.onSurface,
                )
                Text(
                    text = HandoffParser.approvalDetailText(approval),
                    fontSize = 11.sp,
                    color = AppOnSurfaceVariant,
                    lineHeight = 15.sp,
                )
            }
        }
    }

    Spacer(Modifier.height(8.dp))
    SectionHeader(HandoffParser.manifestsHeading(handoff))
    if (handoff.manifestDigests.isEmpty()) {
        HandoffParagraph(HandoffParser.manifestFallbackText(handoff))
    } else {
        for (digest in handoff.manifestDigests) {
            HandoffCodeLine(digest)
        }
        if (handoff.manifests.truncated) {
            HandoffParagraph(HandoffParser.manifestTruncatedText(handoff))
        }
    }

    Spacer(Modifier.height(8.dp))
    SectionHeader("Instruction refs")
    for (row in HandoffParser.instructionRows(handoff)) {
        KeyValueRow(label = row.label, value = row.value, mono = true)
    }

    Spacer(Modifier.height(8.dp))
    SectionHeader(HandoffParser.unresolvedHeading(handoff))
    if (handoff.unresolvedEffects.isEmpty()) {
        HandoffParagraph("No unresolved effects recorded.")
    } else {
        for (effect in handoff.unresolvedEffects) {
            HandoffCodeLine(effect)
        }
    }
}

@Composable
private fun HandoffParagraph(text: String) {
    Text(
        text = text,
        fontSize = 12.sp,
        color = AppOnSurfaceVariant,
        lineHeight = 17.sp,
        modifier = Modifier.padding(top = 2.dp, bottom = 2.dp),
    )
}

@Composable
private fun HandoffCodeLine(text: String) {
    Text(
        text = text,
        fontSize = 11.sp,
        fontFamily = FontFamily.Monospace,
        color = MaterialTheme.colorScheme.onSurface,
        lineHeight = 15.sp,
        modifier = Modifier.padding(vertical = 1.dp),
    )
}
