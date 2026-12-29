package com.agentconsistency.nodeclient.android.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.agentconsistency.nodeclient.core.logic.GoalRevisionDraft
import com.agentconsistency.nodeclient.core.logic.GoalRevisionPlanner
import com.agentconsistency.nodeclient.core.logic.GoalRevisionResult
import com.agentconsistency.nodeclient.core.logic.MutationFailure
import com.agentconsistency.nodeclient.core.logic.PresentationTone
import com.agentconsistency.nodeclient.core.logic.TaskPresentation
import com.agentconsistency.nodeclient.core.models.GoalParseException
import com.agentconsistency.nodeclient.core.models.GoalText
import com.agentconsistency.nodeclient.core.state.ClientUiState

/**
 * P3 goal revision editor for HOLDING / WAITING_DECISION tasks.
 *
 * Prefills the current goal (without the old digest), expected task revision,
 * parent goal version and a suggested reason (when a REPLAN /
 * REQUEST_REVISION correction decision suggests one). Conflict responses
 * (`REV_CONFLICT`, `GOAL_VERSION_CONFLICT`, `INVALID_TASK_STATE`, `KEY_REUSED`)
 * are shown as notices; the controller refreshes the task and the editor syncs
 * only the rev/parent snapshot guards, never overwriting the user's draft goal
 * text or reason. Draft fields are also never overwritten by background
 * refreshes. No local "revised" state is shown before the server accepts.
 */
