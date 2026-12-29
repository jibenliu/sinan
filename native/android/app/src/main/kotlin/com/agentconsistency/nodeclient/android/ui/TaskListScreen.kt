package com.agentconsistency.nodeclient.android.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.agentconsistency.nodeclient.android.Formatters
import com.agentconsistency.nodeclient.core.logic.PresentationTone
import com.agentconsistency.nodeclient.core.logic.TaskPresentation
import com.agentconsistency.nodeclient.core.models.TaskListItem
import com.agentconsistency.nodeclient.core.models.TaskPhase
import com.agentconsistency.nodeclient.core.state.ClientUiState

@Composable
fun TaskListScreen(
    state: ClientUiState,
    onOpenTask: (String) -> Unit,
    onCreate: () -> Unit,
    onRefresh: () -> Unit,
    onSignIn: () -> Unit,
) {
    LazyColumn(
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(start = 12.dp, end = 12.dp, top = 8.dp, bottom = 104.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        item(key = "header") {
            SectionCard(title = "Workspace") {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        KeyValueRow("Identity", state.identitySummary)
                        KeyValueRow("Project", state.projectId)
                        KeyValueRow("Base URL", state.baseUrlString, mono = true)
                        val refreshText = state.activeConfiguration?.let { config ->
                            if (config.autoRefreshEnabled) "every ${config.refreshSeconds}s" else "off"
                        } ?: "not configured"
                        KeyValueRow("Auto-refresh", refreshText)
                        KeyValueRow("Tasks updated", Formatters.formatClockTime(state.tasksUpdatedAt))
                    }
                }
                if (!state.canUseApi && state.isTrustedMode) {
                    Spacer(Modifier.height(8.dp))
                    ToneBanner(
                        tone = PresentationTone.WARNING,
                        title = "Sign in required",
                        message = state.signInPrompt
                            ?: "Sign in through the web login to load tasks and decide approvals.",
                        actionLabel = "Sign in",
                        onAction = onSignIn,
                    )
                }
            }
        }

        state.tasksError?.let { error ->
            item(key = "tasks-error") {
                ToneBanner(
                    tone = PresentationTone.ERROR,
                    title = "Could not load tasks",
                    message = error,
                    actionLabel = if (state.isTrustedMode) "Sign in" else "Retry",
                    onAction = if (state.isTrustedMode) onSignIn else onRefresh,
                )
            }
        }

        if (state.isLoadingTasks && state.tasks.isEmpty()) {
            item(key = "loading") {
                SectionCard { LoadingRow("Loading tasks…") }
            }
        }

        if (state.canUseApi && !state.isLoadingTasks && state.tasks.isEmpty() && state.tasksError == null) {
            item(key = "empty") {
                SectionCard {
                    EmptyState(
                        title = "No tasks yet",
                        message = "Create a task in project ${state.projectId}. The node picks it up, works on it and requests CORRECTION / FINAL approval at the right phase.",
                        actionLabel = "New task",
                        onAction = onCreate,
                    )
                }
            }
        }

        items(state.tasks, key = { it.taskId }) { item ->
            TaskRow(item = item, onClick = { onOpenTask(item.taskId) })
        }
    }
}

@Composable
private fun TaskRow(item: TaskListItem, onClick: () -> Unit) {
    val summary = item.summary
    val phase = summary.phaseValue
    val phaseTone = TaskPresentation.phaseTone(item.phase)
    val pendingText = TaskPresentation.taskListPendingText(item)
    val pendingTone = when {
        item.hasActionableApproval -> PresentationTone.PENDING
        item.pendingApprovals == null -> PresentationTone.WARNING
        (item.pendingApprovalCount ?: 0) > 0 -> PresentationTone.INFO
        else -> PresentationTone.NEUTRAL
    }
    Card(
        modifier = Modifier
            .fillMaxWidth()
            .clickable(onClick = onClick),
        shape = androidx.compose.foundation.shape.RoundedCornerShape(14.dp),
        colors = CardDefaults.cardColors(containerColor = AppSurface),
        border = androidx.compose.foundation.BorderStroke(1.dp, AppOutline),
    ) {
        Column(Modifier.padding(14.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    text = summary.taskId,
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.SemiBold,
                    modifier = Modifier.weight(1f),
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Spacer(Modifier.width(8.dp))
                StatusBadge(text = phase?.displayName ?: item.phase, tone = phaseTone)
            }
            Spacer(Modifier.height(6.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                StatusBadge(text = pendingText, tone = pendingTone)
            }
            Spacer(Modifier.height(8.dp))
            Row {
                Text(
                    text = "goal v${summary.goalVersion} · rev ${item.rev}",
                    fontSize = 12.sp,
                    color = AppOnSurfaceVariant,
                    modifier = Modifier.weight(1f),
                )
                Text(
                    text = "updated ${Formatters.formatIsoTime(summary.updatedAt)}",
                    fontSize = 11.sp,
                    color = AppOnSurfaceVariant,
                )
            }
            if (item.approvalsUnavailableReason != null) {
                Spacer(Modifier.height(4.dp))
                Text(
                    text = "Approvals unavailable: ${item.approvalsUnavailableReason}",
                    fontSize = 11.sp,
                    color = toneColors(PresentationTone.WARNING).content,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            if (summary.currentRunId != null) {
                Spacer(Modifier.height(4.dp))
                Text(
                    text = "run ${summary.currentRunId} · creator ${summary.creator.ifEmpty { "—" }}",
                    fontSize = 11.sp,
                    color = AppOnSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
    }
}
