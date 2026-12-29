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
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.agentconsistency.nodeclient.android.Formatters
import com.agentconsistency.nodeclient.core.config.ClientConfiguration
import com.agentconsistency.nodeclient.core.config.ClientConfigurationIssue
import com.agentconsistency.nodeclient.core.config.IdentityMode
import com.agentconsistency.nodeclient.core.logic.PresentationTone
import com.agentconsistency.nodeclient.core.state.ClientUiState

@Composable
fun SettingsScreen(
    state: ClientUiState,
    onApply: (ClientConfiguration, (List<ClientConfigurationIssue>) -> Unit) -> Unit,
    onReset: ((List<ClientConfigurationIssue>) -> Unit) -> Unit,
    onSignIn: () -> Unit,
    onForget: () -> Unit,
    onRefreshProjects: () -> Unit,
) {
    var baseUrl by remember { mutableStateOf(state.configuration.baseUrl) }
    var identityMode by remember { mutableStateOf(state.configuration.identityMode) }
    var devActor by remember { mutableStateOf(state.configuration.devActor) }
    var projectId by remember { mutableStateOf(state.configuration.projectId) }
    var refreshText by remember { mutableStateOf(state.configuration.refreshSeconds.toString()) }
    var loginPath by remember { mutableStateOf(state.configuration.loginPath) }
    var localIssues by remember { mutableStateOf<List<ClientConfigurationIssue>>(emptyList()) }
    var savedMessage by remember { mutableStateOf<String?>(null) }
    val projectsError = state.projectsError

    fun buildDraft(): ClientConfiguration = ClientConfiguration(
        baseUrl = baseUrl.trim(),
        identityMode = identityMode,
        devActor = devActor.trim(),
        projectId = projectId.trim(),
        refreshSeconds = refreshText.trim().toIntOrNull() ?: -1,
        loginPath = loginPath.trim(),
    )

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(start = 12.dp, end = 12.dp, top = 8.dp, bottom = 32.dp),
    ) {
        Text(
            text = "Connection & identity",
            style = MaterialTheme.typography.titleMedium,
            fontWeight = FontWeight.SemiBold,
        )
        Text(
            text = "The app talks only to the web client (dev) or the Caddy/oauth2-proxy edge (trusted). Only non-secret settings are stored; cookies and tokens are never persisted here.",
            fontSize = 12.sp,
            color = AppOnSurfaceVariant,
            lineHeight = 17.sp,
        )
        Spacer(Modifier.height(10.dp))

        if (savedMessage != null) {
            ToneBanner(
                tone = PresentationTone.SUCCESS,
                title = "Configuration applied",
                message = savedMessage!!,
                modifier = Modifier.padding(bottom = 8.dp),
            )
        }
        if (localIssues.isNotEmpty()) {
            ToneBanner(
                tone = PresentationTone.WARNING,
                title = "Configuration needs attention",
                message = localIssues.joinToString("\n") { "• ${it.message}" },
                modifier = Modifier.padding(bottom = 8.dp),
            )
        }

        SectionCard(title = "Identity mode") {
            for (mode in IdentityMode.entries) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .selectable(
                            selected = identityMode == mode,
                            onClick = { identityMode = mode },
                        )
                        .padding(vertical = 4.dp),
                    verticalAlignment = Alignment.Top,
                ) {
                    RadioButton(selected = identityMode == mode, onClick = null)
                    Spacer(Modifier.width(8.dp))
                    Column(Modifier.weight(1f)) {
                        Text(text = mode.displayName, fontWeight = FontWeight.Medium, fontSize = 14.sp)
                        Text(text = mode.explanation, fontSize = 12.sp, color = AppOnSurfaceVariant, lineHeight = 17.sp)
                    }
                }
            }
        }

        Spacer(Modifier.height(10.dp))
        SectionCard(title = "Endpoints") {
            OutlinedTextField(
                value = baseUrl,
                onValueChange = { baseUrl = it },
                label = { Text("Base URL (origin only)") },
                placeholder = { Text("http://127.0.0.1:8081 or https://sinan.example.com") },
                modifier = Modifier.fillMaxWidth(),
                singleLine = true,
            )
            Text(
                text = "Dev: web client proxy on loopback (e.g. http://127.0.0.1:8081; from an Android emulator use http://10.0.2.2:8081). Trusted: Caddy edge URL; https is required for non-loopback hosts.",
                fontSize = 11.sp,
                color = AppOnSurfaceVariant,
                lineHeight = 16.sp,
            )
            Spacer(Modifier.height(6.dp))
            OutlinedTextField(
                value = projectId,
                onValueChange = { projectId = it },
                label = { Text("Project id") },
                modifier = Modifier.fillMaxWidth(),
                singleLine = true,
            )
            Text(
                text = "Manual fallback: enter any accessible project id (for example P9) and Save & apply. Selecting a project below fills this field.",
                fontSize = 11.sp,
                color = AppOnSurfaceVariant,
                lineHeight = 16.sp,
            )
            OutlinedTextField(
                value = loginPath,
                onValueChange = { loginPath = it },
                label = { Text("Trusted login path") },
                modifier = Modifier.fillMaxWidth(),
                singleLine = true,
            )
            OutlinedTextField(
                value = devActor,
                onValueChange = { devActor = it },
                label = { Text("Dev actor (X-Actor, dev mode only)") },
                modifier = Modifier.fillMaxWidth(),
                singleLine = true,
                enabled = identityMode == IdentityMode.DEV,
            )
            OutlinedTextField(
                value = refreshText,
                onValueChange = { refreshText = it },
                label = { Text("Auto-refresh seconds (0 disables; 1–60)") },
                modifier = Modifier.fillMaxWidth(),
                singleLine = true,
            )
        }

        Spacer(Modifier.height(10.dp))
        SectionCard(title = "Projects") {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    text = "Accessible projects from the coordinator (GET /api/v1/projects)",
                    fontSize = 12.sp,
                    color = AppOnSurfaceVariant,
                    modifier = Modifier.weight(1f),
                )
                TextButton(
                    onClick = onRefreshProjects,
                    enabled = !state.isLoadingProjects,
                ) { Text(if (state.isLoadingProjects) "Loading…" else "Refresh") }
            }
            when {
                !state.canUseApi -> Text(
                    text = if (state.isTrustedMode) {
                        "Sign in through the web login to list accessible projects. The manual Project id field above still works."
                    } else {
                        "Apply a valid configuration to list accessible projects. The manual Project id field above still works."
                    },
                    fontSize = 12.sp,
                    color = AppOnSurfaceVariant,
                    lineHeight = 17.sp,
                )

                state.isLoadingProjects && state.projects.isEmpty() -> LoadingRow("Loading accessible projects…")

                else -> {
                    if (projectsError != null) {
                        ToneBanner(
                            tone = if (state.projects.isEmpty()) PresentationTone.ERROR else PresentationTone.WARNING,
                            title = "Projects unavailable",
                            message = projectsError,
                            actionLabel = if (state.projects.isEmpty()) "Retry" else null,
                            onAction = if (state.projects.isEmpty()) onRefreshProjects else null,
                        )
                        Spacer(Modifier.height(6.dp))
                    }
                    if (state.projects.isEmpty()) {
                        if (projectsError == null) {
                            Text(
                                text = if (state.projectsUpdatedAt == null) {
                                    "Projects not loaded yet. Tap Refresh to list accessible projects; the manual Project id field above remains available."
                                } else {
                                    "No accessible projects for this identity. Enter a project id manually above."
                                },
                                fontSize = 12.sp,
                                color = AppOnSurfaceVariant,
                                lineHeight = 17.sp,
                            )
                        }
                    } else {
                        Text(
                            text = "${state.projects.size} accessible project${if (state.projects.size == 1) "" else "s"} · updated ${Formatters.formatClockTime(state.projectsUpdatedAt)}",
                            fontSize = 11.sp,
                            color = AppOnSurfaceVariant,
                        )
                        for (project in state.projects) {
                            ProjectOptionRow(
                                project = project,
                                selected = projectId.trim() == project.projectId,
                                onClick = { projectId = project.projectId },
                            )
                        }
                        Text(
                            text = "Selecting a project fills the Project id field. Save & apply switches tasks and node loading to that project; the manual Project id field remains available as a fallback.",
                            fontSize = 11.sp,
                            color = AppOnSurfaceVariant,
                            lineHeight = 16.sp,
                            modifier = Modifier.padding(top = 4.dp),
                        )
                    }
                }
            }
        }

        Spacer(Modifier.height(10.dp))
        SectionCard(title = "Session") {
            KeyValueRow("Identity", state.identitySummary)
            KeyValueRow("Base URL", state.baseUrlString)
            KeyValueRow("Project", state.projectId)
            if (state.isTrustedMode) {
                if (state.needsSignIn) {
                    Spacer(Modifier.height(4.dp))
                    Text(
                        text = state.signInPrompt ?: "Sign in through the web login.",
                        fontSize = 12.sp,
                        color = toneColors(PresentationTone.WARNING).content,
                    )
                }
                Spacer(Modifier.height(6.dp))
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Button(onClick = onSignIn, enabled = state.canSignIn) { Text("Sign in") }
                    Spacer(Modifier.width(8.dp))
                    OutlinedButton(onClick = onForget, enabled = state.isSignedIn) { Text("Forget session") }
                }
                Text(
                    text = "Signing in opens the Caddy/oauth2-proxy edge in an in-app WebView and hands the edge session cookie to the API client in memory. WebView's own cookie store may keep the SSO cookie until it expires; the app never logs or stores it in settings.",
                    fontSize = 11.sp,
                    color = AppOnSurfaceVariant,
                    lineHeight = 16.sp,
                    modifier = Modifier.padding(top = 6.dp),
                )
            } else {
                Text(
                    text = "Dev mode sends the explicit X-Actor header to the web client running with AC_IDENTITY_MODE=dev. Use it only on loopback/local networks.",
                    fontSize = 11.sp,
                    color = AppOnSurfaceVariant,
                    lineHeight = 16.sp,
                    modifier = Modifier.padding(top = 4.dp),
                )
            }
        }

        Spacer(Modifier.height(12.dp))
        Row(verticalAlignment = Alignment.CenterVertically) {
            Button(
                onClick = {
                    savedMessage = null
                    onApply(buildDraft()) { issues ->
                        localIssues = issues
                        if (issues.isEmpty()) savedMessage = "Saved and applied: ${baseUrl.trim()} (${identityMode.displayName})."
                    }
                },
                modifier = Modifier.weight(1f),
            ) { Text("Save & apply") }
            Spacer(Modifier.width(8.dp))
            TextButton(
                onClick = {
                    onReset { issues ->
                        localIssues = issues
                        if (issues.isEmpty()) {
                            val defaults = ClientConfiguration.default
                            baseUrl = defaults.baseUrl
                            identityMode = defaults.identityMode
                            devActor = defaults.devActor
                            projectId = defaults.projectId
                            refreshText = defaults.refreshSeconds.toString()
                            loginPath = defaults.loginPath
                            savedMessage = "Reset to defaults and applied."
                        }
                    }
                },
            ) { Text("Defaults") }
        }
    }
}
