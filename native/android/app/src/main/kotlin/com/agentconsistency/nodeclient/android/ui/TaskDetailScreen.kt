package com.agentconsistency.nodeclient.android.ui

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
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.agentconsistency.nodeclient.android.Formatters
import com.agentconsistency.nodeclient.core.logic.ApprovalChoiceOption
import com.agentconsistency.nodeclient.core.logic.ApprovalPlanner
import com.agentconsistency.nodeclient.core.logic.ControlKind
import com.agentconsistency.nodeclient.core.logic.ControlOption
import com.agentconsistency.nodeclient.core.logic.ControlPlanner
import com.agentconsistency.nodeclient.core.logic.GoalRevisionPlanner
import com.agentconsistency.nodeclient.core.logic.OutputApplyPresentation
import com.agentconsistency.nodeclient.core.logic.OutputReceiptPresentation
import com.agentconsistency.nodeclient.core.logic.PresentationTone
import com.agentconsistency.nodeclient.core.logic.SafeText
import com.agentconsistency.nodeclient.core.logic.SteerPlanner
import com.agentconsistency.nodeclient.core.logic.SteerResult
import com.agentconsistency.nodeclient.core.logic.TaskPresentation
import com.agentconsistency.nodeclient.core.logic.TaskWebLinks
import com.agentconsistency.nodeclient.core.models.TakeoverResult
import com.agentconsistency.nodeclient.core.models.Approval
import com.agentconsistency.nodeclient.core.models.Goal
import com.agentconsistency.nodeclient.core.models.GoalClause
import com.agentconsistency.nodeclient.core.models.TaskDetail
import com.agentconsistency.nodeclient.core.state.ClientUiState