@Composable
fun ReviseGoalScreen(
    state: ClientUiState,
    taskId: String,
    onRefresh: () -> Unit,
    onSubmit: (GoalRevisionDraft, (GoalRevisionResult) -> Unit) -> Unit,
    onReviseSuccess: () -> Unit,
    onBack: () -> Unit,
) {
    val task = state.taskDetail?.takeIf { it.taskId == taskId }
    val detailError = state.detailError
    val isLoadingDetail = state.isLoadingDetail
    val goalRevisionInFlight = state.goalRevisionInFlight
    var draft by remember { mutableStateOf<GoalRevisionDraft?>(null) }
    var initializedTaskID by remember { mutableStateOf<String?>(null) }
    var issues by remember { mutableStateOf<List<String>>(emptyList()) }
    var failure by remember { mutableStateOf<MutationFailure?>(null) }
    var failureNotice by remember { mutableStateOf<String?>(null) }
    var submitting by remember { mutableStateOf(false) }
    var attempted by remember { mutableStateOf(false) }

    // Initialize once per task; later task refreshes must not overwrite the draft.
    LaunchedEffect(taskId, task?.taskId) {
        if (task != null && initializedTaskID != task.taskId) {
            draft = GoalRevisionDraft.fromTask(task)
            initializedTaskID = task.taskId
            issues = emptyList()
            failure = null
            failureNotice = null
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(start = 12.dp, end = 12.dp, top = 8.dp, bottom = 32.dp),
    ) {
        Text(
            text = "Revise goal (P3)",
            style = MaterialTheme.typography.titleMedium,
            fontWeight = FontWeight.SemiBold,
        )
        Text(
            text = "P3 sends the full replacement goal with expectedTaskRev, parentGoalVersion and a required reason. The server rejects stale snapshots with REV_CONFLICT / GOAL_VERSION_CONFLICT; this screen refreshes the task and shows the conflict instead of applying anything locally.",
            fontSize = 12.sp,
            color = AppOnSurfaceVariant,
            lineHeight = 17.sp,
        )
        Spacer(Modifier.height(10.dp))

        if (task == null) {
            if (detailError != null) {
                ToneBanner(
                    tone = PresentationTone.ERROR,
                    title = "Could not load task",
                    message = detailError,
                    actionLabel = "Retry",
                    onAction = onRefresh,
                )
                Spacer(Modifier.height(8.dp))
            }
            if (isLoadingDetail || detailError == null) {
                SectionCard { LoadingRow("Loading task snapshot…") }
            }
            Spacer(Modifier.height(8.dp))
            OutlinedButton(onClick = onBack) { Text("Back") }
            return
        }

        val current = draft
        if (current == null) {
            SectionCard { LoadingRow("Preparing goal revision draft…") }
            return
        }

        val canRevise = GoalRevisionPlanner.canRevise(task)
        val snapshotStale = current.expectedTaskRev.trim() != task.rev ||
            current.parentGoalVersion.trim() != task.goalVersion
        val busy = submitting || goalRevisionInFlight

        if (failure != null) {
            ToneBanner(
                tone = PresentationTone.ERROR,
                title = failure!!.title,
                message = listOfNotNull(
                    failure!!.message,
                    failure!!.hint?.let { "— $it" },
                ).joinToString(" "),
                onDismiss = { failure = null },
                modifier = Modifier.padding(bottom = 8.dp),
            )
        }
        if (failureNotice != null) {
            ToneBanner(
                tone = PresentationTone.INFO,
                title = "Snapshot updated after refresh",
                message = failureNotice!!,
                onDismiss = { failureNotice = null },
                modifier = Modifier.padding(bottom = 8.dp),
            )
        }
        if (attempted && issues.isNotEmpty()) {
            ToneBanner(
                tone = PresentationTone.WARNING,
                title = "Check the form",
                message = issues.joinToString("\n") { "• $it" },
                modifier = Modifier.padding(bottom = 8.dp),
            )
        }

        SectionCard(title = "Task snapshot") {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    text = task.taskId,
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.SemiBold,
                    modifier = Modifier.weight(1f),
                )
                StatusBadge(
                    text = task.phaseValue?.displayName ?: task.phase,
                    tone = TaskPresentation.phaseTone(task.phase),
                )
            }
            Spacer(Modifier.height(6.dp))
            KeyValueRow("Current", "rev ${task.rev} · goal v${task.goalVersion}")
            if (!canRevise) {
                Spacer(Modifier.height(6.dp))
                ToneBanner(
                    tone = PresentationTone.WARNING,
                    title = "Revision not available",
                    message = GoalRevisionPlanner.unavailableReason(task)
                        ?: "Goal revision requires HOLDING or WAITING_DECISION (current phase ${task.phase}).",
                )
            }
            if (snapshotStale) {
                Spacer(Modifier.height(6.dp))
                ToneBanner(
                    tone = PresentationTone.WARNING,
                    title = "Task snapshot changed",
                    message = "Task is now rev ${task.rev} · goal v${task.goalVersion} · phase ${task.phase}. " +
                        "Your draft expects rev ${current.expectedTaskRev} / parent v${current.parentGoalVersion}; " +
                        "the server will reject it as a conflict. Sync the snapshot (your goal and reason are kept) or reset the goal to the current version.",
                )
                Spacer(Modifier.height(6.dp))
                Column {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        OutlinedButton(
                            onClick = { draft = GoalRevisionPlanner.syncSnapshotAfterConflict(current, task) },
                            enabled = !busy,
                        ) { Text("Sync snapshot") }
                        Spacer(Modifier.width(8.dp))
                        TextButton(onClick = onRefresh, enabled = !busy) { Text("Refresh task") }
                    }
                    OutlinedButton(
                        onClick = { draft = GoalRevisionPlanner.resetGoalFromTask(current, task) },
                        enabled = !busy,
                    ) { Text("Reset goal to current") }
                }
            }
            Spacer(Modifier.height(6.dp))
            OutlinedTextField(
                value = current.expectedTaskRev,
                onValueChange = { draft = current.copy(expectedTaskRev = it) },
                label = { Text("Expected task rev") },
                modifier = Modifier.fillMaxWidth(),
                singleLine = true,
                enabled = canRevise && !busy,
            )
            OutlinedTextField(
                value = current.parentGoalVersion,
                onValueChange = { draft = current.copy(parentGoalVersion = it) },
                label = { Text("Parent goal version") },
                modifier = Modifier.fillMaxWidth(),
                singleLine = true,
                enabled = canRevise && !busy,
            )
            Text(
                text = "These two values guard against revising a stale snapshot. Changing them manually is allowed; the server performs the authoritative check.",
                fontSize = 11.sp,
                color = AppOnSurfaceVariant,
                lineHeight = 16.sp,
            )
        }

        Spacer(Modifier.height(10.dp))
        SectionCard(title = "Reason") {
            OutlinedTextField(
                value = current.reason,
                onValueChange = { draft = current.copy(reason = it) },
                label = { Text("Reason (required)") },
                modifier = Modifier.fillMaxWidth(),
                minLines = 2,
                enabled = canRevise && !busy,
            )
            Text(
                text = "A reason is required for P3 and is recorded on the goal version and task events. A REPLAN / REQUEST_REVISION correction decision prefills a suggestion that you can edit.",
                fontSize = 11.sp,
                color = AppOnSurfaceVariant,
                lineHeight = 16.sp,
            )
        }

        Spacer(Modifier.height(10.dp))
        SectionCard(title = "Revised goal (full replacement JSON)") {
            Row(verticalAlignment = Alignment.CenterVertically) {
                OutlinedButton(
                    onClick = { draft = GoalRevisionPlanner.resetGoalFromTask(current, task) },
                    enabled = !busy,
                ) { Text("Reset to current goal") }
                Spacer(Modifier.width(8.dp))
                OutlinedButton(
                    onClick = {
                        try {
                            val parsed = GoalText.parse(current.goalText)
                            draft = current.copy(goalText = GoalText.prettyJson(parsed))
                        } catch (error: GoalParseException) {
                            issues = listOf(error.message ?: "Goal JSON is invalid.")
                            attempted = true
                        }
                    },
                    enabled = !busy,
                ) { Text("Format JSON") }
            }
            OutlinedButton(
                onClick = { draft = current.copy(goalText = GoalText.prettyJson(GoalText.sample())) },
                enabled = !busy,
            ) { Text("Sample goal") }
            Spacer(Modifier.height(6.dp))
            OutlinedTextField(
                value = current.goalText,
                onValueChange = { draft = current.copy(goalText = it) },
                label = { Text("goal") },
                modifier = Modifier.fillMaxWidth(),
                minLines = 12,
                textStyle = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
                enabled = canRevise && !busy,
            )
            Text(
                text = "Required: instructionRef, allow, deny, acceptanceRefs, sourceRefs. The coordinator validates the full goal again; P0 terms must never be dropped from the replacement. The old goal digest is stripped from the prefilled draft.",
                fontSize = 11.sp,
                color = AppOnSurfaceVariant,
                lineHeight = 16.sp,
            )
        }

        Spacer(Modifier.height(10.dp))
        SectionCard(title = "Effect of P3") {
            Text(
                text = "A successful revision raises goalVersion, closes the current run, expires in-flight commands, supersedes pending approvals and queues a new START_RUN command. The task moves to QUEUED; the node then claims the command and starts a new run/epoch. Nothing is marked revised until the server accepts and the task is refreshed, and no new run is claimed started until the refreshed task shows the node-claimed run/epoch.",
                fontSize = 12.sp,
                color = AppOnSurfaceVariant,
                lineHeight = 17.sp,
            )
        }

        Spacer(Modifier.height(12.dp))
        Button(
            onClick = {
                attempted = true
                failure = null
                failureNotice = null
                val validation = GoalRevisionPlanner.validate(task, current)
                if (validation.isNotEmpty()) {
                    issues = validation
                    return@Button
                }
                issues = emptyList()
                submitting = true
                onSubmit(current) { result ->
                    submitting = false
                    when (result) {
                        is GoalRevisionResult.Success -> onReviseSuccess()

                        is GoalRevisionResult.Failure -> {
                            failure = result.failure
                            val refreshed = result.refreshedTask
                            if (refreshed != null && refreshed.taskId == taskId) {
                                draft = GoalRevisionPlanner.syncSnapshotAfterConflict(current, refreshed)
                                failureNotice = "Task refreshed to rev ${refreshed.rev} · goal v${refreshed.goalVersion} · phase ${refreshed.phase}. " +
                                    "The snapshot guards were updated; your draft goal and reason were kept. Review and submit again."
                            }
                        }
                    }
                }
            },
            enabled = canRevise && !busy,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text(
                when {
                    submitting || goalRevisionInFlight -> "Submitting revision…"
                    else -> "Revise goal (P3)"
                },
            )
        }
        if (!canRevise) {
            Spacer(Modifier.height(6.dp))
            Text(
                text = "Submit is disabled because the task is ${task.phase}; goal revision requires HOLDING or WAITING_DECISION.",
                fontSize = 12.sp,
                color = toneColors(PresentationTone.WARNING).content,
            )
        }
        Spacer(Modifier.height(6.dp))
        TextButton(onClick = onBack, enabled = !busy) { Text("Back to task") }
    }
}
