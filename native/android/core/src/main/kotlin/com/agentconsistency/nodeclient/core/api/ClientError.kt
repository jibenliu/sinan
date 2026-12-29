package com.agentconsistency.nodeclient.core.api

import com.agentconsistency.nodeclient.core.config.IdentityMode
import kotlinx.serialization.Serializable
import java.io.IOException
import java.net.ConnectException
import java.net.NoRouteToHostException
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import javax.net.ssl.SSLException

@Serializable
data class ApiErrorPayload(
    val code: String? = null,
    val message: String? = null,
)

/**
 * Normalized client error surfaced by the API layer and shown in the UI.
 *
 * Messages never include request headers, cookies or tokens. Conflict and
 * stale-state errors are explicit so the UI can refresh and retry without
 * pretending a decision or control succeeded.
 */
class ClientError(
    val kind: Kind,
    val status: Int? = null,
    val code: String? = null,
    override val message: String,
) : Exception(message) {
    enum class Kind {
        CONFIGURATION,
        INVALID_REQUEST,
        TRANSPORT,
        TIMEOUT,
        CANCELLED,
        UNAUTHENTICATED,
        FORBIDDEN,
        NOT_FOUND,
        CONFLICT,
        PRECONDITION_FAILED,
        GONE,
        UNSUPPORTED,
        BAD_REQUEST,
        SERVER,
        INVALID_RESPONSE,
        UNEXPECTED_REDIRECT,
    }

    val userFacingMessage: String
        get() {
            val prefix = buildString {
                if (status != null) {
                    append("HTTP ")
                    append(status)
                    if (!code.isNullOrEmpty()) {
                        append(' ')
                        append(code)
                    }
                    append(": ")
                } else if (!code.isNullOrEmpty()) {
                    append(code)
                    append(": ")
                }
            }
            return prefix + message
        }

    val recoverySuggestion: String?
        get() {
            when (code) {
                "KEY_REUSED" -> return "Use a fresh client task id (or reload the form), then retry. The previous idempotency key was used with a different request."
                "TASK_ALREADY_EXISTS", "TASK_EXISTS" -> return "A task with this client task id already exists. Generate a new client task id and retry."
                "APPROVAL_STALE", "REV_CONFLICT", "APPROVAL_FINAL" -> return "The task or approval changed since it was loaded. Refresh to see the current state before acting again."
                "GOAL_VERSION_CONFLICT" -> return "The task's goal version changed since it was loaded. Refresh the task and review the current goal before revising again."
                "RUN_NOT_FOUND", "NO_NODE_TARGET" -> return "The task changed since it was loaded. Refresh the task and check its current phase and execution node."
                "BOUND_DIGEST_MISMATCH" -> return "The approval binding changed. Refresh the task and review the approval again."
                "EXPIRED", "APPROVAL_EXPIRED" -> return "This approval has expired. Refresh the task to see the current state."
                "INVALID_TASK_STATE", "NO_ACTIVE_RUN", "RUN_CONFLICT", "EPOCH_STALE" -> return "The task phase changed. Refresh the task and choose an available action."
                "CONTROL_IN_PROGRESS" -> return "A control command is already in flight for this task. Wait for the node receipt and refresh."
                "STEER_IN_PROGRESS" -> return "Another steer command is already in flight for this run. Wait for its terminal receipt and refresh."
                "EPOCH_UNAVAILABLE" -> return "The current run epoch is not exposed yet. Refresh the task and retry."
                "CONTROL_NOT_RETRYABLE" -> return "The latest control command cannot be retried in this state. Refresh the task; retry is available only after a degraded receipt (UNSUPPORTED/REJECTED/UNKNOWN/EXPIRED)."
                "FORBIDDEN" -> return "Your identity or project claims are not authorized for this action."
                "NODE_FORBIDDEN" -> return "Run takeover is a user-only action; retry without node credentials (this app never sends X-Node-* for takeover)."
                "TARGET_NODE_UNAVAILABLE" -> return "The target node is unknown, offline, or from another project. Refresh nodes and choose an online target node in the same project, or use same-node takeover."
                "INVALID_PROJECT_CLAIMS" -> return "The edge injected invalid project claims. Check the OIDC group-to-project mapping."
                "COORDINATOR_UNAVAILABLE" -> return "The web proxy could not reach the coordinator. Check the coordinator service and retry."
                else -> Unit
            }
            return when (kind) {
                Kind.UNAUTHENTICATED, Kind.UNEXPECTED_REDIRECT ->
                    "Sign in through the web login again, or check that the app identity mode matches the web/edge identity mode."
                Kind.FORBIDDEN -> "Your identity or project claims are not authorized for this action."
                Kind.CONFLICT, Kind.PRECONDITION_FAILED, Kind.GONE ->
                    "Refresh the task; the server state changed since it was loaded."
                Kind.TRANSPORT, Kind.TIMEOUT, Kind.SERVER ->
                    "Check connectivity to the web client/edge and retry. Auto-refresh will retry while the screen is open."
                Kind.CANCELLED -> null
                else -> null
            }
        }

    val isUnauthenticated: Boolean
        get() = kind == Kind.UNAUTHENTICATED || kind == Kind.UNEXPECTED_REDIRECT

    val isStaleConflict: Boolean
        get() = kind == Kind.CONFLICT || kind == Kind.PRECONDITION_FAILED || kind == Kind.GONE

    val isRetryable: Boolean
        get() = kind == Kind.TRANSPORT || kind == Kind.TIMEOUT || kind == Kind.SERVER

    /** User-facing message plus recovery hint, used by controllers/UI. */
    val detailedMessage: String
        get() = listOfNotNull(userFacingMessage, recoverySuggestion?.let { "— $it" }).joinToString(" ")

    override fun toString(): String = "ClientError(kind=$kind, status=$status, code=$code, message=$message)"

    companion object {
        fun configuration(message: String): ClientError = ClientError(Kind.CONFIGURATION, message = message)

        fun invalidRequest(message: String): ClientError = ClientError(Kind.INVALID_REQUEST, message = message)

        /**
         * Map an HTTP response (or transport failure) into a [ClientError].
         * HTML sign-in pages and 3xx redirects are treated as authentication
         * problems in trusted mode rather than decoded as JSON.
         */
        fun mapHttp(
            status: Int,
            data: ByteArray,
            contentType: String?,
            identityMode: IdentityMode,
        ): ClientError {
            val payload = try {
                if (data.isEmpty()) null else JsonSupport.json.decodeFromString<ApiErrorPayload>(data.decodeToString())
            } catch (_: Exception) {
                null
            }
            val code = payload?.code?.trim()?.takeIf { it.isNotEmpty() }
            val rawMessage = payload?.message?.trim()?.takeIf { it.isNotEmpty() }
            val serverMessage = rawMessage?.let { if (it.length > 240) it.take(240) else it }

            if (status in 300..399) {
                return if (identityMode == IdentityMode.TRUSTED) {
                    ClientError(
                        kind = Kind.UNAUTHENTICATED,
                        status = status,
                        code = code,
                        message = "The edge redirected the request to sign in. Sign in through the web login again.",
                    )
                } else {
                    ClientError(
                        kind = Kind.UNEXPECTED_REDIRECT,
                        status = status,
                        code = code,
                        message = "Unexpected HTTP $status redirect. Check the base URL and that the web client is running with identity mode dev.",
                    )
                }
            }

            if (isHtmlResponse(data, contentType)) {
                return if (identityMode == IdentityMode.TRUSTED) {
                    ClientError(
                        kind = Kind.UNAUTHENTICATED,
                        status = status,
                        code = code,
                        message = "The edge returned a sign-in page instead of JSON. Sign in through the web login again.",
                    )
                } else {
                    ClientError(
                        kind = Kind.INVALID_RESPONSE,
                        status = status,
                        code = code,
                        message = "The web endpoint returned an HTML page instead of JSON. Check the base URL.",
                    )
                }
            }

            fun make(kind: Kind, defaultMessage: String): ClientError =
                ClientError(kind = kind, status = status, code = code, message = serverMessage ?: defaultMessage)

            return when (status) {
                400 -> make(Kind.BAD_REQUEST, "The request was rejected as invalid.")
                401 -> make(Kind.UNAUTHENTICATED, "Authentication is required.")
                403 -> make(Kind.FORBIDDEN, "The request is not authorized.")
                404 -> make(Kind.NOT_FOUND, "The requested resource was not found.")
                409 -> make(Kind.CONFLICT, "The request conflicts with the current task state.")
                410 -> make(Kind.GONE, "The resource is no longer available (for example an expired approval).")
                412 -> make(Kind.PRECONDITION_FAILED, "The request precondition failed (stale revision or binding).")
                422 -> make(Kind.UNSUPPORTED, "The requested operation is not supported in the current state.")
                in 500..599 -> make(Kind.SERVER, "The server returned HTTP $status.")
                else -> make(Kind.BAD_REQUEST, "The server returned HTTP $status.")
            }
        }

        /** Map a transport-layer exception into a user-facing [ClientError]. */
        fun fromException(error: Throwable): ClientError {
            val detail = error.message?.trim().orEmpty()
            return when (error) {
                is ClientError -> error
                is SocketTimeoutException -> ClientError(
                    kind = Kind.TIMEOUT,
                    message = "The request timed out.",
                )
                is ConnectException -> ClientError(
                    kind = Kind.TRANSPORT,
                    message = "Could not connect to the web client or edge. Is it running and reachable?",
                )
                is UnknownHostException -> ClientError(
                    kind = Kind.TRANSPORT,
                    message = "The host could not be resolved.",
                )
                is NoRouteToHostException -> ClientError(
                    kind = Kind.TRANSPORT,
                    message = "No route to the host. Check your network connection.",
                )
                is SSLException -> ClientError(
                    kind = Kind.TRANSPORT,
                    message = "The TLS connection to the edge could not be established.",
                )
                is IOException -> ClientError(
                    kind = Kind.TRANSPORT,
                    message = if (detail.isEmpty()) "Network error while contacting the web client or edge." else "Network error: $detail",
                )
                else -> ClientError(
                    kind = Kind.TRANSPORT,
                    message = detail.ifEmpty { "Unexpected network error." },
                )
            }
        }

        fun isHtmlResponse(data: ByteArray, contentType: String?): Boolean {
            if (contentType?.lowercase()?.contains("text/html") == true) return true
            if (data.isEmpty()) return false
            val prefix = data.copyOfRange(0, minOf(data.size, 64)).decodeToString().trim().lowercase()
            return prefix.startsWith("<!doctype html") || prefix.startsWith("<html") || prefix.startsWith("<")
        }
    }
}