@Composable
fun TaskDetailScreen(
    state: ClientUiState,
    onRefresh: () -> Unit,
    onDecide: (Approval, String, String?) -> Unit,
    onControl: (TaskDetail, ControlKind, String?, Boolean) -> Unit,
    onRetryOutputApply: (TaskDetail) -> Unit,
    onDismissDecision: () -> Unit,
    onDismissControl: () -> Unit,
    onReviseGoal: () -> Unit,
    onDismissGoalBanner: () -> Unit,
    onSendSteer: (TaskDetail, String, String?, (SteerResult) -> Unit) -> Unit,
    onDismissSteerBanner: () -> Unit,
    onRequestTakeover: (TaskDetail, String, String?, (TakeoverResult) -> Unit) -> Unit,
    onDismissTakeoverBanner: () -> Unit,
    onLoadTakeoverNodes: (String) -> Unit,
    onRefreshContextManifests: () -> Unit,
    onLoadMoreContextManifests: () -> Unit,
    onSignIn: () -> Unit,
) {
    val task = state.taskDetail
    val decisionBanner = state.decisionBanner
    val controlBanner = state.controlBanner
    val steerBanner = state.steerBanner
    val takeoverBanner = state.takeoverBanner
    val goalBanner = state.goalBanner
    val detailError = state.detailError
    val isLoadingDetail = state.isLoadingDetail
    var pendingDecision by remember { mutableStateOf<Pair<Approval, ApprovalChoiceOption>?>(null) }
    var pendingControl by remember { mutableStateOf<Pair<TaskDetail, ControlOption>?>(null) }
    var webLinkError by remember { mutableStateOf<String?>(null) }
    val uriHandler = LocalUriHandler.current
    val webConsoleOrigin = state.activeConfiguration?.baseUrl?.origin ?: state.baseUrlString
    val evidenceWebUrl = task?.let { current ->
        runCatching {
            TaskWebLinks.evidenceUrl(
                origin = webConsoleOrigin,
                projectId = current.projectId.trim().ifEmpty { state.projectId },
                taskId = current.taskId,
            )
        }.getOrNull()
    }

    LazyColumn(
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(start = 12.dp, end = 12.dp, top = 8.dp, bottom = 32.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        if (decisionBanner != null) {
            item(key = "decision-banner") {
                ToneBanner(
                    tone = decisionBanner.tone,
                    title = decisionBanner.title,
                    message = decisionBanner.message,
                    onDismiss = onDismissDecision,
                )
            }
        }
        if (controlBanner != null) {
            item(key = "control-banner") {
                ToneBanner(
                    tone = controlBanner.tone,
                    title = controlBanner.title,
                    message = controlBanner.message,
                    onDismiss = onDismissControl,
                )
            }
        }
        if (steerBanner != null) {
            item(key = "steer-banner") {
                ToneBanner(
                    tone = steerBanner.tone,
                    title = steerBanner.title,
                    message = steerBanner.message,
                    onDismiss = onDismissSteerBanner,
                )
            }
        }
        if (takeoverBanner != null) {
            item(key = "takeover-banner") {
                ToneBanner(
                    tone = takeoverBanner.tone,
                    title = takeoverBanner.title,
                    message = takeoverBanner.message,
                    onDismiss = onDismissTakeoverBanner,
                )
            }
        }
        if (goalBanner != null) {
            item(key = "goal-banner") {
                ToneBanner(
                    tone = goalBanner.tone,
                    title = goalBanner.title,
                    message = goalBanner.message,
                    onDismiss = onDismissGoalBanner,
                )
            }
        }

        if (task == null) {
            if (state.isTrustedMode && state.needsSignIn) {
                item(key = "signin") {
                    ToneBanner(
                        tone = PresentationTone.WARNING,
                        title = "Sign in required",
                        message = state.signInPrompt
                            ?: "Sign in through the web login to load this task.",
                        actionLabel = "Sign in",
                        onAction = onSignIn,
                    )
                }
            }
            if (detailError != null) {
                item(key = "detail-error") {
                    ToneBanner(
                        tone = PresentationTone.ERROR,
                        title = "Could not load task",
                        message = detailError,
                        actionLabel = "Retry",
                        onAction = onRefresh,
                    )
                }
            }
            if (isLoadingDetail) {
                item(key = "detail-loading") {
                    SectionCard { LoadingRow("Loading task detail…") }
                }
            }
            if (!isLoadingDetail && detailError == null && !state.needsSignIn) {
                item(key = "detail-empty") {
                    SectionCard {
                        EmptyState(
                            title = "Task not loaded",
                            message = "Refresh to load the current task projection.",
                            actionLabel = "Refresh",
                            onAction = onRefresh,
                        )
                    }
                }
            }
            return@LazyColumn
        }

        val guidance = TaskPresentation.guidance(task)
        item(key = "guidance") {
            ToneBanner(tone = guidance.tone, title = guidance.title, message = guidance.message)
        }

        if (detailError != null) {
            item(key = "stale-detail-error") {
                ToneBanner(
                    tone = PresentationTone.WARNING,
                    title = "Showing last loaded task",
                    message = detailError,
                    actionLabel = "Retry",
                    onAction = onRefresh,
                )
            }
        }

        OutputReceiptPresentation.guidance(task)?.let { output ->
            item(key = "output-receipt") {
                val overview = remember(webConsoleOrigin, task.projectId, task.taskId) {
                    runCatching {
                        TaskWebLinks.taskUrl(webConsoleOrigin, task.projectId, task.taskId, "overview")
                    }.getOrNull()
                }
                var openFailed by remember(overview) { mutableStateOf(false) }
                ToneBanner(
                    tone = output.tone, title = output.title,
                    message = if (openFailed) output.message + " Could not open the browser." else output.message,
                    actionLabel = "Check in Web console",
                    onAction = overview?.let { url ->
                        { openFailed = runCatching { uriHandler.openUri(url) }.isFailure }
                    },
                )
            }
        }

        OutputApplyPresentation.guidance(task)?.let { apply ->
            item(key = "output-apply") {
                val canRetry = apply.retryAvailable && !state.outputApplyRetryInFlight
                ToneBanner(
                    tone = apply.tone,
                    title = apply.title,
                    message = apply.message,
                    actionLabel = if (canRetry) "Retry apply" else null,
                    onAction = if (canRetry) {
                        { onRetryOutputApply(task) }
                    } else {
                        null
                    },
                )
            }
        }

        item(key = "header") {
            SectionCard(title = "Task") {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        text = task.taskId,
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.SemiBold,
                        modifier = Modifier.weight(1f),
                    )
                    StatusBadge(
                        text = task.phaseValue?.displayName ?: task.phase,
                        tone = TaskPresentation.phaseTone(task.phase),
                    )
                }
                Spacer(Modifier.height(8.dp))
                KeyValueRow("Goal version", task.goalVersion)
                KeyValueRow("Task rev", task.rev)
                KeyValueRow("Current run", task.currentRunId ?: "—")
                KeyValueRow("Run epoch", task.currentRunEpoch ?: "—")
                KeyValueRow("Creator", task.creator.ifEmpty { "—" })
                KeyValueRow("Client task id", task.clientTaskId.ifEmpty { "—" }, mono = true)
                KeyValueRow("Delivery", task.deliveryType?.trim()?.takeIf { it.isNotEmpty() } ?: "code (default)")
                KeyValueRow("Workspace", task.workspaceMode?.trim()?.takeIf { it.isNotEmpty() } ?: "auto (default)")
                KeyValueRow("Session", task.developmentSession?.trim()?.takeIf { it.isNotEmpty() } ?: "—")
                KeyValueRow("Loaded", Formatters.formatClockTime(state.detailUpdatedAt))
            }
        }

        item(key = "handoff") {
            RunHandoffCard(task = task)
        }

        item(key = "goal-revision") {
            GoalRevisionCard(task = task, state = state, onReviseGoal = onReviseGoal)
        }

        item(key = "controls") {
            TaskControlsCard(
                task = task,
                state = state,
                onChoose = { option -> pendingControl = task to option },
            )
        }

        item(key = "takeover") {
            TakeoverCard(
                task = task,
                state = state,
                onLoadNodes = onLoadTakeoverNodes,
                onRequestTakeover = onRequestTakeover,
            )
        }

        item(key = "takeover-status") {
            TakeoverStatusCard(task = task)
        }

        item(key = "steer") {
            SteerCard(
                task = task,
                state = state,
                onSendSteer = onSendSteer,
            )
        }

        item(key = "approvals") {
            ApprovalsCard(
                task = task,
                decisionInFlight = state.decisionInFlight,
                onChoose = { approval, option -> pendingDecision = approval to option },
            )
        }

        item(key = "latest-control") {
            LatestControlCard(task = task)
        }

        item(key = "context-audit") {
            ContextAuditSection(
                state = state,
                taskId = task.taskId,
                onRefresh = onRefreshContextManifests,
                onLoadMore = onLoadMoreContextManifests,
            )
        }

        item(key = "web-evidence") {
            WebEvidenceCard(
                url = evidenceWebUrl,
                error = webLinkError,
                onOpen = { url ->
                    try {
                        uriHandler.openUri(url)
                        webLinkError = null
                    } catch (error: Exception) {
                        webLinkError = error.message ?: "Unexpected error opening the browser."
                    }
                },
            )
        }

        item(key = "goal") {
            GoalCard(goal = task.goal)
        }
    }

    pendingDecision?.let { (approval, option) ->
        ConfirmActionDialog(
            title = option.confirmationTitle ?: option.label,
            message = option.confirmationMessage ?: option.detail,
            confirmLabel = option.label,
            destructive = option.isDestructive,
            reasonLabel = "Reason (optional)",
            confirmEnabled = state.decisionInFlight == null,
            onConfirm = { reason ->
                pendingDecision = null
                onDecide(approval, option.choice, reason.trim().takeIf { it.isNotEmpty() })
            },
            onDismiss = { pendingDecision = null },
        )
    }

    pendingControl?.let { (snapshot, option) ->
        ConfirmActionDialog(
            title = option.confirmationTitle,
            message = option.confirmationMessage,
            confirmLabel = option.label,
            destructive = option.isDestructive,
            reasonLabel = "Reason (optional)",
            confirmEnabled = state.controlInFlight == null,
            onConfirm = { reason ->
                pendingControl = null
                onControl(snapshot, option.kind, reason.trim().takeIf { it.isNotEmpty() }, option.isRetry)
            },
            onDismiss = { pendingControl = null },
        )
    }
}

