package com.agentconsistency.nodeclient.android.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.agentconsistency.nodeclient.core.logic.SteerPlanner
import com.agentconsistency.nodeclient.core.logic.SteerResult
import com.agentconsistency.nodeclient.core.models.TaskDetail
import com.agentconsistency.nodeclient.core.state.ClientUiState

/**
 * Soft active-turn steer card (P4 `STEER_RUN`).
 *
 * - Input is enabled only while the task phase is PREPARING/CORRECTING/RUNNING,
 *   the current run/epoch is known, no steer command is already in flight and
 *   no hard control request is in flight.
 * - Stop/cancel remain available independently while a steer is pending; the
 *   steer controls are disabled while a hard control is in flight.
 * - Sending posts directly (no confirmation dialog). The queued 202 never
 *   claims delivery: status is read from the refreshed `latestControlCommand`
 *   (PENDING/DELIVERED/ACCEPTED → not confirmed; APPLIED delivered; REJECTED,
 *   UNSUPPORTED, UNKNOWN, EXPIRED from the node receipt).
 * - The instruction stays in the editor on failure (including conflicts) and
 *   clears only after a server-accepted 202; validation happens locally first.
 */
@Composable
fun SteerCard(
    task: TaskDetail,
    state: ClientUiState,
    onSendSteer: (TaskDetail, String, String?, (SteerResult) -> Unit) -> Unit,
) {
    val control = SteerPlanner.evaluate(
        task = task,
        steerRequestInFlight = state.steerInFlight,
        controlRequestInFlight = state.controlInFlight != null,
    )
    if (!control.visible) return

    var instruction by rememberSaveable(task.taskId) { mutableStateOf("") }
    var localNotice by remember(task.taskId) { mutableStateOf<String?>(null) }

    SectionCard(title = "Steer active turn (soft)") {
        Text(
            text = SteerPlanner.NOTE,
            fontSize = 12.sp,
            color = AppOnSurfaceVariant,
            lineHeight = 17.sp,
        )
        Spacer(Modifier.height(8.dp))

        control.status?.let { status ->
            ToneBanner(
                tone = status.tone,
                title = status.headline,
                message = status.detail,
            )
            Spacer(Modifier.height(6.dp))
        }

        control.stateText?.let { text ->
            val colors = toneColors(control.stateTone)
            Text(
                text = text,
                fontSize = 12.sp,
                color = colors.content,
                lineHeight = 17.sp,
                modifier = Modifier
                    .fillMaxWidth()
                    .background(colors.container, RoundedCornerShape(8.dp))
                    .border(1.dp, colors.border, RoundedCornerShape(8.dp))
                    .padding(horizontal = 10.dp, vertical = 8.dp),
            )
        }

        control.status?.instructionHeadline?.takeIf { it.isNotEmpty() }?.let { headline ->
            Spacer(Modifier.height(6.dp))
            Text(
                text = headline,
                fontSize = 12.sp,
                fontFamily = FontFamily.Monospace,
                lineHeight = 17.sp,
            )
        }

        if (control.showInput) {
            Spacer(Modifier.height(8.dp))
            OutlinedTextField(
                value = instruction,
                onValueChange = { value ->
                    if (value.length <= SteerPlanner.MAX_INSTRUCTION_LENGTH) {
                        instruction = value
                        if (localNotice != null) localNotice = null
                    }
                },
                label = { Text("Steer instruction (soft guidance)") },
                placeholder = { Text("Guidance for the active turn (1–${SteerPlanner.MAX_INSTRUCTION_LENGTH} characters)") },
                enabled = control.inputAvailable,
                minLines = 3,
                maxLines = 6,
                modifier = Modifier.fillMaxWidth(),
            )
            Spacer(Modifier.height(2.dp))
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    text = "${instruction.length} / ${SteerPlanner.MAX_INSTRUCTION_LENGTH}",
                    fontSize = 11.sp,
                    color = AppOnSurfaceVariant,
                    modifier = Modifier.weight(1f),
                )
                Text(
                    text = "Outer whitespace is trimmed before sending.",
                    fontSize = 11.sp,
                    color = AppOnSurfaceVariant,
                )
            }
            localNotice?.let { notice ->
                Spacer(Modifier.height(4.dp))
                Text(
                    text = notice,
                    fontSize = 12.sp,
                    color = toneColors(com.agentconsistency.nodeclient.core.logic.PresentationTone.ERROR).content,
                    lineHeight = 17.sp,
                )
            }
            Spacer(Modifier.height(6.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(
                    onClick = {
                        val check = SteerPlanner.validateInstruction(instruction)
                        if (check.error != null) {
                            localNotice = check.error
                        } else {
                            localNotice = null
                            onSendSteer(task, instruction, null) { result ->
                                when (result) {
                                    is SteerResult.Success -> {
                                        instruction = ""
                                        localNotice = null
                                    }

                                    is SteerResult.Failure -> {
                                        localNotice = listOfNotNull(
                                            result.failure.message.takeIf { it.isNotBlank() },
                                            result.failure.hint?.takeIf { it.isNotBlank() }?.let { "— $it" },
                                        ).joinToString(" ")
                                    }
                                }
                            }
                        }
                    },
                    enabled = control.inputAvailable,
                ) {
                    Text("Send steer")
                }
                OutlinedButton(
                    onClick = {
                        instruction = ""
                        localNotice = null
                    },
                    enabled = control.clearAvailable,
                ) {
                    Text("Clear")
                }
            }
            if (state.steerInFlight) {
                LoadingRow("Sending steer instruction…")
            }
        }
    }
}
