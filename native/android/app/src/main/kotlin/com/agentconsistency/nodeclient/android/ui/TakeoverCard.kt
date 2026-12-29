package com.agentconsistency.nodeclient.android.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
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
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.agentconsistency.nodeclient.core.logic.ControlPlanner
import com.agentconsistency.nodeclient.core.logic.PresentationTone
import com.agentconsistency.nodeclient.core.logic.TakeoverPlanner
import com.agentconsistency.nodeclient.core.logic.TakeoverRecordParser
import com.agentconsistency.nodeclient.core.logic.TakeoverTargetPicker
import com.agentconsistency.nodeclient.core.models.NodeInfo
import com.agentconsistency.nodeclient.core.models.TakeoverRecord
import com.agentconsistency.nodeclient.core.models.TakeoverRecordState
import com.agentconsistency.nodeclient.core.models.TakeoverResult
import com.agentconsistency.nodeclient.core.models.TaskDetail
import com.agentconsistency.nodeclient.core.state.ClientUiState

/**
 * Explicit run takeover card (P6 / F25): same-node fork or cross-node
 * workspace bundle relay.
 *
 * - Safe phases `HOLDING`/`WAITING_DECISION`/`AWAITING_ACCEPTANCE` with a known
 *   run/epoch, no in-flight control/steer, no queued/in-progress takeover.
 *   Cross-node progress (`EXPORT_PENDING`/`READY`, `CLAIMED` without a current
 *   run) disables takeover; a historical `CLAIMED`/`FAILED` record does not
 *   block a new takeover once the task is safe again.
 * - Target picker: same-node fork is the default; other project nodes are
 *   offered for cross-node bundle transfer with online/lastSeen, the current
 *   node excluded, offline nodes disabled (unknown online selectable
 *   best-effort) and Refresh nodes. Offline/current-only/no-nodes/fetch-error
 *   states keep same-node usable; the coordinator stays authoritative
 *   (`TARGET_NODE_UNAVAILABLE`).
 * - Adaptive confirmation: same-node fork vs cross-node bundle-relay copy
 *   naming source/target node and status; required checkbox + trimmed reason
 *   (1..1000, no NUL); Cancel closes without sending; a task state change while
 *   open invalidates it. `TARGET_NODE_UNAVAILABLE` closes the dialog, resets
 *   the target to same-node and refreshes task/list/nodes; other failures keep
 *   the dialog/reason for retry.
 * - 202 is queued, not complete: cross-node progress is read from Q1
 *   `latestTakeover` (handled by the read-only progress card); bundle bytes are
 *   never shown; the Run handoff card appears after the target claims the new
 *   run.
 */