@Composable
private fun WebEvidenceCard(
    url: String?,
    error: String?,
    onOpen: (String) -> Unit,
) {
    SectionCard(title = "Evidence & outputs (Web console)") {
        Text(
            text = "Project write-back status, conflict paths and explicit retry are shown above. Full evidence bundles (Q10), evidence artifacts (Q13), SOP/evidence and output views, outputs/landing and the scenario-pack wizard remain Web-only. " +
                "The Android app shows only Q6 summary metadata; open this task's Evidence & SOP tab in the Web console to review evidence and outputs.",
            fontSize = 12.sp,
            color = AppOnSurfaceVariant,
            lineHeight = 17.sp,
        )
        Spacer(Modifier.height(8.dp))
        if (url != null) {
            Button(
                onClick = { onOpen(url) },
                enabled = url.isNotEmpty(),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text("Open evidence & outputs in Web console")
            }
            Spacer(Modifier.height(6.dp))
            Text(
                text = "Deep link: $url",
                fontSize = 11.sp,
                fontFamily = FontFamily.Monospace,
                color = AppOnSurfaceVariant,
            )
            Text(
                text = "Opens the Web console at this task's Evidence & SOP tab (project + task deep link). In trusted mode the browser may ask you to sign in to the edge again; the app never shares its WebView session cookie. The app supports this outbound link only (no inbound deep links).",
                fontSize = 11.sp,
                color = AppOnSurfaceVariant,
                lineHeight = 16.sp,
                modifier = Modifier.padding(top = 4.dp),
            )
        } else {
            Text(
                text = "Web console link unavailable: the active base URL or the task/project id is invalid. Open the configured origin manually to review evidence.",
                fontSize = 12.sp,
                color = toneColors(PresentationTone.WARNING).content,
                lineHeight = 17.sp,
            )
        }
        if (error != null) {
            Spacer(Modifier.height(4.dp))
            Text(
                text = "Could not open the Web console: $error",
                fontSize = 12.sp,
                color = toneColors(PresentationTone.ERROR).content,
            )
        }
    }
}

