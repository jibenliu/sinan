package com.agentconsistency.nodeclient.core.state

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.api.NodeClientApi
import com.agentconsistency.nodeclient.core.config.ResolvedClientConfiguration
import com.agentconsistency.nodeclient.core.logic.TaskQueryService
import com.agentconsistency.nodeclient.core.session.ClientIdentity
import kotlinx.coroutines.flow.MutableStateFlow

/**
 * Internal seam between [ClientController] and its feature collaborators.
 *
 * [ClientControllerRuntime] owns the [ClientUiState] store, identity/session
 * establishment and API factories. Feature coordinators in sibling files
 * borrow these through this interface and keep their own generation guards.
 * Nothing here is part of the public client API.
 */
internal interface ClientControllerContext {
    /** Mutable UI state store; collaborators update it atomically via [MutableStateFlow.update]. */
    val state: MutableStateFlow<ClientUiState>

    /** Injectable wall clock for `*UpdatedAt` timestamps. */
    val clock: () -> Long

    /** Identity derived from the active configuration/session, or null when not usable. */
    fun currentIdentity(): ClientIdentity?

    /** Query service bound to the current configuration and identity, or null when not usable. */
    fun makeService(): TaskQueryService?

    /** API client bound to an explicit configuration/identity (login and discovery). */
    fun makeApi(config: ResolvedClientConfiguration, identity: ClientIdentity): NodeClientApi

    /** Clear the trusted session when [error] means unauthenticated; returns true if handled. */
    fun handleUnauthenticatedIfNeeded(error: ClientError): Boolean

    /** Current project-discovery generation; bumps invalidate in-flight project loads. */
    val projectsGeneration: Int

    /** Invalidate in-flight project discovery and return the new generation token. */
    fun nextProjectsGeneration(): Int
}
