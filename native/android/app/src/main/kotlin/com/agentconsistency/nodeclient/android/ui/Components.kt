package com.agentconsistency.nodeclient.android.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.MaterialTheme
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
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.agentconsistency.nodeclient.core.logic.PresentationTone
import com.agentconsistency.nodeclient.core.models.ProjectSummary

data class ToneColors(
    val container: Color,
    val content: Color,
    val border: Color,
)

fun toneColors(tone: PresentationTone): ToneColors = when (tone) {
    PresentationTone.NEUTRAL -> ToneColors(Color(0xFFF0F2F6), Color(0xFF3B4350), Color(0xFFD8DDE6))
    PresentationTone.INFO -> ToneColors(Color(0xFFE7F0FF), Color(0xFF14428C), Color(0xFFB9D0F7))
    PresentationTone.PENDING -> ToneColors(Color(0xFFFFF3DC), Color(0xFF7A4B00), Color(0xFFF0CF8D))
    PresentationTone.SUCCESS -> ToneColors(Color(0xFFE4F5E9), Color(0xFF155C2E), Color(0xFFA8D9B8))
    PresentationTone.WARNING -> ToneColors(Color(0xFFFFEFE0), Color(0xFF854100), Color(0xFFF1C49B))
    PresentationTone.ERROR -> ToneColors(Color(0xFFFDE8E6), Color(0xFF8C1D18), Color(0xFFF0B4AF))
}

@Composable
fun ToneBanner(
    tone: PresentationTone,
    title: String?,
    message: String,
    modifier: Modifier = Modifier,
    actionLabel: String? = null,
    onAction: (() -> Unit)? = null,
    onDismiss: (() -> Unit)? = null,
) {
    val colors = toneColors(tone)
    Card(
        modifier = modifier.fillMaxWidth(),
        shape = RoundedCornerShape(12.dp),
        colors = CardDefaults.cardColors(containerColor = colors.container),
        border = androidx.compose.foundation.BorderStroke(1.dp, colors.border),
    ) {
        Column(Modifier.padding(horizontal = 14.dp, vertical = 10.dp)) {
            Row(verticalAlignment = Alignment.Top) {
                Column(Modifier.weight(1f)) {
                    if (!title.isNullOrEmpty()) {
                        Text(
                            text = title,
                            color = colors.content,
                            fontWeight = FontWeight.SemiBold,
                            fontSize = 14.sp,
                        )
                        Spacer(Modifier.height(2.dp))
                    }
                    Text(text = message, color = colors.content, fontSize = 13.sp, lineHeight = 18.sp)
                }
                if (onDismiss != null) {
                    TextButton(onClick = onDismiss, contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp)) {
                        Text("Dismiss", color = colors.content, fontSize = 12.sp)
                    }
                }
            }
            if (actionLabel != null && onAction != null) {
                TextButton(
                    onClick = onAction,
                    contentPadding = PaddingValues(horizontal = 4.dp, vertical = 0.dp),
                ) {
                    Text(actionLabel, color = colors.content, fontWeight = FontWeight.SemiBold, fontSize = 13.sp)
                }
            }
        }
    }
}

@Composable
fun StatusBadge(text: String, tone: PresentationTone, modifier: Modifier = Modifier) {
    val colors = toneColors(tone)
    Box(
        modifier = modifier
            .background(colors.container, RoundedCornerShape(999.dp))
            .border(1.dp, colors.border, RoundedCornerShape(999.dp))
            .padding(horizontal = 8.dp, vertical = 2.dp),
    ) {
        Text(text = text, color = colors.content, fontSize = 11.sp, fontWeight = FontWeight.SemiBold)
    }
}

@Composable
fun SectionCard(
    title: String? = null,
    modifier: Modifier = Modifier,
    contentPadding: PaddingValues = PaddingValues(14.dp),
    content: @Composable ColumnScope.() -> Unit,
) {
    Card(
        modifier = modifier.fillMaxWidth(),
        shape = RoundedCornerShape(14.dp),
        colors = CardDefaults.cardColors(containerColor = AppSurface),
        border = androidx.compose.foundation.BorderStroke(1.dp, AppOutline),
    ) {
        Column(Modifier.padding(contentPadding)) {
            if (!title.isNullOrEmpty()) {
                Text(
                    text = title,
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.SemiBold,
                    color = MaterialTheme.colorScheme.onSurface,
                )
                Spacer(Modifier.height(8.dp))
            }
            content()
        }
    }
}

@Composable
fun LabeledValue(
    label: String,
    value: String,
    modifier: Modifier = Modifier,
    mono: Boolean = false,
) {
    Column(modifier = modifier.fillMaxWidth()) {
        Text(
            text = label,
            fontSize = 11.sp,
            color = AppOnSurfaceVariant,
            fontWeight = FontWeight.Medium,
        )
        Text(
            text = value,
            fontSize = 13.sp,
            color = MaterialTheme.colorScheme.onSurface,
            fontFamily = if (mono) FontFamily.Monospace else null,
            lineHeight = 18.sp,
        )
    }
}

@Composable
fun KeyValueRow(label: String, value: String, mono: Boolean = false) {
    Row(
        modifier = Modifier.fillMaxWidth().padding(vertical = 2.dp),
        verticalAlignment = Alignment.Top,
    ) {
        Text(
            text = label,
            fontSize = 12.sp,
            color = AppOnSurfaceVariant,
            modifier = Modifier.width(118.dp),
        )
        Text(
            text = value,
            fontSize = 12.sp,
            color = MaterialTheme.colorScheme.onSurface,
            fontFamily = if (mono) FontFamily.Monospace else null,
            modifier = Modifier.weight(1f),
        )
    }
}