@Composable
private fun GoalRevisionCard(
    task: TaskDetail,
    state: ClientUiState,
    onReviseGoal: () -> Unit,
) {
    val canRevise = GoalRevisionPlanner.canRevise(task)
    val busy = state.goalRevisionInFlight || state.controlInFlight != null ||
        state.decisionInFlight != null || state.isCreating
    SectionCard(title = "Goal revision (P3)") {
        Text(
            text = if (canRevise) {
                "Revise the full goal with a required reason. A successful revision raises goalVersion, supersedes pending approvals, expires in-flight commands and queues a new START_RUN for the next run. The task moves to QUEUED; the new run/epoch appears only after the node claims START_RUN."
            } else {
                "Goal revision is available in HOLDING or WAITING_DECISION (current phase ${task.phase}). REPLAN / REQUEST_REVISION decisions keep the task in WAITING_DECISION so the goal can be revised."
            },
            fontSize = 12.sp,
            color = AppOnSurfaceVariant,
            lineHeight = 17.sp,
        )
        if (canRevise) {
            Spacer(Modifier.height(8.dp))
            Button(
                onClick = onReviseGoal,
                enabled = !busy,
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text("Revise goal (P3)")
            }
        }
    }
}

@Composable
private fun TaskControlsCard(
    task: TaskDetail,
    state: ClientUiState,
    onChoose: (ControlOption) -> Unit,
) {
    val options = ControlPlanner.options(task)
    val unavailable = ControlPlanner.unavailableReason(task)
    val busy = state.controlInFlight != null || state.decisionInFlight != null ||
        state.goalRevisionInFlight || state.steerInFlight
    SectionCard(title = "Task controls (P4)") {
        Text(
            text = "Stop/cancel is queued for the node; CANCELLED is only confirmed after a node APPLIED receipt. " +
                "Retry stop/cancel becomes available when the latest control is degraded (UNSUPPORTED/REJECTED/UNKNOWN/EXPIRED). " +
                "Soft active-turn steer is handled separately below and never blocks stop/cancel.",
            fontSize = 12.sp,
            color = AppOnSurfaceVariant,
            lineHeight = 17.sp,
        )
        Spacer(Modifier.height(8.dp))
        if (state.controlInFlight != null) {
            LoadingRow("Queueing control command…")
        }
        if (options.isEmpty()) {
            Text(text = unavailable ?: "No task controls are available.", fontSize = 13.sp, color = AppOnSurfaceVariant)
        } else {
            for (option in options) {
                Spacer(Modifier.height(8.dp))
                Text(
                    text = option.label,
                    fontWeight = FontWeight.SemiBold,
                    fontSize = 14.sp,
                )
                Text(
                    text = option.detail,
                    fontSize = 12.sp,
                    color = AppOnSurfaceVariant,
                    lineHeight = 17.sp,
                )
                Spacer(Modifier.height(6.dp))
                if (option.isDestructive) {
                    Button(
                        onClick = { onChoose(option) },
                        enabled = !busy,
                        colors = ButtonDefaults.buttonColors(containerColor = MaterialTheme.colorScheme.error),
                    ) {
                        Text(option.label)
                    }
                } else {
                    OutlinedButton(onClick = { onChoose(option) }, enabled = !busy) {
                        Text(option.label)
                    }
                }
            }
        }
    }
}

