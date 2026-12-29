import Foundation
import NodeClientCore
import SwiftUI
import WebKit

/// Navigation delegate for the trusted-mode login WKWebView.
///
/// The web view loads `{edge}/identity`. Unauthenticated requests are
/// redirected by Caddy to `/oauth2/sign_in` and through the OIDC IdP; once the
/// IdP session exists, `/identity` returns a JSON identity document with
/// `"authenticated": true` and a subject. On that page the controller reads
/// WebKit's cookies and hands all of them to `CookieHeaderBuilder` (in core),
/// which selects only the edge host's cookies and never exposes IdP cookies to
/// the API client. Nothing is logged or persisted by this controller.
final class WebLoginController: NSObject, WKNavigationDelegate, @unchecked Sendable {
    private let onAuthenticated: @Sendable ([CookieRecord]) -> Void
    private let onFailure: @Sendable (String) -> Void

    init(
        onAuthenticated: @escaping @Sendable ([CookieRecord]) -> Void,
        onFailure: @escaping @Sendable (String) -> Void
    ) {
        self.onAuthenticated = onAuthenticated
        self.onFailure = onFailure
        super.init()
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        let onAuthenticated = self.onAuthenticated
        webView.evaluateJavaScript("document.body ? document.body.innerText : ''") { result, _ in
            guard let text = result as? String,
                  let data = text.data(using: .utf8),
                  let info = try? JSONDecoder().decode(IdentityInfo.self, from: data),
                  info.isTrusted,
                  info.isAuthenticated,
                  info.trimmedActor != nil
            else {
                // Still on the IdP page or an intermediate page; keep waiting.
                return
            }
            let store = webView.configuration.websiteDataStore.httpCookieStore
            store.getAllCookies { cookies in
                let records = cookies.map { cookie in
                    CookieRecord(
                        name: cookie.name,
                        value: cookie.value,
                        domain: cookie.domain,
                        path: cookie.path,
                        isSecure: cookie.isSecure,
                        expiresAt: cookie.expiresDate
                    )
                }
                onAuthenticated(records)
            }
        }
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        report(error)
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        report(error)
    }

    private func report(_ error: Error) {
        let nsError = error as NSError
        if nsError.domain == NSURLErrorDomain && nsError.code == NSURLErrorCancelled {
            return
        }
        onFailure(error.localizedDescription)
    }
}

/// Cross-platform WKWebView wrapper used by the trusted login sheet.
struct WebLoginWebView: View {
    let url: URL
    let onAuthenticated: @Sendable ([CookieRecord]) -> Void
    let onFailure: @Sendable (String) -> Void

    var body: some View {
        #if os(iOS)
        WebLoginUIView(url: url, onAuthenticated: onAuthenticated, onFailure: onFailure)
        #elseif os(macOS)
        WebLoginNSView(url: url, onAuthenticated: onAuthenticated, onFailure: onFailure)
        #endif
    }
}

#if os(iOS)
import UIKit

private struct WebLoginUIView: UIViewRepresentable {
    let url: URL
    let onAuthenticated: @Sendable ([CookieRecord]) -> Void
    let onFailure: @Sendable (String) -> Void

    func makeCoordinator() -> WebLoginController {
        WebLoginController(onAuthenticated: onAuthenticated, onFailure: onFailure)
    }

    func makeUIView(context: Context) -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .default()
        let webView = WKWebView(frame: .zero, configuration: configuration)
        webView.navigationDelegate = context.coordinator
        webView.load(URLRequest(url: url))
        return webView
    }

    func updateUIView(_ uiView: WKWebView, context: Context) {}
}
#elseif os(macOS)
private struct WebLoginNSView: NSViewRepresentable {
    let url: URL
    let onAuthenticated: @Sendable ([CookieRecord]) -> Void
    let onFailure: @Sendable (String) -> Void

    func makeCoordinator() -> WebLoginController {
        WebLoginController(onAuthenticated: onAuthenticated, onFailure: onFailure)
    }

    func makeNSView(context: Context) -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .default()
        let webView = WKWebView(frame: .zero, configuration: configuration)
        webView.navigationDelegate = context.coordinator
        webView.load(URLRequest(url: url))
        return webView
    }

    func updateNSView(_ nsView: WKWebView, context: Context) {}
}
#endif