@Composable
fun EmptyState(
    title: String,
    message: String,
    modifier: Modifier = Modifier,
    actionLabel: String? = null,
    onAction: (() -> Unit)? = null,
) {
    Column(
        modifier = modifier.fillMaxWidth().padding(vertical = 28.dp, horizontal = 16.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.Center,
    ) {
        Text(text = title, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
        Spacer(Modifier.height(6.dp))
        Text(
            text = message,
            fontSize = 13.sp,
            color = AppOnSurfaceVariant,
            lineHeight = 18.sp,
        )
        if (actionLabel != null && onAction != null) {
            Spacer(Modifier.height(12.dp))
            Button(onClick = onAction) { Text(actionLabel) }
        }
    }
}

@Composable
fun LoadingRow(text: String) {
    Row(
        modifier = Modifier.fillMaxWidth().padding(vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        androidx.compose.material3.CircularProgressIndicator(
            modifier = Modifier.size(16.dp),
            strokeWidth = 2.dp,
        )
        Spacer(Modifier.width(8.dp))
        Text(text = text, fontSize = 13.sp, color = AppOnSurfaceVariant)
    }
}

/**
 * Confirmation dialog for A3 decisions and P4 controls. Shows the effect
 * explanation and an optional reason field; nothing is submitted until the
 * user confirms, and the caller still refreshes authoritative server state.
 */
@Composable
fun ConfirmActionDialog(
    title: String,
    message: String,
    confirmLabel: String,
    destructive: Boolean,
    onConfirm: (reason: String) -> Unit,
    onDismiss: () -> Unit,
    reasonLabel: String? = null,
    reasonRequired: Boolean = false,
    confirmEnabled: Boolean = true,
) {
    var reason by remember { mutableStateOf("") }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(title, fontWeight = FontWeight.SemiBold) },
        text = {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .verticalScroll(rememberScrollState()),
            ) {
                Text(message, fontSize = 14.sp, lineHeight = 20.sp)
                if (reasonLabel != null) {
                    Spacer(Modifier.height(12.dp))
                    OutlinedTextField(
                        value = reason,
                        onValueChange = { reason = it },
                        label = { Text(reasonLabel) },
                        modifier = Modifier.fillMaxWidth(),
                        maxLines = 4,
                        enabled = confirmEnabled,
                    )
                }
            }
        },
        confirmButton = {
            Button(
                onClick = { onConfirm(reason) },
                enabled = confirmEnabled && (!reasonRequired || reason.isNotBlank()),
                colors = if (destructive) {
                    ButtonDefaults.buttonColors(containerColor = MaterialTheme.colorScheme.error)
                } else {
                    ButtonDefaults.buttonColors()
                },
            ) {
                Text(confirmLabel)
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss, enabled = true) { Text("Cancel") }
        },
    )
}

@Composable
fun SectionHeader(text: String, modifier: Modifier = Modifier) {
    Text(
        text = text,
        modifier = modifier.padding(top = 4.dp),
        fontSize = 12.sp,
        fontWeight = FontWeight.SemiBold,
        color = AppOnSurfaceVariant,
        letterSpacing = 0.4.sp,
        maxLines = 1,
        overflow = TextOverflow.Ellipsis,
    )
}

/**
 * Selectable row for one project from `GET /api/v1/projects`.
 *
 * Shows only bounded registry metadata: display name/id, host label,
 * registration state, worker online state and node counts. The coordinator
 * never returns Host filesystem paths and this row never invents them.
 */
@Composable
fun ProjectOptionRow(
    project: ProjectSummary,
    selected: Boolean,
    onClick: () -> Unit,
    enabled: Boolean = true,
    modifier: Modifier = Modifier,
) {
    val title = if (project.displayLabel == project.projectId) {
        project.projectId
    } else {
        "${project.displayLabel} · ${project.projectId}"
    }
    val host = project.hostDisplayLabel.ifEmpty { "no host label" }
    val registration = if (project.registered) "registered" else "unregistered (legacy)"
    val workerStatus = when (project.workerOnline) {
        true -> "worker online"
        false -> "worker offline"
        null -> "worker status unknown"
    }
    val nodeText = "${project.onlineNodeCount}/${project.nodeCount} node${if (project.nodeCount == 1) "" else "s"} online"
    Row(
        modifier = modifier
            .fillMaxWidth()
            .selectable(selected = selected, onClick = onClick, enabled = enabled)
            .padding(vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        RadioButton(selected = selected, onClick = null, enabled = enabled)
        Spacer(Modifier.width(8.dp))
        Column(Modifier.weight(1f)) {
            Text(text = title, fontSize = 13.sp, fontWeight = FontWeight.Medium)
            Text(
                text = "host: $host · $registration · $workerStatus",
                fontSize = 11.sp,
                color = AppOnSurfaceVariant,
            )
            Text(
                text = "$nodeText · kind: ${project.kindLabel}",
                fontSize = 11.sp,
                color = AppOnSurfaceVariant,
            )
            project.sourceLabel.trim().takeIf { it.isNotEmpty() }?.let { source ->
                Text(text = "source: $source", fontSize = 11.sp, color = AppOnSurfaceVariant)
            }
        }
    }
}
