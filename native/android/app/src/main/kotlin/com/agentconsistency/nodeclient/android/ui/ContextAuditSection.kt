package com.agentconsistency.nodeclient.android.ui

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.agentconsistency.nodeclient.android.Formatters
import com.agentconsistency.nodeclient.core.logic.ContextAudit
import com.agentconsistency.nodeclient.core.logic.PresentationTone
import com.agentconsistency.nodeclient.core.models.ContextManifestSummary
import com.agentconsistency.nodeclient.core.state.ClientUiState

/**
 * Q6 context-manifest audit summary section for the task detail screen.
 *
 * Shows summary metadata only (goal version, run/command references, plan
 * reference, P0/manifest digests, token estimate, renderer, counts, timestamps)
 * newest-first, with bounded "Load more" pagination. Raw manifest evidence
 * refs/contents, cookies and tokens are never displayed.
 */
@Composable
fun ContextAuditSection(
    state: ClientUiState,
    taskId: String,
    onRefresh: () -> Unit,
    onLoadMore: () -> Unit,
) {
    val active = state.contextManifestsTaskID == taskId
    val summaries = if (active) state.contextManifests else emptyList()
    val error = if (active) state.contextManifestsError else null
    val loading = active && state.isLoadingContextManifests
    val busy = state.isLoadingContextManifests
    val hasMore = active && state.contextManifestsHasMore
    val canLoadMore = active && state.contextManifestsCanLoadMore
    val pagesLoaded = if (active) state.contextManifestsPagesLoaded else 0
    val updatedAt = if (active) state.contextManifestsUpdatedAt else null

    SectionCard(title = "Context & audit (Q6)") {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                text = "Context-manifest audit summaries",
                fontSize = 12.sp,
                color = AppOnSurfaceVariant,
                modifier = Modifier.weight(1f),
            )
            TextButton(onClick = onRefresh, enabled = !busy) { Text("Refresh") }
        }
        if (!active || (loading && summaries.isEmpty())) {
            LoadingRow("Loading context-manifest audit summaries…")
        } else {
            if (error != null) {
                ToneBanner(
                    tone = if (summaries.isEmpty()) PresentationTone.ERROR else PresentationTone.WARNING,
                    title = "Context audit unavailable",
                    message = error,
                    actionLabel = if (summaries.isEmpty()) "Retry" else null,
                    onAction = if (summaries.isEmpty()) onRefresh else null,
                )
                Spacer(Modifier.height(6.dp))
            }
            if (summaries.isEmpty()) {
                if (error == null && !loading) {
                    Text(
                        text = "No ContextManifest audit records for this task yet. The node uploads one manifest per model step; summaries appear here after the first step.",
                        fontSize = 12.sp,
                        color = AppOnSurfaceVariant,
                        lineHeight = 17.sp,
                    )
                }
            } else {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        text = "${summaries.size} manifest record${if (summaries.size == 1) "" else "s"} · newest first",
                        fontSize = 12.sp,
                        fontWeight = FontWeight.Medium,
                        color = AppOnSurfaceVariant,
                        modifier = Modifier.weight(1f),
                    )
                    Text(
                        text = "updated ${Formatters.formatClockTime(updatedAt)}",
                        fontSize = 11.sp,
                        color = AppOnSurfaceVariant,
                    )
                }
                if (loading) {
                    LoadingRow("Loading more audit summaries…")
                }
                Spacer(Modifier.height(4.dp))
                for (summary in summaries) {
                    ContextManifestCard(summary)
                    Spacer(Modifier.height(8.dp))
                }
                val notice = ContextAudit.boundedNotice(
                    loadedCount = summaries.size,
                    pagesLoaded = pagesLoaded,
                    hasMore = hasMore,
                    canLoadMore = canLoadMore,
                )
                if (notice != null) {
                    ToneBanner(
                        tone = PresentationTone.INFO,
                        title = "Bounded audit view",
                        message = notice,
                    )
                    Spacer(Modifier.height(6.dp))
                }
                if (canLoadMore) {
                    OutlinedButton(
                        onClick = onLoadMore,
                        enabled = !busy,
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Text(if (loading) "Loading more…" else "Load more")
                    }
                }
            }
        }
        Spacer(Modifier.height(6.dp))
        Text(
            text = "Summaries only: goal version, run/command ids, plan ref, P0 and manifest digests, token estimate, renderer, counts and timestamps. " +
                "Raw manifest evidence refs/contents, cookies and tokens are never displayed. " +
                "Q6 follows task read authorization; in trusted deployments the edge/web allowlist must expose GET /api/v1/tasks/{taskId}/context-manifests.",
            fontSize = 11.sp,
            color = AppOnSurfaceVariant,
            lineHeight = 16.sp,
        )
    }
}

@Composable
private fun ContextManifestCard(summary: ContextManifestSummary) {
    Card(
        modifier = Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(10.dp),
        colors = CardDefaults.cardColors(containerColor = AppBackground),
        border = BorderStroke(1.dp, AppOutline),
    ) {
        Column(Modifier.padding(10.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                StatusBadge(text = summary.goalLabel, tone = PresentationTone.INFO)
                if (summary.tokenEstimateText != "not reported") {
                    Spacer(Modifier.width(6.dp))
                    StatusBadge(text = summary.tokenEstimateText, tone = PresentationTone.NEUTRAL)
                }
            }
            Spacer(Modifier.height(6.dp))
            KeyValueRow("Manifest id", summary.manifestId.ifEmpty { "—" }, mono = true)
            KeyValueRow("Run", summary.runId.ifEmpty { "—" }, mono = true)
            summary.commandId?.let { KeyValueRow("Command", it, mono = true) }
            KeyValueRow("Plan ref", summary.planRef.ifEmpty { "—" })
            summary.renderer?.let { KeyValueRow("Renderer", it) }
            KeyValueRow("P0 digest", summary.p0Digest.ifEmpty { "—" }, mono = true)
            KeyValueRow("Manifest digest", summary.manifestDigest.ifEmpty { "—" }, mono = true)
            KeyValueRow("Token estimate", summary.tokenEstimateText)
            KeyValueRow("Counts", summary.countsText)
            KeyValueRow("Recorded", summary.createdAt.ifEmpty { "—" }, mono = true)
        }
    }
}
