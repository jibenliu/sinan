package com.agentconsistency.nodeclient.android.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.agentconsistency.nodeclient.android.platform.WebLoginWebView
import com.agentconsistency.nodeclient.core.config.IdentityMode
import com.agentconsistency.nodeclient.core.logic.PresentationTone
import com.agentconsistency.nodeclient.core.state.ClientUiState

/**
 * Trusted-mode web-login screen: hosts the edge login WebView, shows
 * verification state and lets the user reload or cancel. The cookie header is
 * never rendered; verification happens in `ClientController.completeLogin`.
 */
@Composable
fun LoginScreen(
    state: ClientUiState,
    onAuthenticated: (String) -> Unit,
    onClearError: () -> Unit,
) {
    var attempt by remember { mutableStateOf(0) }
    var runtimeError by remember { mutableStateOf<String?>(null) }
    val config = state.activeConfiguration
    val error = runtimeError ?: state.loginVerificationError

    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(start = 12.dp, end = 12.dp, top = 8.dp, bottom = 8.dp),
    ) {
        Text(
            text = "Sign in through the Caddy/oauth2-proxy edge. After the IdP login, the app reads the edge session cookie and verifies it with GET /identity. No IdP client secret is embedded; cookies are never logged or written to settings.",
            fontSize = 12.sp,
            color = AppOnSurfaceVariant,
            lineHeight = 17.sp,
        )
        Spacer(Modifier.height(6.dp))
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                text = if (state.isCompletingLogin) "Verifying edge session…" else "Complete the login in the web view below.",
                fontSize = 12.sp,
                color = AppOnSurfaceVariant,
                modifier = Modifier.weight(1f),
            )
            TextButton(
                onClick = {
                    runtimeError = null
                    onClearError()
                    attempt += 1
                },
                enabled = !state.isCompletingLogin,
            ) { Text("Reload") }
        }
        if (state.isCompletingLogin) {
            LinearProgressIndicator(modifier = Modifier.fillMaxWidth().padding(bottom = 6.dp))
        }
        if (error != null) {
            ToneBanner(
                tone = PresentationTone.ERROR,
                title = "Web login",
                message = error,
                onDismiss = { runtimeError = null; onClearError() },
                modifier = Modifier.padding(bottom = 8.dp),
            )
        }
        Box(modifier = Modifier.weight(1f).fillMaxWidth()) {
            if (config != null && config.identityMode == IdentityMode.TRUSTED) {
                key(attempt) {
                    WebLoginWebView(
                        baseUrl = config.baseUrl,
                        loginUrl = config.identityUrl,
                        onAuthenticated = { cookieHeader ->
                            runtimeError = null
                            onAuthenticated(cookieHeader)
                        },
                        onFailure = { message -> runtimeError = message },
                        modifier = Modifier.fillMaxSize(),
                    )
                }
            } else {
                EmptyState(
                    title = "Trusted mode not configured",
                    message = "Apply a trusted identity configuration in Settings first.",
                )
            }
        }
    }
}