@Composable
private fun ApprovalsCard(
    task: TaskDetail,
    decisionInFlight: String?,
    onChoose: (Approval, ApprovalChoiceOption) -> Unit,
) {
    val pending = TaskPresentation.pendingApprovals(task.approvals)
    val pendingIds = pending.map { it.approvalId }.toSet()
    val ordered = pending + task.approvals.filter { it.approvalId !in pendingIds }
    SectionCard(title = "Approvals") {
        if (ordered.isEmpty()) {
            Text(text = "No approvals recorded for this task yet.", fontSize = 13.sp, color = AppOnSurfaceVariant)
            return@SectionCard
        }
        if (decisionInFlight != null) {
            LoadingRow("Submitting decision…")
        }
        for (approval in ordered) {
            ApprovalCard(
                approval = approval,
                decisionInFlight = decisionInFlight,
                onChoose = { option -> onChoose(approval, option) },
            )
            Spacer(Modifier.height(8.dp))
        }
    }
}

@Composable
private fun ApprovalCard(
    approval: Approval,
    decisionInFlight: String?,
    onChoose: (ApprovalChoiceOption) -> Unit,
) {
    val stateTone = TaskPresentation.approvalStateTone(approval.state)
    val options = ApprovalPlanner.options(approval)
    val remaining = TaskPresentation.remainingSecondsText(approval.remainingSeconds)
    SectionCard(
        title = "${TaskPresentation.kindLabel(approval.kind)} approval",
        contentPadding = PaddingValues(12.dp),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            StatusBadge(text = TaskPresentation.approvalStateLabel(approval.state), tone = stateTone)
            if (approval.isExecutable) {
                Spacer(Modifier.width(6.dp))
                StatusBadge(text = "Action needed", tone = PresentationTone.PENDING)
            }
            Spacer(Modifier.weight(1f))
            if (remaining != null) {
                Text(text = remaining, fontSize = 11.sp, color = AppOnSurfaceVariant)
            }
        }
        Spacer(Modifier.height(6.dp))
        KeyValueRow("Approval id", approval.approvalId, mono = true)
        KeyValueRow("Revisions", "approval ${approval.approvalRev} · task ${approval.taskRev}")
        KeyValueRow("Executable", if (approval.isExecutable) "yes" else "no")
        KeyValueRow("Bound digest", Formatters.shortDigest(approval.boundDigest), mono = true)
        val facts = TaskPresentation.boundFacts(approval)
        if (facts.isNotEmpty()) {
            Spacer(Modifier.height(4.dp))
            SectionHeader("Bound facts")
            for (fact in facts) {
                KeyValueRow(label = fact.label, value = fact.value)
            }
        }
        ApprovalPreviewSection(approval)
        if (approval.choice != null || approval.decisionRef != null || approval.actor != null) {
            Spacer(Modifier.height(4.dp))
            SectionHeader("Recorded decision")
            approval.choice?.let { KeyValueRow("Choice", it) }
            approval.actor?.let { KeyValueRow("Actor", it) }
            approval.decisionRef?.let { KeyValueRow("Decision ref", it, mono = true) }
        }
        Spacer(Modifier.height(8.dp))
        val disabledReason = when {
            !approval.isPending -> "This approval is ${TaskPresentation.approvalStateLabel(approval.state).lowercase()}; no decision is possible."
            !approval.isExecutable -> "Not executable right now (task phase, revision or expiry changed). Refresh the task."
            decisionInFlight != null -> "A decision is being submitted; wait for the server response."
            else -> null
        }
        if (disabledReason != null) {
            Text(text = disabledReason, fontSize = 12.sp, color = toneColors(PresentationTone.WARNING).content)
            Spacer(Modifier.height(6.dp))
        }
        for (option in options) {
            val enabled = option.isSupported && approval.isExecutable && decisionInFlight == null
            if (option.isSupported && option.isDestructive) {
                Button(
                    onClick = { onChoose(option) },
                    enabled = enabled,
                    modifier = Modifier.fillMaxWidth(),
                    colors = ButtonDefaults.buttonColors(containerColor = MaterialTheme.colorScheme.error),
                ) {
                    Text(option.label)
                }
            } else if (option.isSupported) {
                Button(
                    onClick = { onChoose(option) },
                    enabled = enabled,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(option.label)
                }
            } else {
                OutlinedButton(
                    onClick = {},
                    enabled = false,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(option.label)
                }
            }
            Text(
                text = option.detail,
                fontSize = 11.sp,
                color = AppOnSurfaceVariant,
                lineHeight = 15.sp,
                modifier = Modifier.padding(top = 3.dp, bottom = 6.dp),
            )
        }
    }
}