@Composable
fun TakeoverCard(
    task: TaskDetail,
    state: ClientUiState,
    onLoadNodes: (String) -> Unit,
    onRequestTakeover: (TaskDetail, String, String?, (TakeoverResult) -> Unit) -> Unit,
) {
    val ui = TakeoverPlanner.evaluate(
        task = task,
        takeoverRequestInFlight = state.takeoverInFlight,
        controlRequestInFlight = state.controlInFlight != null || state.steerInFlight,
        queued = state.takeoverQueued,
    )
    if (!ui.visible) return

    val project = TakeoverTargetPicker.projectId(task, state.projectId)
    val projectNodes = if (state.nodesProjectId == project) state.nodes else emptyList()
    val nodesLoading = state.isLoadingNodes && state.nodesProjectId == project
    val nodesError = if (state.nodesProjectId == project) state.nodesError else null

    var selectedTarget by remember(task.taskId) { mutableStateOf("") }
    var showDialog by remember(task.taskId) { mutableStateOf(false) }
    var dialogReason by remember(task.taskId) { mutableStateOf("") }
    var dialogConfirmed by remember(task.taskId) { mutableStateOf(false) }
    var dialogError by remember(task.taskId) { mutableStateOf<String?>(null) }
    var dialogTarget by remember(task.taskId) { mutableStateOf("") }
    var dialogSignature by remember(task.taskId) { mutableStateOf("") }
    var inlineNotice by remember(task.taskId) { mutableStateOf<String?>(null) }
    val busy = state.takeoverInFlight

    val picker = TakeoverTargetPicker.build(
        task = task,
        nodes = projectNodes,
        loading = nodesLoading,
        error = nodesError,
        requestedTarget = selectedTarget,
        queued = state.takeoverQueued,
        safePhase = ui.safePhase,
        projectIdFallback = state.projectId,
    )

    // Fetch project nodes automatically while the card is in a safe phase.
    LaunchedEffect(task.taskId, project, ui.safePhase, state.nodesProjectId, state.isLoadingNodes) {
        if (ui.safePhase && state.nodesProjectId != project && !state.isLoadingNodes) {
            onLoadNodes(project)
        }
    }

    // Selection persists while safe and resets to same-node after a new run or task switch.
    LaunchedEffect(task.taskId, task.currentRunId) {
        selectedTarget = ""
        inlineNotice = null
    }

    // Drop a stale selection once the refreshed node list marks it offline/removed/current.
    LaunchedEffect(ui.safePhase, nodesLoading, picker.otherNodes, selectedTarget) {
        if (ui.safePhase && !nodesLoading && selectedTarget.isNotEmpty() && picker.selectedTargetNodeId != selectedTarget) {
            selectedTarget = ""
        }
    }

    val dialogSignatureBase = listOf(
        task.rev,
        task.currentRunId ?: "-",
        ControlPlanner.runEpoch(task) ?: "-",
        task.phase,
        task.latestControlCommand?.commandId ?: "-",
        task.latestControlCommand?.status ?: "-",
    ).joinToString("|")
    val signature = "$dialogSignatureBase|${picker.sourceNodeId}|$dialogTarget"
    LaunchedEffect(signature) {
        if (showDialog && !busy && dialogSignature != signature) {
            // The task state changed (or the target list moved) while the confirmation was open.
            showDialog = false
            dialogReason = ""
            dialogConfirmed = false
            dialogError = null
            dialogTarget = ""
            inlineNotice = "The task state changed while the takeover confirmation was open. Reopen takeover and retry."
        }
    }

    val selectorEnabled = ui.available && !showDialog
    val refreshEnabled = ui.safePhase && !nodesLoading && !busy && !showDialog

    SectionCard(title = TakeoverPlanner.CARD_TITLE) {
        Text(
            text = TakeoverPlanner.HINT,
            fontSize = 12.sp,
            color = AppOnSurfaceVariant,
            lineHeight = 17.sp,
        )
        ui.stateText?.let { text ->
            Spacer(Modifier.height(8.dp))
            val colors = toneColors(ui.stateTone)
            Text(
                text = text,
                fontSize = 12.sp,
                color = colors.content,
                lineHeight = 17.sp,
            )
        }
        ui.queuedOutcome?.let { outcome ->
            Spacer(Modifier.height(6.dp))
            ToneBanner(
                tone = outcome.tone,
                title = outcome.title,
                message = outcome.message,
            )
        }
        inlineNotice?.let { notice ->
            Spacer(Modifier.height(6.dp))
            ToneBanner(
                tone = PresentationTone.ERROR,
                title = "Takeover not queued",
                message = notice,
                onDismiss = { inlineNotice = null },
            )
        }

        // Target node picker (same-node default or cross-node bundle relay).
        Spacer(Modifier.height(10.dp))
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            SectionHeader("Target node", modifier = Modifier.weight(1f))
            TextButton(
                onClick = { onLoadNodes(project) },
                enabled = refreshEnabled,
            ) {
                Text(if (nodesLoading) "Loading nodes…" else "Refresh nodes", fontSize = 12.sp)
            }
        }
        Text(
            text = picker.infoText,
            fontSize = 12.sp,
            color = AppOnSurfaceVariant,
            lineHeight = 17.sp,
        )
        if (nodesLoading) {
            LoadingRow("Loading project nodes…")
        }
        if (nodesError != null && ui.safePhase) {
            Spacer(Modifier.height(4.dp))
            ToneBanner(
                tone = PresentationTone.WARNING,
                title = "Project nodes unavailable",
                message = "Project nodes could not be loaded ($nodesError); same-node takeover is still available. Use Refresh nodes to retry.",
            )
        }
        Spacer(Modifier.height(4.dp))
        for (option in picker.options) {
            val selected = picker.selectedTargetNodeId == option.nodeId
            val rowEnabled = selectorEnabled && option.enabled
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .selectable(
                        selected = selected,
                        enabled = rowEnabled,
                        role = Role.RadioButton,
                        onClick = {
                            selectedTarget = option.nodeId
                            inlineNotice = null
                        },
                    )
                    .padding(vertical = 4.dp),
                verticalAlignment = Alignment.Top,
            ) {
                RadioButton(
                    selected = selected,
                    onClick = null,
                    enabled = rowEnabled,
                )
                Spacer(Modifier.width(6.dp))
                Column(Modifier.weight(1f)) {
                    Text(
                        text = option.label,
                        fontSize = 12.sp,
                        fontWeight = if (selected) FontWeight.Medium else FontWeight.Normal,
                        color = if (rowEnabled || selected) {
                            androidx.compose.material3.MaterialTheme.colorScheme.onSurface
                        } else {
                            AppOnSurfaceVariant
                        },
                        lineHeight = 17.sp,
                    )
                }
            }
        }
        if (picker.otherNodeCount == 0 && !nodesLoading && nodesError == null && ui.safePhase) {
            // Info text already explains no other nodes; keep the picker compact.
        }

        Spacer(Modifier.height(8.dp))
        Button(
            onClick = {
                inlineNotice = null
                dialogError = null
                dialogReason = ""
                dialogConfirmed = false
                val chosenTarget = picker.selectedTargetNodeId
                dialogTarget = chosenTarget
                dialogSignature = "$dialogSignatureBase|${picker.sourceNodeId}|$chosenTarget"
                showDialog = true
            },
            enabled = ui.available && !showDialog,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text("Take over run (new thread)")
        }
        if (state.takeoverInFlight) {
            LoadingRow("Queuing takeover…")
        }
    }

    if (showDialog) {
        val targetNode: NodeInfo? = picker.otherNodes.firstOrNull { it.nodeId == dialogTarget }
        val sourceNode = picker.sourceNodeId
        val cross = dialogTarget.isNotEmpty()
        val confirmText = takeoverConfirmText(
            task = task,
            targetNodeId = dialogTarget,
            targetNode = targetNode,
            sourceNodeId = sourceNode,
        )
        AlertDialog(
            onDismissRequest = {
                if (!busy) {
                    showDialog = false
                    dialogReason = ""
                    dialogConfirmed = false
                    dialogError = null
                    dialogTarget = ""
                }
            },
            title = { Text(if (cross) "Confirm cross-node takeover" else "Confirm run takeover") },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState())) {
                    Text(text = confirmText, fontSize = 13.sp, lineHeight = 18.sp)
                    Spacer(Modifier.height(8.dp))
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clickable(enabled = !busy) { dialogConfirmed = !dialogConfirmed },
                        verticalAlignment = Alignment.Top,
                    ) {
                        Checkbox(
                            checked = dialogConfirmed,
                            onCheckedChange = { if (!busy) dialogConfirmed = it },
                            enabled = !busy,
                        )
                        Spacer(Modifier.width(4.dp))
                        Text(
                            text = "I understand this queues a new run on the same node, supersedes pending approvals, expires in-flight " +
                                "controls, keeps the goal unchanged, and is not complete until the node claims the new START_RUN. " +
                                "For cross-node takeover the target node runs the new run after the workspace bundle relay.",
                            fontSize = 12.sp,
                            lineHeight = 17.sp,
                            modifier = Modifier.padding(top = 10.dp),
                        )
                    }
                    Spacer(Modifier.height(8.dp))
                    OutlinedTextField(
                        value = dialogReason,
                        onValueChange = { value ->
                            if (value.length <= TakeoverPlanner.MAX_REASON_LENGTH) {
                                dialogReason = value
                                if (dialogError != null) dialogError = null
                            }
                        },
                        label = { Text("Takeover reason (required, max ${TakeoverPlanner.MAX_REASON_LENGTH} characters)") },
                        enabled = !busy,
                        minLines = 2,
                        maxLines = 4,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    Text(
                        text = "${dialogReason.length} / ${TakeoverPlanner.MAX_REASON_LENGTH}",
                        fontSize = 11.sp,
                        color = AppOnSurfaceVariant,
                        modifier = Modifier.padding(top = 2.dp),
                    )
                    dialogError?.let { error ->
                        Spacer(Modifier.height(6.dp))
                        Text(
                            text = error,
                            fontSize = 12.sp,
                            color = toneColors(PresentationTone.ERROR).content,
                            lineHeight = 17.sp,
                        )
                    }
                    if (busy) {
                        LoadingRow("Queuing takeover…")
                    }
                }
            },
            confirmButton = {
                Button(
                    onClick = {
                        if (!dialogConfirmed) {
                            dialogError = "Confirm the takeover checkbox before sending; no takeover was queued."
                            return@Button
                        }
                        val check = TakeoverPlanner.validateReason(dialogReason)
                        if (check.error != null) {
                            dialogError = check.error
                            return@Button
                        }
                        dialogError = null
                        onRequestTakeover(task, dialogReason, dialogTarget.takeIf { it.isNotEmpty() }) { result ->
                            when (result) {
                                is TakeoverResult.Success -> {
                                    showDialog = false
                                    dialogReason = ""
                                    dialogConfirmed = false
                                    dialogError = null
                                    dialogTarget = ""
                                    inlineNotice = null
                                }

                                is TakeoverResult.Failure -> {
                                    val message = listOfNotNull(
                                        result.failure.message.takeIf { it.isNotBlank() },
                                        result.failure.hint?.takeIf { it.isNotBlank() }?.let { "— $it" },
                                    ).joinToString(" ")
                                    if (result.failure.code == "TARGET_NODE_UNAVAILABLE") {
                                        // Refresh task/list/nodes happens in the controller;
                                        // close and reset the selection to same-node deliberately.
                                        showDialog = false
                                        dialogReason = ""
                                        dialogConfirmed = false
                                        dialogError = null
                                        dialogTarget = ""
                                        selectedTarget = ""
                                        inlineNotice = message
                                    } else {
                                        dialogError = message
                                    }
                                }
                            }
                        }
                    },
                    enabled = !busy,
                ) {
                    Text("Queue takeover")
                }
            },
            dismissButton = {
                TextButton(
                    onClick = {
                        if (!busy) {
                            showDialog = false
                            dialogReason = ""
                            dialogConfirmed = false
                            dialogError = null
                            dialogTarget = ""
                        }
                    },
                    enabled = !busy,
                ) {
                    Text("Cancel")
                }
            },
        )
    }
}

