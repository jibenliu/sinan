package com.agentconsistency.nodeclient.core.state

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.api.HttpTransport
import com.agentconsistency.nodeclient.core.api.LiveHttpTransport
import com.agentconsistency.nodeclient.core.api.NodeClientApi
import com.agentconsistency.nodeclient.core.config.ClientConfiguration
import com.agentconsistency.nodeclient.core.config.ClientConfigurationIssue
import com.agentconsistency.nodeclient.core.config.ClientConfigurationResolver
import com.agentconsistency.nodeclient.core.config.IdentityMode
import com.agentconsistency.nodeclient.core.config.ResolvedClientConfiguration
import com.agentconsistency.nodeclient.core.logic.PresentationTone
import com.agentconsistency.nodeclient.core.logic.TaskQueryService
import com.agentconsistency.nodeclient.core.session.ClientIdentity
import com.agentconsistency.nodeclient.core.session.IdentityInfo
import com.agentconsistency.nodeclient.core.session.TrustedWebSession
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update

/**
 * Shared state, identity/session and configuration engine behind [ClientController].
 *
 * Owns the [ClientUiState] store, derives the current identity, builds API and
 * query-service clients, establishes dev/trusted sessions and handles trusted
 * session expiry. It never logs or persists cookies/tokens; the trusted-session
 * cookie stays in memory (and in the Android WebView's own cookie store).
 *
 * Feature orchestration lives in sibling coordinators that access this engine
 * through [ClientControllerContext].
 */
