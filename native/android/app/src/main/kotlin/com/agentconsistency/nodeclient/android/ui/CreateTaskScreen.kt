package com.agentconsistency.nodeclient.android.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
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
import com.agentconsistency.nodeclient.core.config.ClientTaskId
import com.agentconsistency.nodeclient.core.logic.CreateResult
import com.agentconsistency.nodeclient.core.logic.PresentationTone
import com.agentconsistency.nodeclient.core.logic.TaskCreateDraft
import com.agentconsistency.nodeclient.core.logic.TaskCreatePlanner
import com.agentconsistency.nodeclient.core.models.GoalParseException
import com.agentconsistency.nodeclient.core.models.GoalText
import com.agentconsistency.nodeclient.core.models.ProjectSummary
import com.agentconsistency.nodeclient.core.state.ClientUiState

@Composable
fun CreateTaskScreen(
    state: ClientUiState,
    draft: TaskCreateDraft,
    onDraftChange: (TaskCreateDraft) -> Unit,
    onSelectProject: (ProjectSummary) -> Unit,
    onRefreshProjects: () -> Unit,
    onLoadNodes: (String) -> Unit,
    onClearNodes: () -> Unit,
    onCreate: (TaskCreateDraft, (CreateResult) -> Unit) -> Unit,
    onCreated: (String) -> Unit,
) {
    var issues by remember { mutableStateOf<List<String>>(emptyList()) }
    var generalMessage by remember { mutableStateOf<String?>(null) }
    var attempted by remember { mutableStateOf(false) }
    val draftProjectId = draft.projectId.trim()
    val nodesForDraft = state.nodesProjectId == draftProjectId
    val visibleNodes = if (nodesForDraft) state.nodes else emptyList()
    val visibleNodesError = if (nodesForDraft) state.nodesError else null
    val loadingDraftNodes = state.isLoadingNodes && state.nodesProjectId == draftProjectId
    val projectsError = state.projectsError
    val tools = state.taskTools
    val hasGrants = remember(draft.mode, draft.goalText) {
        draft.mode.trim() == "READ_ONLY" &&
            runCatching { GoalText.parse(draft.goalText).allow.isNotEmpty() }.getOrDefault(false)
    }
    val toolIssue = tools.issue(draft, hasGrants)
    val executionIssues = TaskCreatePlanner.validateExecutionMetadata(
        deliveryType = draft.deliveryType,
        workspaceMode = draft.workspaceMode,
        developmentSession = draft.developmentSession.trim().ifEmpty { null },
        approvalPolicy = draft.approvalPolicyForValidation,
    )

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(start = 12.dp, end = 12.dp, top = 8.dp, bottom = 32.dp),
    ) {
        Text(
            text = "Create task (P2)",
            style = MaterialTheme.typography.titleMedium,
            fontWeight = FontWeight.SemiBold,
        )
        Text(
            text = "Creates a task and queues START_RUN for the selected node. The node executes the goal; this app only creates and supervises tasks.",
            fontSize = 12.sp,
            color = AppOnSurfaceVariant,
            lineHeight = 17.sp,
        )
        Spacer(Modifier.height(10.dp))

        if (generalMessage != null) {
            ToneBanner(
                tone = PresentationTone.ERROR,
                title = "Task not created",
                message = generalMessage!!,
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

        SectionCard(title = "Identity & routing") {
            OutlinedTextField(
                value = draft.clientTaskId,
                onValueChange = { onDraftChange(draft.copy(clientTaskId = it)) },
                label = { Text("clientTaskId") },
                modifier = Modifier.fillMaxWidth(),
                singleLine = true,
                enabled = !state.isCreating,
            )
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    text = "Idempotency key uses this id. Rotate it for a new task.",
                    fontSize = 11.sp,
                    color = AppOnSurfaceVariant,
                    modifier = Modifier.weight(1f),
                )
                TextButton(
                    onClick = { onDraftChange(draft.copy(clientTaskId = ClientTaskId.make())) },
                    enabled = !state.isCreating,
                ) { Text("New id") }
            }
            OutlinedTextField(
                value = draft.projectId,
                onValueChange = { onDraftChange(draft.copy(projectId = it)) },
                label = { Text("projectId") },
                modifier = Modifier.fillMaxWidth(),
                singleLine = true,
                enabled = !state.isCreating,
            )
            Text(
                text = "Manual fallback: edit projectId directly; Load nodes fetches nodes for this project id.",
                fontSize = 11.sp,
                color = AppOnSurfaceVariant,
                lineHeight = 16.sp,
            )
            Spacer(Modifier.height(6.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    text = "Accessible projects",
                    fontSize = 12.sp,
                    color = AppOnSurfaceVariant,
                    modifier = Modifier.weight(1f),
                )
                TextButton(
                    onClick = onRefreshProjects,
                    enabled = !state.isLoadingProjects && !state.isCreating,
                ) { Text(if (state.isLoadingProjects) "Loading…" else "Refresh projects") }
            }
            when {
                !state.canUseApi -> Text(
                    text = if (state.isTrustedMode) {
                        "Sign in to list accessible projects; the manual projectId field still works."
                    } else {
                        "Apply a valid configuration to list accessible projects; the manual projectId field still works."
                    },
                    fontSize = 11.sp,
                    color = AppOnSurfaceVariant,
                    lineHeight = 16.sp,
                )

                state.isLoadingProjects && state.projects.isEmpty() -> LoadingRow("Loading accessible projects…")

                else -> {
                    if (projectsError != null) {
                        ToneBanner(
                            tone = PresentationTone.WARNING,
                            title = "Projects unavailable",
                            message = projectsError,
                            actionLabel = if (state.projects.isEmpty()) "Retry" else null,
                            onAction = if (state.projects.isEmpty()) onRefreshProjects else null,
                        )
                        Spacer(Modifier.height(4.dp))
                    }
                    if (state.projects.isEmpty()) {
                        if (projectsError == null && state.projectsUpdatedAt == null) {
                            Text(
                                text = "Projects not loaded yet. Tap Refresh projects, or keep the manual projectId.",
                                fontSize = 11.sp,
                                color = AppOnSurfaceVariant,
                                lineHeight = 16.sp,
                            )
                        }
                    } else {
                        for (project in state.projects) {
                            ProjectOptionRow(
                                project = project,
                                selected = draftProjectId == project.projectId,
                                enabled = !state.isCreating,
                                onClick = { onSelectProject(project) },
                            )
                        }
                        Text(
                            text = "Selecting a project updates projectId, clears stale nodes and loads nodes for that project.",
                            fontSize = 11.sp,
                            color = AppOnSurfaceVariant,
                            lineHeight = 16.sp,
                        )
                    }
                }
            }
            Spacer(Modifier.height(6.dp))
            OutlinedTextField(
                value = draft.nodeId,
                onValueChange = { onDraftChange(draft.copy(nodeId = it)) },
                label = { Text("nodeId") },
                modifier = Modifier.fillMaxWidth(),
                singleLine = true,
                enabled = !state.isCreating,
            )
            Row(verticalAlignment = Alignment.CenterVertically) {
                OutlinedButton(
                    onClick = { onLoadNodes(draftProjectId) },
                    enabled = !state.isLoadingNodes && !state.isCreating && draftProjectId.isNotEmpty(),
                ) {
                    Text(if (state.isLoadingNodes) "Loading nodes…" else "Load nodes")
                }
                if (state.nodes.isNotEmpty() || state.nodesError != null) {
                    Spacer(Modifier.width(8.dp))
                    TextButton(onClick = onClearNodes, enabled = !state.isCreating) { Text("Clear") }
                }
            }
            Text(
                text = "Nodes load for the projectId above (draft project), not the saved active project.",
                fontSize = 11.sp,
                color = AppOnSurfaceVariant,
                lineHeight = 16.sp,
            )
            visibleNodesError?.let { error ->
                Text(text = "Nodes unavailable: $error", fontSize = 12.sp, color = toneColors(PresentationTone.WARNING).content)
            }
            if (loadingDraftNodes && visibleNodes.isEmpty()) {
                LoadingRow("Loading nodes for project $draftProjectId…")
            } else if (visibleNodes.isNotEmpty()) {
                Text(
                    text = "Registered nodes in project $draftProjectId:",
                    fontSize = 12.sp,
                    color = AppOnSurfaceVariant,
                )
                Spacer(Modifier.height(4.dp))
                for (node in visibleNodes) {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .selectable(
                                selected = draft.nodeId == node.nodeId,
                                enabled = !state.isCreating,
                                onClick = { onDraftChange(draft.selectNode(node)) },
                            )
                            .padding(vertical = 4.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        RadioButton(
                            selected = draft.nodeId == node.nodeId,
                            onClick = null,
                        )
                        Spacer(Modifier.width(8.dp))
                        Column(Modifier.weight(1f)) {
                            Text(
                                text = "${node.nodeId} · ${node.reportedHarness ?: "harness unknown"} · ${node.capabilityRef.ifEmpty { "capability unknown" }}",
                                fontSize = 12.sp,
                                fontWeight = FontWeight.Medium,
                            )
                            val actions = node.availableActions.joinToString(", ").ifEmpty { "none" }
                            val availability = when (node.online) {
                                true -> "online"
                                false -> "offline"
                                null -> "status unknown"
                            }
                            Text(text = "actions: $actions · $availability", fontSize = 11.sp, color = AppOnSurfaceVariant)
                        }
                    }
                }
            } else if (nodesForDraft && visibleNodesError == null && !state.isLoadingNodes && state.nodesUpdatedAt != null) {
                Text(
                    text = "No nodes are registered in project $draftProjectId.",
                    fontSize = 12.sp,
                    color = AppOnSurfaceVariant,
                )
            }
            Spacer(Modifier.height(6.dp))
            Text(text = "Harness (required)", fontSize = 12.sp, color = AppOnSurfaceVariant)
            if (toolIssue != null) {
                Text(
                    text = toolIssue,
                    fontSize = 11.sp,
                    color = toneColors(PresentationTone.WARNING).content,
                    lineHeight = 15.sp,
                )
            }
            Column {
                for (harness in tools.options(draftProjectId)) {
                    val readOnly = tools.readOnly(draft, harness)
                    Row(
                        modifier = Modifier
                            .selectable(
                                selected = draft.harness == harness,
                                onClick = {
                                    onDraftChange(draft.copy(
                                        harness = harness,
                                        mode = if (readOnly) "READ_ONLY" else draft.mode,
                                    ))
                                },
                                enabled = !state.isCreating,
                            )
                            .padding(end = 16.dp, top = 2.dp, bottom = 2.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        RadioButton(selected = draft.harness == harness, onClick = null, enabled = !state.isCreating)
                        Spacer(Modifier.width(4.dp))
                        Text(harness, fontSize = 13.sp, modifier = Modifier.weight(1f, fill = false))
                        if (readOnly) Text("  Read-only", fontSize = 12.sp, color = AppOnSurfaceVariant)
                    }
                }
            }
            OutlinedTextField(
                value = draft.mode,
                onValueChange = { onDraftChange(draft.copy(mode = it)) },
                label = { Text("mode") },
                modifier = Modifier.fillMaxWidth(),
                singleLine = true,
                enabled = !state.isCreating,
            )
            OutlinedTextField(
                value = draft.capabilityRef,
                onValueChange = { onDraftChange(draft.copy(capabilityRef = it)) },
                label = { Text("capabilityRef") },
                modifier = Modifier.fillMaxWidth(),
                singleLine = true,
                enabled = !state.isCreating,
            )
            OutlinedTextField(
                value = draft.sopRef,
                onValueChange = { onDraftChange(draft.copy(sopRef = it)) },
                label = { Text("sopRef") },
                modifier = Modifier.fillMaxWidth(),
                singleLine = true,
                enabled = !state.isCreating,
            )
        }

        Spacer(Modifier.height(10.dp))
        SectionCard(title = "Execution & approval policy") {
            Text(
                text = "Optional fields are sent only when non-default: deliveryType when analysis, workspaceMode when isolated_copy/git_worktree, developmentSession when non-empty, and approvalPolicy when maker-checker is on.",
                fontSize = 11.sp,
                color = AppOnSurfaceVariant,
                lineHeight = 16.sp,
            )
            Spacer(Modifier.height(6.dp))
            Text(text = "Delivery type", fontSize = 12.sp, color = AppOnSurfaceVariant)
            Row(verticalAlignment = Alignment.CenterVertically) {
                for (option in TaskCreateDraft.deliveryTypeOptions) {
                    Row(
                        modifier = Modifier
                            .selectable(
                                selected = draft.deliveryType == option,
                                onClick = { onDraftChange(draft.copy(deliveryType = option)) },
                                enabled = !state.isCreating,
                            )
                            .padding(end = 16.dp, top = 2.dp, bottom = 2.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        RadioButton(selected = draft.deliveryType == option, onClick = null, enabled = !state.isCreating)
                        Spacer(Modifier.width(4.dp))
                        Text(option, fontSize = 13.sp)
                    }
                }
            }
            Text(
                text = "code (default): may use a development worktree on a Git project, subject to node policy. analysis: isolated sandbox; no development session.",
                fontSize = 11.sp,
                color = AppOnSurfaceVariant,
                lineHeight = 16.sp,
            )
            Spacer(Modifier.height(6.dp))
            Text(text = "Workspace mode", fontSize = 12.sp, color = AppOnSurfaceVariant)
            Row(verticalAlignment = Alignment.CenterVertically) {
                for (option in TaskCreateDraft.workspaceModeOptions) {
                    Row(
                        modifier = Modifier
                            .selectable(
                                selected = draft.workspaceMode == option,
                                onClick = { onDraftChange(draft.copy(workspaceMode = option)) },
                                enabled = !state.isCreating,
                            )
                            .padding(end = 14.dp, top = 2.dp, bottom = 2.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        RadioButton(selected = draft.workspaceMode == option, onClick = null, enabled = !state.isCreating)
                        Spacer(Modifier.width(4.dp))
                        Text(option, fontSize = 13.sp)
                    }
                }
            }
            Text(
                text = "auto (default): node policy decides. isolated_copy: copy sandbox. git_worktree: development branch/worktree on a Git project root.",
                fontSize = 11.sp,
                color = AppOnSurfaceVariant,
                lineHeight = 16.sp,
            )
            Spacer(Modifier.height(6.dp))
            OutlinedTextField(
                value = draft.developmentSession,
                onValueChange = { onDraftChange(draft.copy(developmentSession = it)) },
                label = { Text("developmentSession (optional)") },
                modifier = Modifier.fillMaxWidth(),
                singleLine = true,
                enabled = !state.isCreating,
            )
            Text(
                text = "Max 64 chars matching ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$. Leave empty to omit it (the coordinator may assign a sess-* id on eligible nodes). Requires code delivery and cannot be combined with isolated_copy.",
                fontSize = 11.sp,
                color = AppOnSurfaceVariant,
                lineHeight = 16.sp,
            )
            Spacer(Modifier.height(8.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(text = "Maker-checker approval policy", fontSize = 13.sp, fontWeight = FontWeight.Medium)
                    Text(
                        text = if (draft.makerChecker) {
                            "On: maker-checker required; choose 1–5 required approvals."
                        } else {
                            "Off: legacy policy (no maker-checker, 1 approval)."
                        },
                        fontSize = 11.sp,
                        color = AppOnSurfaceVariant,
                        lineHeight = 16.sp,
                    )
                }
                Switch(
                    checked = draft.makerChecker,
                    onCheckedChange = { checked ->
                        onDraftChange(
                            draft.copy(
                                makerChecker = checked,
                                requiredApprovals = if (checked) draft.requiredApprovals else 1,
                            ),
                        )
                    },
                    enabled = !state.isCreating,
                )
            }
            if (draft.makerChecker) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    OutlinedButton(
                        onClick = {
                            onDraftChange(
                                draft.copy(requiredApprovals = (draft.requiredApprovals - 1).coerceAtLeast(1)),
                            )
                        },
                        enabled = !state.isCreating && draft.requiredApprovals > 1,
                    ) { Text("−") }
                    Text(
                        text = "${draft.requiredApprovals} required approval${if (draft.requiredApprovals == 1) "" else "s"}",
                        fontSize = 13.sp,
                        modifier = Modifier.padding(horizontal = 10.dp),
                    )
                    OutlinedButton(
                        onClick = {
                            onDraftChange(
                                draft.copy(requiredApprovals = (draft.requiredApprovals + 1).coerceAtMost(5)),
                            )
                        },
                        enabled = !state.isCreating && draft.requiredApprovals < 5,
                    ) { Text("+") }
                }
                Text(
                    text = "Required approvals must be between 1 and 5; more than 1 requires maker-checker on.",
                    fontSize = 11.sp,
                    color = AppOnSurfaceVariant,
                    lineHeight = 16.sp,
                )
            }
            if (executionIssues.isNotEmpty()) {
                Spacer(Modifier.height(6.dp))
                Text(
                    text = executionIssues.joinToString("\n") { "• $it" },
                    fontSize = 12.sp,
                    color = toneColors(PresentationTone.WARNING).content,
                    lineHeight = 17.sp,
                )
            }
        }

        Spacer(Modifier.height(10.dp))
        SectionCard(title = "Goal JSON") {
            Text(
                text = "Goal contract (instructionRef, allow/deny clauses, acceptanceRefs, sourceRefs). Validated locally before sending.",
                fontSize = 12.sp,
                color = AppOnSurfaceVariant,
                lineHeight = 17.sp,
            )
            Spacer(Modifier.height(6.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                OutlinedButton(
                    onClick = { onDraftChange(draft.copy(goalText = GoalText.prettyJson(GoalText.sample()))) },
                    enabled = !state.isCreating,
                ) { Text("Sample goal") }
                Spacer(Modifier.width(8.dp))
                OutlinedButton(
                    onClick = {
                        try {
                            val parsed = GoalText.parse(draft.goalText)
                            onDraftChange(draft.copy(goalText = GoalText.prettyJson(parsed)))
                            generalMessage = null
                        } catch (error: GoalParseException) {
                            generalMessage = error.message
                        }
                    },
                    enabled = !state.isCreating,
                ) { Text("Format JSON") }
            }
            Spacer(Modifier.height(6.dp))
            OutlinedTextField(
                value = draft.goalText,
                onValueChange = { onDraftChange(draft.copy(goalText = it)) },
                label = { Text("goal") },
                modifier = Modifier.fillMaxWidth(),
                minLines = 10,
                textStyle = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
                enabled = !state.isCreating,
            )
        }

        Spacer(Modifier.height(12.dp))
        Button(
            onClick = {
                attempted = true
                generalMessage = null
                val validation = TaskCreatePlanner.validate(draft, tools)
                if (validation.isNotEmpty()) {
                    issues = validation
                    return@Button
                }
                issues = emptyList()
                onCreate(draft) { result ->
                    when (result) {
                        is CreateResult.Success -> {
                            issues = emptyList()
                            onCreated(result.created.accepted.taskId)
                        }

                        is CreateResult.Failure -> {
                            issues = result.goalIssues.ifEmpty { listOf(result.message) }
                            generalMessage = result.message
                        }
                    }
                }
            },
            enabled = !state.isCreating && !loadingDraftNodes && state.canUseApi && toolIssue == null,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text(if (state.isCreating) "Creating task…" else "Create task")
        }
        if (toolIssue != null && draft.harness.isNotBlank()) {
            Text(text = toolIssue, fontSize = 12.sp, color = toneColors(PresentationTone.WARNING).content)
        }
        if (!state.canUseApi) {
            Spacer(Modifier.height(6.dp))
            Text(
                text = if (state.isTrustedMode) "Sign in first (Settings → Sign in)." else "Apply a valid configuration first.",
                fontSize = 12.sp,
                color = toneColors(PresentationTone.WARNING).content,
            )
        }
    }
}
