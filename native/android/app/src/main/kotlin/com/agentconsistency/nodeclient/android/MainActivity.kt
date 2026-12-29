package com.agentconsistency.nodeclient.android

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.lifecycle.viewmodel.compose.viewModel
import com.agentconsistency.nodeclient.android.ui.NodeClientTheme
import com.agentconsistency.nodeclient.android.ui.RootScreen

/** Single-activity Compose host for the native Android task/approval client. */
class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            NodeClientTheme {
                val viewModel: AppViewModel = viewModel()
                RootScreen(viewModel)
            }
        }
    }
}
