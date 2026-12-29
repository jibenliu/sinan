package com.agentconsistency.nodeclient.core.state

import com.agentconsistency.nodeclient.core.config.ClientConfiguration
import com.agentconsistency.nodeclient.core.config.ClientConfigurationIssue
import com.agentconsistency.nodeclient.core.config.IdentityMode
import com.agentconsistency.nodeclient.core.config.ResolvedClientConfiguration
import com.agentconsistency.nodeclient.core.logic.ControlOutcome
import com.agentconsistency.nodeclient.core.logic.DecisionOutcome
import com.agentconsistency.nodeclient.core.logic.GoalRevisionOutcome
import com.agentconsistency.nodeclient.core.logic.PresentationTone
import com.agentconsistency.nodeclient.core.logic.ProjectTaskTools
import com.agentconsistency.nodeclient.core.logic.SteerOutcome
import com.agentconsistency.nodeclient.core.models.TakeoverOutcome
import com.agentconsistency.nodeclient.core.models.ContextManifestSummary
import com.agentconsistency.nodeclient.core.models.NodeInfo
import com.agentconsistency.nodeclient.core.models.ProjectSummary
import com.agentconsistency.nodeclient.core.models.TaskDetail
import com.agentconsistency.nodeclient.core.models.TaskListItem
import com.agentconsistency.nodeclient.core.session.IdentityInfo
import com.agentconsistency.nodeclient.core.session.TrustedWebSession
import kotlinx.coroutines.flow.StateFlow

/** Persistent non-secret client settings storage (SharedPreferences on Android). */
interface ClientSettingsStore {
    fun load(): ClientConfiguration?
    fun save(configuration: ClientConfiguration)
}

/** In-memory settings store for tests and previews. */
class InMemoryClientSettingsStore(
    initial: ClientConfiguration? = null,
) : ClientSettingsStore {
    var stored: ClientConfiguration? = initial
    override fun load(): ClientConfiguration? = stored
    override fun save(configuration: ClientConfiguration) {
        stored = configuration
    }
}

data class Notice(
    val tone: PresentationTone,
    val title: String?,
    val message: String,
)

data class ActionError(
    val title: String,
    val message: String,
    val hint: String?,
)

/** UI state owned by [ClientController]. Immutable; collected by Compose. */
data class ClientUiState(
    val configuration: ClientConfiguration = ClientConfiguration.default,
    val activeConfiguration: ResolvedClientConfiguration? = null,
    val configurationIssues: List<ClientConfigurationIssue> = emptyList(),

    val identityInfo: IdentityInfo? = null,
    val trustedSession: TrustedWebSession? = null,
    val needsSignIn: Boolean = false,
    val identityError: String? = null,

    val tasks: List<TaskListItem> = emptyList(),
    val tasksError: String? = null,
    val isLoadingTasks: Boolean = false,
    val tasksUpdatedAt: Long? = null,
    val isRefreshing: Boolean = false,

    val selectedTaskId: String? = null,
    val taskDetail: TaskDetail? = null,
    val detailError: String? = null,
    val isLoadingDetail: Boolean = false,
    val detailUpdatedAt: Long? = null,

    val decisionInFlight: String? = null,
    val decisionBanner: DecisionOutcome? = null,
    val controlInFlight: String? = null,
    val controlBanner: ControlOutcome? = null,
    val outputApplyRetryInFlight: Boolean = false,
    val steerInFlight: Boolean = false,
    val steerBanner: SteerOutcome? = null,
    val takeoverInFlight: Boolean = false,
    val takeoverBanner: TakeoverOutcome? = null,
    /** Locally tracked queued takeover (cleared once the new run appears or the task changes). */
    val takeoverQueued: TakeoverOutcome? = null,
    val goalRevisionInFlight: Boolean = false,
    val goalBanner: GoalRevisionOutcome? = null,
    val actionError: ActionError? = null,
    val isCreating: Boolean = false,

    // Q6 context-manifest audit summaries for the selected task (newest first;
    // summary metadata only — raw evidence refs/contents are never retained).
    val contextManifests: List<ContextManifestSummary> = emptyList(),
    val contextManifestsError: String? = null,
    val isLoadingContextManifests: Boolean = false,
    val contextManifestsUpdatedAt: Long? = null,
    val contextManifestsTaskID: String? = null,
    val contextManifestsHasMore: Boolean = false,
    val contextManifestsCanLoadMore: Boolean = false,
    val contextManifestsNextCursor: String = "",
    val contextManifestsPagesLoaded: Int = 0,

    val nodes: List<NodeInfo> = emptyList(),
    val nodesError: String? = null,
    val isLoadingNodes: Boolean = false,
    /** Project id the current `nodes` list/error belongs to (null before first load). */
    val nodesProjectId: String? = null,
    val nodesUpdatedAt: Long? = null,

    // Accessible projects from `GET /api/v1/projects` (coordinator-filtered
    // for the caller's identity/claims; bounded metadata only). Loading is
    // triggered explicitly from Settings/Create task and does not block task
    // refresh or writes.
    val projects: List<ProjectSummary> = emptyList(),
    val projectsError: String? = null,
    val isLoadingProjects: Boolean = false,
    val projectsUpdatedAt: Long? = null,

    val isCompletingLogin: Boolean = false,
    val loginVerificationError: String? = null,
    val notice: Notice? = null,
) {
    val taskTools: ProjectTaskTools
        get() = if (!isLoadingNodes && nodesError == null) ProjectTaskTools(nodesProjectId, nodes)
            else ProjectTaskTools()

    val projectId: String
        get() = activeConfiguration?.projectId ?: configuration.projectId

    val identityMode: IdentityMode
        get() = activeConfiguration?.identityMode ?: configuration.identityMode

    val isTrustedMode: Boolean get() = identityMode == IdentityMode.TRUSTED

    val baseUrlString: String
        get() = activeConfiguration?.baseUrl?.origin ?: configuration.baseUrl

    val isSignedIn: Boolean get() = trustedSession != null

    val canSignIn: Boolean get() = isTrustedMode && activeConfiguration != null

    /** Identity ready enough to issue API requests. */
    val canUseApi: Boolean
        get() {
            val config = activeConfiguration ?: return false
            return when (config.identityMode) {
                IdentityMode.DEV -> !config.devActor.isNullOrEmpty()
                IdentityMode.TRUSTED -> trustedSession != null
            }
        }

    val loginUrl: String?
        get() = activeConfiguration?.takeIf { it.identityMode == IdentityMode.TRUSTED }?.identityUrl

    val identitySummary: String
        get() = when (identityMode) {
            IdentityMode.DEV -> "Dev actor: ${activeConfiguration?.devActor ?: configuration.devActor}"
            IdentityMode.TRUSTED -> {
                val session = trustedSession
                if (session != null) {
                    val projects = session.projects.takeIf { it.isNotEmpty() }?.joinToString(", ") ?: "no project claims"
                    "Signed in as ${session.actor ?: "unknown"} · projects: $projects"
                } else {
                    "Not signed in — use Sign in"
                }
            }
        }

    val signInPrompt: String?
        get() {
            if (!isTrustedMode || trustedSession != null) return null
            return identityError ?: "Sign in through the web login to load tasks and decide approvals."
        }

    /** True while a decision, control/steer, P3 revision or task creation is in flight. */
    val isWriteInFlight: Boolean
        get() = decisionInFlight != null || controlInFlight != null || steerInFlight || takeoverInFlight ||
            outputApplyRetryInFlight || goalRevisionInFlight || isCreating
}
