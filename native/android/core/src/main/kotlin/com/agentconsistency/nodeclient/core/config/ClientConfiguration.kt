package com.agentconsistency.nodeclient.core.config

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import java.util.UUID

/** Identity mode for API requests. */
@Serializable
enum class IdentityMode(
    val wire: String,
    val displayName: String,
    val explanation: String,
) {
    /** Local development: the web client runs with `AC_IDENTITY_MODE=dev` and forwards the explicit `X-Actor` header. */
    @SerialName("dev")
    DEV(
        wire = "dev",
        displayName = "Dev actor",
        explanation = "Local development only. Sends X-Actor to the web client running with AC_IDENTITY_MODE=dev.",
    ),

    /** Production/pilot: sign in through the Caddy + oauth2-proxy edge in a WebView; the API client hands the session cookie to the `/api/v1` routes and never sends `X-Actor`. */
    @SerialName("trusted")
    TRUSTED(
        wire = "trusted",
        displayName = "Trusted web login",
        explanation = "Sign in through the Caddy/oauth2-proxy edge in the app WebView. The app hands the edge session cookie to /api/v1/*; no IdP secrets are embedded.",
    );

    companion object {
        fun fromWire(value: String): IdentityMode? = entries.firstOrNull { it.wire == value }
    }
}

/**
 * User-editable client configuration. Contains no token or cookie: the
 * trusted-mode session is held in memory (and by WebView's own cookie store)
 * and is never part of this type or of persisted settings.
 */
@Serializable
data class ClientConfiguration(
    /** Web client (dev) or Caddy edge (trusted) origin, e.g. `http://127.0.0.1:8081` or `https://sinan.example.com`. */
    val baseUrl: String = Defaults.baseURL,
    val identityMode: IdentityMode = IdentityMode.DEV,
    /** Actor header used only in [IdentityMode.DEV] mode, e.g. `actor:U7`. */
    val devActor: String = Defaults.devActor,
    val projectId: String = Defaults.projectID,
    /** Auto-refresh interval in seconds; `0` disables auto-refresh. */
    val refreshSeconds: Int = Defaults.refreshSeconds,
    /** Path loaded in the login WebView; `/identity` returns the JSON identity document once authenticated. */
    val loginPath: String = Defaults.loginPath,
) {
    object Defaults {
        const val baseURL = "http://127.0.0.1:8081"
        const val devActor = "actor:U7"
        const val projectID = "P9"
        const val refreshSeconds = 3
        const val loginPath = "/identity"
        const val maxRefreshSeconds = 60
        const val defaultNodeID = "N3"
        const val defaultMode = "MANAGED_WRITE"
        const val defaultCapabilityRef = "K1"
        const val defaultSOPRef = "timeline-change@1"
    }

    companion object {
        val default: ClientConfiguration = ClientConfiguration()
    }
}

enum class ClientConfigurationField {
    BASE_URL,
    IDENTITY_MODE,
    DEV_ACTOR,
    PROJECT_ID,
    REFRESH_SECONDS,
    LOGIN_PATH,
}

data class ClientConfigurationIssue(
    val field: ClientConfigurationField,
    val message: String,
) {
    val id: String = "${field.name}:$message"
}

data class ResolvedClientConfiguration(
    val baseUrl: BaseUrl,
    val identityMode: IdentityMode,
    /** Present only for [IdentityMode.DEV]. */
    val devActor: String?,
    val projectId: String,
    val refreshSeconds: Int,
    val loginPath: String,
) {
    val identityUrl: String get() = baseUrl.loginUrl(loginPath)
    val autoRefreshEnabled: Boolean get() = refreshSeconds > 0
}

data class ClientConfigurationResolution(
    val issues: List<ClientConfigurationIssue>,
    val configuration: ResolvedClientConfiguration?,
) {
    val isValid: Boolean get() = issues.isEmpty() && configuration != null
}

/**
 * Validates the editable configuration and resolves the origin/identity
 * inputs used by the API client. Collects all issues at once.
 */