@Composable
private fun LatestControlCard(task: TaskDetail) {
    SectionCard(title = "Latest control command") {
        val control = task.latestControlCommand
        val summary = TaskPresentation.controlSummary(task)
        if (control == null || summary == null) {
            Text(text = "No control commands recorded for this task.", fontSize = 13.sp, color = AppOnSurfaceVariant)
            return@SectionCard
        }
        ToneBanner(tone = summary.tone, title = summary.headline, message = summary.detail ?: "")
        Spacer(Modifier.height(8.dp))
        KeyValueRow("Command id", control.commandId, mono = true)
        KeyValueRow("Kind", "${TaskPresentation.controlKindLabel(control.kind)} (${control.kind})")
        KeyValueRow("Status", control.status)
        KeyValueRow("Run / epoch", "${control.runId ?: "—"} / ${control.epoch ?: "—"}")
        KeyValueRow("Expected phase", control.expectedPhase ?: "—")
        if (control.kind == SteerPlanner.KIND) {
            val steerText = SafeText.instruction(control.instruction)
            if (steerText.totalLength > 0) {
                KeyValueRow(
                    "Instruction",
                    steerText.display + if (steerText.truncated) " ${steerText.note}" else "",
                )
            }
            control.createdAt?.takeIf { it.isNotBlank() }?.let { KeyValueRow("Queued at", Formatters.formatIsoTime(it)) }
        }
        KeyValueRow("Target node", control.targetNodeId ?: "—")
        KeyValueRow("Claimed by", control.claimedBy ?: "—")
        val receipt = control.nativeReceipt
        if (receipt != null) {
            Spacer(Modifier.height(4.dp))
            SectionHeader("Native receipt")
            receipt.status?.let { KeyValueRow("Receipt status", it) }
            receipt.reason?.let { KeyValueRow("Reason", it) }
            receipt.nativeRef?.let { KeyValueRow("Native ref", it, mono = true) }
            receipt.receiptSeq?.let { KeyValueRow("Receipt seq", it) }
            receipt.observedAt?.let { KeyValueRow("Observed", Formatters.formatIsoTime(it)) }
        }
        control.updatedAt?.let { KeyValueRow("Updated", Formatters.formatIsoTime(it)) }
    }
}