/** Adaptive confirmation copy for same-node fork vs cross-node bundle relay. */
internal fun takeoverConfirmText(
    task: TaskDetail,
    targetNodeId: String,
    targetNode: NodeInfo?,
    sourceNodeId: String,
): String {
    val runId = task.currentRunId ?: "?"
    val epoch = ControlPlanner.runEpoch(task) ?: "?"
    val goal = task.goalVersion.ifBlank { "?" }
    if (targetNodeId.isNotEmpty()) {
        val source = sourceNodeId.ifBlank { "the current node" }
        val targetNote = if (targetNode != null) {
            " (${TakeoverTargetPicker.statusLabel(targetNode.online)}, last seen ${targetNode.lastSeen.ifBlank { "—" }})"
        } else {
            " (not in the loaded project node list; the coordinator will validate availability)"
        }
        return "Take over run $runId (epoch $epoch) from source node $source to target node $targetNodeId$targetNote?\n\n" +
            "This closes the current run and queues a CROSS-NODE takeover (F25 same-subject binding): source node $source exports " +
            "the workspace as a bundle, uploads it to the coordinator relay, and target node $targetNodeId imports it before starting " +
            "a NEW run/thread. The workspace is preserved via this bundle relay (not a same-node fork). The goal version stays v$goal " +
            "unchanged; pending approvals are superseded and in-flight controls are expired; only the task creator (same subject) may " +
            "take over. Bundle bytes and archives are never shown in the app.\n\n" +
            "Takeover is not complete until target node $targetNodeId claims the new START_RUN — the task becomes QUEUED and progress " +
            "is reported as EXPORT_PENDING → READY → CLAIMED; if export, upload/import or claim fails the task becomes BLOCKED " +
            "fail-closed. This is not done, cancelled or approved.\n\n" +
            "Confirm with the checkbox and a reason to queue the cross-node takeover."
    }
    return "Take over run $runId (epoch $epoch) on the same node?\n\n" +
        "This closes the current run and queues a NEW run/thread on the same node as a fork of the current workspace (no workspace " +
        "bundle export; the default same-node path needs no target-node picker). The workspace is preserved via the node's " +
        "fork/handoff; the goal version stays v$goal unchanged; pending approvals are superseded and in-flight controls are expired. " +
        "Only the task creator (same subject) may take over (F25); cross-node takeover is available by selecting another online target " +
        "node above. Takeover is not complete until the node claims the new START_RUN — the task becomes QUEUED, not done, cancelled " +
        "or approved.\n\n" +
        "Confirm with the checkbox and a reason to queue the takeover."
}