class ClientConfigurationResolver {
    fun resolve(raw: ClientConfiguration): ClientConfigurationResolution {
        val issues = mutableListOf<ClientConfigurationIssue>()
        fun add(field: ClientConfigurationField, message: String) {
            issues += ClientConfigurationIssue(field, message)
        }

        val base: BaseUrl? = try {
            BaseUrl.parse(raw.baseUrl)
        } catch (error: BaseUrlException) {
            add(ClientConfigurationField.BASE_URL, "Base URL is invalid: ${error.error.message}")
            null
        }
        if (base != null && raw.identityMode == IdentityMode.TRUSTED && !base.isSecure && !base.isLoopback) {
            add(
                ClientConfigurationField.BASE_URL,
                "Trusted web-login mode requires an https edge URL (plain http is only allowed for loopback local testing).",
            )
        }

        val projectId = trimmedIdentifier(raw.projectId)
        if (projectId == null) {
            add(
                ClientConfigurationField.PROJECT_ID,
                if (raw.projectId.isBlank()) "Project id must not be empty."
                else "Project id must not contain control characters.",
            )
        }

        val devActor: String? = when (raw.identityMode) {
            IdentityMode.DEV -> {
                val actor = trimmedIdentifier(raw.devActor)
                if (actor == null) {
                    add(
                        ClientConfigurationField.DEV_ACTOR,
                        if (raw.devActor.isBlank()) "Dev actor must not be empty in dev mode (for example actor:U7)."
                        else "Dev actor must not contain control characters.",
                    )
                }
                actor
            }

            IdentityMode.TRUSTED -> null
        }

        val loginPath = raw.loginPath.trim()
        if (loginPath.isEmpty()) {
            add(ClientConfigurationField.LOGIN_PATH, "Login path must not be empty (default: /identity).")
        } else if (!loginPath.startsWith("/")) {
            add(ClientConfigurationField.LOGIN_PATH, "Login path must start with '/' (for example /identity).")
        } else if (loginPath.any { it.isWhitespace() || it.code < 0x20 || it.code == 0x7F }) {
            add(ClientConfigurationField.LOGIN_PATH, "Login path must not contain whitespace or control characters.")
        }

        if (raw.refreshSeconds !in 0..ClientConfiguration.Defaults.maxRefreshSeconds) {
            add(
                ClientConfigurationField.REFRESH_SECONDS,
                "Auto-refresh interval must be between 0 and ${ClientConfiguration.Defaults.maxRefreshSeconds} seconds (0 disables it).",
            )
        }

        if (issues.isNotEmpty() || base == null || projectId == null || loginPath.isEmpty()) {
            return ClientConfigurationResolution(issues = issues, configuration = null)
        }
        return ClientConfigurationResolution(
            issues = emptyList(),
            configuration = ResolvedClientConfiguration(
                baseUrl = base,
                identityMode = raw.identityMode,
                devActor = devActor,
                projectId = projectId,
                refreshSeconds = raw.refreshSeconds,
                loginPath = loginPath,
            ),
        )
    }

    private fun trimmedIdentifier(raw: String): String? {
        val trimmed = raw.trim()
        if (trimmed.isEmpty()) return null
        if (trimmed.any { it.code < 0x20 || it.code == 0x7F }) return null
        return trimmed
    }
}

/** Persistent non-secret settings codec (schema v1). */
object ClientConfigurationCodec {
    const val SCHEMA_VERSION = 1

    @Serializable
    private data class StoredConfiguration(
        val schemaVersion: Int = SCHEMA_VERSION,
        val baseUrl: String = ClientConfiguration.Defaults.baseURL,
        val identityMode: IdentityMode = IdentityMode.DEV,
        val devActor: String = ClientConfiguration.Defaults.devActor,
        val projectId: String = ClientConfiguration.Defaults.projectID,
        val refreshSeconds: Int = ClientConfiguration.Defaults.refreshSeconds,
        val loginPath: String = ClientConfiguration.Defaults.loginPath,
    )

    private val json = Json {
        ignoreUnknownKeys = true
        explicitNulls = false
        encodeDefaults = true
    }

    fun encode(configuration: ClientConfiguration): String = json.encodeToString(
        StoredConfiguration(
            baseUrl = configuration.baseUrl,
            identityMode = configuration.identityMode,
            devActor = configuration.devActor,
            projectId = configuration.projectId,
            refreshSeconds = configuration.refreshSeconds,
            loginPath = configuration.loginPath,
        ),
    )

    /** Returns `null` for corrupt JSON, unknown identity modes or future schema versions. */
    fun decode(text: String?): ClientConfiguration? {
        if (text.isNullOrBlank()) return null
        val stored = try {
            json.decodeFromString<StoredConfiguration>(text)
        } catch (_: Exception) {
            return null
        }
        if (stored.schemaVersion != SCHEMA_VERSION) return null
        return ClientConfiguration(
            baseUrl = stored.baseUrl,
            identityMode = stored.identityMode,
            devActor = stored.devActor,
            projectId = stored.projectId,
            refreshSeconds = stored.refreshSeconds,
            loginPath = stored.loginPath,
        )
    }
}

/**
 * Generates unique `clientTaskId` values for P2 task creation. The web client
 * rotates the id after a successful create so a second task cannot collide on
 * the idempotency key; the Android client does the same.
 */
object ClientTaskId {
    fun make(
        prefix: String = "android",
        uuidProvider: () -> String = { UUID.randomUUID().toString().replace("-", "") },
    ): String {
        val uuid = uuidProvider().filter { it.isLetterOrDigit() }.lowercase()
        require(uuid.length >= 16) { "uuidProvider must return at least 16 hex characters" }
        val start = uuid.take(8)
        val end = uuid.takeLast(8)
        return "$prefix-task-$start-$end"
    }
}