@Composable
private fun GoalCard(goal: Goal?) {
    SectionCard(title = "Goal") {
        if (goal == null) {
            Text(text = "The task projection did not include the goal.", fontSize = 13.sp, color = AppOnSurfaceVariant)
            return@SectionCard
        }
        KeyValueRow("Instruction ref", goal.instructionRef)
        goal.sopRef?.let { KeyValueRow("SOP ref", it) }
        goal.digest?.let { KeyValueRow("Digest", Formatters.shortDigest(it), mono = true) }
        Spacer(Modifier.height(4.dp))
        SectionHeader("Acceptance refs")
        if (goal.acceptanceRefs.isEmpty()) {
            Text("—", fontSize = 12.sp, color = AppOnSurfaceVariant)
        } else {
            Text(goal.acceptanceRefs.joinToString(", "), fontSize = 12.sp)
        }
        Spacer(Modifier.height(4.dp))
        SectionHeader("Source refs")
        if (goal.sourceRefs.isEmpty()) {
            Text("—", fontSize = 12.sp, color = AppOnSurfaceVariant)
        } else {
            for (source in goal.sourceRefs) {
                Text(
                    text = source.locator?.let { "${source.ref} ($it)" } ?: source.ref,
                    fontSize = 12.sp,
                    fontFamily = FontFamily.Monospace,
                )
            }
        }
        if (goal.allow.isNotEmpty()) {
            Spacer(Modifier.height(8.dp))
            SectionHeader("Allow clauses")
            for (clause in goal.allow) ClauseItem(clause)
        }
        if (goal.deny.isNotEmpty()) {
            Spacer(Modifier.height(8.dp))
            SectionHeader("Deny clauses")
            for (clause in goal.deny) ClauseItem(clause)
        }
    }
}

@Composable
private fun ClauseItem(clause: GoalClause) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .padding(vertical = 4.dp),
    ) {
        Text(
            text = "${clause.clauseId} · ${clause.subject} ${clause.action} ${clause.objectRef}",
            fontSize = 12.sp,
            fontWeight = FontWeight.Medium,
        )
        if (clause.conditions.isNotEmpty()) {
            Text("conditions: ${clause.conditions.joinToString("; ")}", fontSize = 11.sp, color = AppOnSurfaceVariant)
        }
        if (clause.exceptions.isNotEmpty()) {
            Text("exceptions: ${clause.exceptions.joinToString("; ")}", fontSize = 11.sp, color = AppOnSurfaceVariant)
        }
        clause.verification?.let { Text("verification: $it", fontSize = 11.sp, color = AppOnSurfaceVariant) }
    }
}