/**
 * Read-only Q1 `latestTakeover` progress card (cross-node takeovers; absent for
 * same-node/no takeover). Hidden when absent; malformed data shows a warning
 * and no fields; bundle bytes/archives and unknown raw fields are never shown.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun TakeoverStatusCard(task: TaskDetail) {
    val state = remember(task.taskId, task.latestTakeover) { TakeoverRecordParser.decode(task) }
    if (state is TakeoverRecordState.Absent) return
    SectionCard(title = "Takeover progress (read-only)") {
        Text(
            text = TakeoverRecordParser.ADVISORY_NOTE,
            fontSize = 12.sp,
            color = AppOnSurfaceVariant,
            lineHeight = 17.sp,
        )
        Spacer(Modifier.height(6.dp))
        when (state) {
            is TakeoverRecordState.Absent -> Unit
            is TakeoverRecordState.Malformed -> {
                ToneBanner(
                    tone = PresentationTone.WARNING,
                    title = "Takeover progress unavailable",
                    message = TakeoverRecordParser.malformedMessage(state.reason),
                )
            }

            is TakeoverRecordState.Available -> TakeoverStatusBody(task = task, record = state.record)
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun TakeoverStatusBody(task: TaskDetail, record: TakeoverRecord) {
    val badges = TakeoverRecordParser.badges(record)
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
    ToneBanner(
        tone = TakeoverRecordParser.stateTone(record.state),
        title = "Takeover progress: ${TakeoverRecordParser.stateLabel(record.state)}",
        message = TakeoverRecordParser.stateDetail(record, task.phase),
    )
    val warnings = buildList {
        addAll(record.warnings)
        TakeoverRecordParser.taskMismatchWarning(record, task.taskId)?.let { add(it) }
    }
    if (warnings.isNotEmpty()) {
        Spacer(Modifier.height(6.dp))
        ToneBanner(
            tone = PresentationTone.WARNING,
            title = "Takeover progress notices",
            message = warnings.joinToString("\n") { "• $it" },
        )
    }
    Spacer(Modifier.height(6.dp))
    for (row in TakeoverRecordParser.summaryRows(record)) {
        KeyValueRow(
            label = row.label,
            value = row.value,
            mono = row.label in setOf(
                "takeoverId",
                "fromRunId",
                "toRunId",
                "exportCommandId",
                "startCommandId",
                "bundleDigest",
            ),
        )
    }
}
