package com.agentconsistency.nodeclient.android.platform

import android.webkit.CookieManager
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.ui.Modifier
import androidx.compose.ui.viewinterop.AndroidView
import com.agentconsistency.nodeclient.core.config.BaseUrl
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Trusted-mode login WebView.
 *
 * Loads the edge login path (`{edge}/identity`). Caddy redirects the
 * unauthenticated request to `/oauth2/sign_in` and through the OIDC IdP; after
 * the IdP login, `/identity` returns JSON:
 * `{"mode":"trusted-header","actor":"user:...","authenticated":true,"projects":["P9"]}`.
 *
 * When that JSON is detected in the page, the controller reads the WebView's
 * cookies for the edge origin, rebuilds a validated `Cookie` header through
 * [WebLoginHandoff] (core cookie rules), and hands it to the app for
 * verification via `GET /identity`. Cookie values are never logged, shown, or
 * written to settings. Non-http(s) navigations are blocked and mixed content is
 * never allowed; TLS validation stays strict.
 */
@Composable
fun WebLoginWebView(
    baseUrl: BaseUrl?,
    loginUrl: String,
    onAuthenticated: (cookieHeader: String) -> Unit,
    onFailure: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    val viewHolder = remember { mutableStateOf<WebView?>(null) }
    val currentOnAuthenticated by rememberUpdatedState(onAuthenticated)
    val currentOnFailure by rememberUpdatedState(onFailure)

    AndroidView(
        modifier = modifier,
        factory = { context ->
            val webView = WebView(context)
            webView.settings.apply {
                javaScriptEnabled = true
                domStorageEnabled = true
                javaScriptCanOpenWindowsAutomatically = false
                setSupportMultipleWindows(false)
                allowFileAccess = false
                allowContentAccess = false
                mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
                // Identify the embedded browser without leaking session data.
                userAgentString = "$userAgentString NodeClientAndroid/0.1.0"
            }
            CookieManager.getInstance().apply {
                setAcceptCookie(true)
                setAcceptThirdPartyCookies(webView, true)
            }
            webView.webViewClient = LoginWebViewClient(
                loginUrl = loginUrl,
                baseUrl = baseUrl,
                onAuthenticated = { header -> currentOnAuthenticated(header) },
                onFailure = { message -> currentOnFailure(message) },
            )
            webView.loadUrl(loginUrl)
            viewHolder.value = webView
            webView
        },
    )

    DisposableEffect(Unit) {
        onDispose {
            viewHolder.value?.let { view ->
                view.stopLoading()
                view.loadUrl("about:blank")
                view.destroy()
            }
            viewHolder.value = null
        }
    }
}

private class LoginWebViewClient(
    private val loginUrl: String,
    private val baseUrl: BaseUrl?,
    private val onAuthenticated: (String) -> Unit,
    private val onFailure: (String) -> Unit,
) : WebViewClient() {
    private val reported = AtomicBoolean(false)

    override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
        val scheme = request.url.scheme?.lowercase()
        if (scheme == "http" || scheme == "https" || scheme == "about") return false
        // Block custom schemes (intent://, file://, market://, ...) in the login WebView.
        return true
    }

    override fun onPageFinished(view: WebView, pageUrl: String) {
        if (reported.get()) return
        view.evaluateJavascript(
            "(function(){return document.body ? document.body.innerText : '';})()",
        ) { raw ->
            if (reported.get()) return@evaluateJavascript
            val info = WebLoginHandoff.identityFromJavascriptResult(raw) ?: return@evaluateJavascript
            val edge = baseUrl ?: run {
                reported.set(true)
                onFailure("The configured edge URL is invalid for web login.")
                return@evaluateJavascript
            }
            val rawCookies = try {
                CookieManager.getInstance().getCookie(loginUrl)
            } catch (_: Exception) {
                null
            }
            val header = WebLoginHandoff.cookieHeader(edge, rawCookies)
            if (header == null) {
                reported.set(true)
                onFailure(
                    "Signed in as ${info.trimmedActor}, but no usable edge session cookie was found for ${edge.host}. " +
                        "Finish signing in or reload the login page, then try again.",
                )
                return@evaluateJavascript
            }
            if (reported.compareAndSet(false, true)) {
                // The header stays in memory and is verified through GET /identity
                // before any API call uses it. It is never logged or persisted.
                onAuthenticated(header)
            }
        }
    }

    override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
        if (!request.isForMainFrame) return
        if (reported.get()) return
        onFailure("The web login page could not be loaded: ${error.description ?: "network error"}.")
    }
}