internal class ClientControllerRuntime(
    private val settingsStore: ClientSettingsStore,
    private val transportFactory: () -> HttpTransport,
    override val clock: () -> Long,
) : ClientControllerContext {
    private val resolver = ClientConfigurationResolver()
    override val state: MutableStateFlow<ClientUiState> =
        MutableStateFlow(initialState(settingsStore, resolver))

    private var started = false
    override var projectsGeneration = 0
        private set

    // MARK: - Derived helpers

    override fun currentIdentity(): ClientIdentity? {
        val config = state.value.activeConfiguration ?: return null
        return when (config.identityMode) {
            IdentityMode.DEV -> config.devActor?.takeIf { it.isNotEmpty() }?.let { ClientIdentity.Dev(it) }
            IdentityMode.TRUSTED -> state.value.trustedSession?.let { ClientIdentity.Trusted(it) }
        }
    }

    override fun makeService(): TaskQueryService? {
        val config = state.value.activeConfiguration ?: return null
        val identity = currentIdentity() ?: return null
        return TaskQueryService(NodeClientApi(config, identity, transportFactory()))
    }

    override fun makeApi(config: ResolvedClientConfiguration, identity: ClientIdentity): NodeClientApi =
        NodeClientApi(config, identity, transportFactory())

    override fun nextProjectsGeneration(): Int {
        projectsGeneration += 1
        return projectsGeneration
    }

    // MARK: - Lifecycle / configuration

    suspend fun start(refresh: ClientTaskQueryCoordinator) {
        if (started) return
        started = true
        establishIdentityAndLoad(refresh)
    }

    /** Implementation of [ClientController.applyConfiguration]. */
    suspend fun applyConfiguration(
        draft: ClientConfiguration,
        refresh: ClientTaskQueryCoordinator,
    ): List<ClientConfigurationIssue> {
        val resolution = resolver.resolve(draft)
        val resolved = resolution.configuration
        if (!resolution.isValid || resolved == null) {
            state.update { it.copy(configurationIssues = resolution.issues) }
            return resolution.issues
        }

        val previous = state.value.activeConfiguration
        val originOrModeChanged = previous == null ||
            previous.baseUrl != resolved.baseUrl ||
            previous.identityMode != resolved.identityMode
        val devActorChanged = previous != null && previous.devActor != resolved.devActor

        state.update {
            it.copy(
                configuration = draft,
                activeConfiguration = resolved,
                configurationIssues = emptyList(),
            )
        }
        settingsStore.save(draft)

        if (originOrModeChanged) {
            projectsGeneration += 1
            state.update { originOrModeChangedState(it) }
        } else if (devActorChanged) {
            // Accessible projects are filtered per caller identity; the dev
            // actor change invalidates discovery even though origin/mode match.
            projectsGeneration += 1
            state.update { clearedProjects(it) }
        }
        started = true
        establishIdentityAndLoad(refresh)
        return emptyList()
    }

    suspend fun resetToDefaults(refresh: ClientTaskQueryCoordinator): List<ClientConfigurationIssue> =
        applyConfiguration(ClientConfiguration.default, refresh)

    private suspend fun establishIdentityAndLoad(refresh: ClientTaskQueryCoordinator) {
        val config = state.value.activeConfiguration ?: return
        val identity = currentIdentity()
        if (identity == null) {
            if (config.identityMode == IdentityMode.TRUSTED) {
                state.update { it.copy(needsSignIn = true, tasks = emptyList(), taskDetail = null) }
            }
            return
        }
        val api = makeApi(config, identity)
        try {
            val info = api.fetchIdentity()
            when (config.identityMode) {
                IdentityMode.DEV -> {
                    if (info.isTrusted) {
                        val message = "The web endpoint reports trusted-header identity, but this app is configured for dev mode. Switch to Trusted web login or start the web client in dev mode."
                        state.update { it.copy(identityError = message, tasksError = message) }
                        return
                    }
                    state.update { it.copy(identityInfo = info, needsSignIn = false, identityError = null) }
                    refresh.refreshAll(silent = false)
                }

                IdentityMode.TRUSTED -> {
                    if (!info.isTrusted || !info.isAuthenticated || info.trimmedActor.isNullOrEmpty()) {
                        handleSessionExpired("The web session is not authenticated. Sign in through the web login.")
                        return
                    }
                    val current = state.value.trustedSession
                    val refreshed = identity as? ClientIdentity.Trusted
                    val session = current?.replacingIdentity(info)
                        ?: refreshed?.session?.replacingIdentity(info)
                    state.update {
                        it.copy(
                            trustedSession = session,
                            identityInfo = info,
                            needsSignIn = false,
                            identityError = null,
                        )
                    }
                    refresh.refreshAll(silent = false)
                }
            }
        } catch (error: CancellationException) {
            throw error
        } catch (error: ClientError) {
            if (handleUnauthenticatedIfNeeded(error)) return
            val message = error.detailedMessage
            state.update { it.copy(identityError = message, tasksError = message) }
        } catch (error: Exception) {
            val message = error.message ?: "Could not verify identity with the web client/edge."
            state.update { it.copy(identityError = message, tasksError = message) }
        }
    }

    private fun handleSessionExpired(message: String) {
        projectsGeneration += 1
        state.update { sessionExpiredState(it, message) }
    }

    /**
     * Returns true when the error represents an expired/missing trusted
     * session that was cleared (so callers should stop and not show a
     * separate error).
     */
    override fun handleUnauthenticatedIfNeeded(error: ClientError): Boolean {
        if (!error.isUnauthenticated) return false
        if (state.value.activeConfiguration?.identityMode != IdentityMode.TRUSTED) return false
        handleSessionExpired(error.detailedMessage)
        return true
    }

    // MARK: - Login / session

    suspend fun completeLogin(cookieHeader: String, refresh: ClientTaskQueryCoordinator) {
        val config = state.value.activeConfiguration
        if (config == null || config.identityMode != IdentityMode.TRUSTED) {
            state.update { it.copy(loginVerificationError = "Trusted web login is only available in trusted mode.") }
            return
        }
        state.update { it.copy(isCompletingLogin = true, loginVerificationError = null) }
        try {
            val trimmed = cookieHeader.trim()
            if (trimmed.isEmpty()) {
                state.update {
                    it.copy(
                        isCompletingLogin = false,
                        loginVerificationError = "No usable edge session cookie was found for ${config.baseUrl.host}. Finish signing in in the web view, then try again.",
                    )
                }
                return
            }
            // Never log or persist the cookie header. It is only used to verify
            // the edge session through GET /identity.
            val placeholder = IdentityInfo(mode = "trusted-header", authenticated = true)
            val bootstrap = makeApi(
                config,
                ClientIdentity.Trusted(TrustedWebSession(cookieHeader = trimmed, identity = placeholder)),
            )
            val info = bootstrap.fetchIdentity()
            if (!info.isTrusted || !info.isAuthenticated || info.trimmedActor.isNullOrEmpty()) {
                state.update {
                    it.copy(
                        isCompletingLogin = false,
                        loginVerificationError = "The edge session did not produce an authenticated trusted subject. Check the OIDC login and project claims.",
                    )
                }
                return
            }
            val session = TrustedWebSession(cookieHeader = trimmed, identity = info)
            state.update {
                it.copy(
                    trustedSession = session,
                    identityInfo = info,
                    needsSignIn = false,
                    identityError = null,
                    loginVerificationError = null,
                    isCompletingLogin = false,
                    notice = Notice(
                        tone = PresentationTone.SUCCESS,
                        title = "Signed in",
                        message = "Signed in as ${info.trimmedActor}.",
                    ),
                )
            }
            refresh.refreshAll(silent = false)
        } catch (error: CancellationException) {
            throw error
        } catch (error: ClientError) {
            state.update { it.copy(isCompletingLogin = false, loginVerificationError = error.detailedMessage) }
        } catch (error: Exception) {
            state.update {
                it.copy(
                    isCompletingLogin = false,
                    loginVerificationError = error.message ?: "Could not verify the web-login session.",
                )
            }
        }
    }

    /** Implementation of [ClientController.forgetSession]. */
    fun forgetSession() {
        projectsGeneration += 1
        state.update {
            forgottenSessionState(
                it,
                Notice(
                    tone = PresentationTone.INFO,
                    title = "Signed out locally",
                    message = "The in-memory API session was cleared. The WebView may still hold the edge SSO cookie until it expires or you sign out at the edge.",
                ),
            )
        }
    }
}
