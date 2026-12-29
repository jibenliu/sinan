package com.agentconsistency.nodeclient.android.platform

import android.content.Context
import com.agentconsistency.nodeclient.core.config.ClientConfiguration
import com.agentconsistency.nodeclient.core.config.ClientConfigurationCodec
import com.agentconsistency.nodeclient.core.state.ClientSettingsStore

/**
 * Non-secret settings persisted in app-private SharedPreferences.
 *
 * Only [ClientConfiguration] fields (base URL, identity mode, dev actor,
 * project id, refresh interval, login path) are stored. Cookies, tokens and
 * OIDC material are never written here; the trusted-mode session lives in
 * memory and the WebView's own cookie store.
 */
class SharedPreferencesClientSettingsStore(context: Context) : ClientSettingsStore {
    private val prefs = context.applicationContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

    override fun load(): ClientConfiguration? =
        ClientConfigurationCodec.decode(prefs.getString(KEY_SETTINGS, null))

    override fun save(configuration: ClientConfiguration) {
        prefs.edit().putString(KEY_SETTINGS, ClientConfigurationCodec.encode(configuration)).apply()
    }

    companion object {
        const val PREFS_NAME = "com.agentconsistency.nodeclient.settings.v1"
        const val KEY_SETTINGS = "settings_v1"
    }
}
