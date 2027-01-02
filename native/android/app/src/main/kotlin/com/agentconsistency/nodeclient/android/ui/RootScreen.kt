package com.agentconsistency.nodeclient.android.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExtendedFloatingActionButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.agentconsistency.nodeclient.android.AppViewModel
import com.agentconsistency.nodeclient.core.logic.PresentationTone
import com.agentconsistency.nodeclient.core.logic.TaskCreateDraft

private sealed interface AppScreen {
    data object TaskList : AppScreen
    data object CreateTask : AppScreen
    data object Settings : AppScreen
    data object Login : AppScreen
    data class TaskDetail(val taskId: String) : AppScreen
    data class ReviseGoal(val taskId: String) : AppScreen
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun RootScreen(viewModel: AppViewModel) {
    val state by viewModel.state.collectAsStateWithLifecycle()
    var screen by remember { mutableStateOf<AppScreen>(AppScreen.TaskList) }
    var createDraft by remember { mutableStateOf(TaskCreateDraft.sample()) }

    LaunchedEffect(Unit) { viewModel.start() }

    val lifecycleOwner = LocalLifecycleOwner.current
    DisposableEffect(lifecycleOwner) {
        val observer = LifecycleEventObserver { _, event ->
            when (event) {
                Lifecycle.Event.ON_START -> viewModel.setForeground(true)
                Lifecycle.Event.ON_STOP -> viewModel.setForeground(false)
                else -> Unit
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose { lifecycleOwner.lifecycle.removeObserver(observer) }
    }

    // Session expiry while viewing a detail or the P3 editor returns to the list with the sign-in prompt.
    LaunchedEffect(state.needsSignIn, screen) {
        if (state.needsSignIn && (screen is AppScreen.TaskDetail || screen is AppScreen.ReviseGoal)) {
            viewModel.closeTask()
            screen = AppScreen.TaskList
        }
    }
    // Successful trusted login (verified via /identity) returns to the task list.
    LaunchedEffect(state.isSignedIn, screen) {
        if (state.isSignedIn && screen is AppScreen.Login) {
            screen = AppScreen.TaskList
        }
    }

    fun openCreate() {
        viewModel.clearNodes()
        createDraft = TaskCreateDraft.sample(projectId = state.projectId)
        viewModel.loadProjects()
        screen = AppScreen.CreateTask
    }

    fun navigateBack() {
        when (val current = screen) {
            is AppScreen.TaskDetail -> {
                viewModel.closeTask()
                screen = AppScreen.TaskList
            }

            is AppScreen.ReviseGoal -> screen = AppScreen.TaskDetail(current.taskId)
            AppScreen.CreateTask -> screen = AppScreen.TaskList
            AppScreen.Settings -> screen = AppScreen.TaskList
            AppScreen.Login -> {
                viewModel.clearLoginError()
                screen = AppScreen.TaskList
            }

            AppScreen.TaskList -> Unit
        }
    }

    BackHandler(enabled = screen != AppScreen.TaskList) { navigateBack() }

    val title = when (screen) {
        AppScreen.TaskList -> "Tasks"
        AppScreen.CreateTask -> "Create task"
        AppScreen.Settings -> "Settings"
        AppScreen.Login -> "Web login"
        is AppScreen.TaskDetail -> "Task detail"
        is AppScreen.ReviseGoal -> "Revise goal (P3)"
    }

    Scaffold(
        containerColor = AppBackground,
        topBar = {
            TopAppBar(
                title = { Text(title) },
                navigationIcon = {
                    if (screen != AppScreen.TaskList) {
                        IconButton(onClick = { navigateBack() }) {
                            Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back")
                        }
                    }
                },
                actions = {
                    when (screen) {
                        AppScreen.TaskList -> {
                            IconButton(onClick = { viewModel.refreshAll() }) {
                                Icon(Icons.Default.Refresh, contentDescription = "Refresh tasks")
                            }
                            IconButton(onClick = {
                                viewModel.loadProjects()
                                screen = AppScreen.Settings
                            }) {
                                Icon(Icons.Default.Settings, contentDescription = "Settings")
                            }
                        }

                        is AppScreen.TaskDetail -> {
                            IconButton(onClick = { viewModel.refreshAll() }) {
                                Icon(Icons.Default.Refresh, contentDescription = "Refresh task")
                            }
                        }

                        else -> Unit
                    }
                },
            )
        },
        floatingActionButton = {
            if (screen == AppScreen.TaskList) {
                ExtendedFloatingActionButton(
                    onClick = { openCreate() },
                    icon = { Icon(Icons.Default.Add, contentDescription = null) },
                    text = { Text("New task") },
                )
            }
        },
    ) { innerPadding ->
        Column(modifier = Modifier.padding(innerPadding).fillMaxSize()) {
            state.notice?.let { notice ->
                ToneBanner(
                    tone = notice.tone,
                    title = notice.title,
                    message = notice.message,
                    onDismiss = viewModel::dismissNotice,
                    modifier = Modifier.padding(horizontal = 12.dp, vertical = 6.dp),
                )
            }
            state.actionError?.let { error ->
                ToneBanner(
                    tone = PresentationTone.ERROR,
                    title = error.title,
                    message = listOfNotNull(error.message, error.hint?.let { "— $it" }).joinToString(" "),
                    onDismiss = viewModel::dismissActionError,
                    modifier = Modifier.padding(horizontal = 12.dp, vertical = 6.dp),
                )
            }
            when (val current = screen) {
                AppScreen.TaskList -> TaskListScreen(
                    state = state,
                    onOpenTask = { taskId ->
                        viewModel.selectTask(taskId)
                        screen = AppScreen.TaskDetail(taskId)
                    },
                    onCreate = { openCreate() },
                    onRefresh = viewModel::refreshTasks,
                    onSignIn = { screen = AppScreen.Login },
                )

                AppScreen.CreateTask -> CreateTaskScreen(
                    state = state,
                    draft = createDraft,
                    onDraftChange = { updated ->
                        // Editing the project id (manually or via selection) makes
                        // the previously loaded node list stale for the new draft.
                        if (updated.projectId.trim() != createDraft.projectId.trim()) {
                            viewModel.clearNodes()
                        }
                        createDraft = updated
                    },
                    onSelectProject = { project ->
                        if (createDraft.projectId.trim() != project.projectId) {
                            createDraft = createDraft.copy(projectId = project.projectId)
                            viewModel.clearNodes()
                        }
                        // Load nodes for the selected draft project (not the saved
                        // active project) so the picker matches the new project.
                        viewModel.loadNodesForProject(project.projectId)
                    },
                    onRefreshProjects = viewModel::loadProjects,
                    onLoadNodes = { projectId -> viewModel.loadNodesForProject(projectId) },
                    onClearNodes = viewModel::clearNodes,
                    onCreate = { draft, callback -> viewModel.createTask(draft, callback) },
                    onCreated = { taskId ->
                        screen = AppScreen.TaskDetail(taskId)
                        createDraft = TaskCreateDraft.sample(projectId = state.projectId)
                    },
                )

                AppScreen.Settings -> SettingsScreen(
                    state = state,
                    onApply = { config, done ->
                        viewModel.applyConfiguration(config) { issues ->
                            done(issues)
                            if (issues.isEmpty()) viewModel.loadProjects()
                        }
                    },
                    onReset = { done ->
                        viewModel.resetToDefaults { issues ->
                            done(issues)
                            if (issues.isEmpty()) viewModel.loadProjects()
                        }
                    },
                    onSignIn = { screen = AppScreen.Login },
                    onForget = viewModel::forgetSession,
                    onRefreshProjects = viewModel::loadProjects,
                )

                AppScreen.Login -> LoginScreen(
                    state = state,
                    onAuthenticated = viewModel::completeLogin,
                    onClearError = viewModel::clearLoginError,
                )

                is AppScreen.TaskDetail -> TaskDetailScreen(
                    state = state,
                    onRefresh = viewModel::refreshAll,
                    onDecide = { approval, choice, reason -> viewModel.decide(approval, choice, reason) },
                    onControl = { task, kind, reason, retry -> viewModel.requestControl(task, kind, reason, retry) },
                    onRetryOutputApply = viewModel::retryOutputApply,
                    onDismissDecision = viewModel::dismissDecisionBanner,
                    onDismissControl = viewModel::dismissControlBanner,
                    onReviseGoal = { screen = AppScreen.ReviseGoal(current.taskId) },
                    onDismissGoalBanner = viewModel::dismissGoalBanner,
                    onSendSteer = { task, instruction, reason, callback ->
                        viewModel.requestSteer(task, instruction, reason, callback)
                    },
                    onDismissSteerBanner = viewModel::dismissSteerBanner,
                    onRequestTakeover = { task, reason, targetNodeId, callback ->
                        viewModel.requestTakeover(task, reason, targetNodeId, callback)
                    },
                    onDismissTakeoverBanner = viewModel::dismissTakeoverBanner,
                    onLoadTakeoverNodes = viewModel::loadTakeoverNodes,
                    onRefreshContextManifests = viewModel::refreshContextManifests,
                    onLoadMoreContextManifests = viewModel::loadMoreContextManifests,
                    onSignIn = { screen = AppScreen.Login },
                )

                is AppScreen.ReviseGoal -> ReviseGoalScreen(
                    state = state,
                    taskId = current.taskId,
                    onRefresh = viewModel::refreshAll,
                    onSubmit = { draft, callback -> viewModel.reviseGoal(draft, callback) },
                    onReviseSuccess = { screen = AppScreen.TaskDetail(current.taskId) },
                    onBack = { screen = AppScreen.TaskDetail(current.taskId) },
                )
            }
        }
    }
}
