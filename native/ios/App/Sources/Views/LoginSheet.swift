import NodeClientCore
import SwiftUI

/// Trusted-mode web login sheet.
///
/// Presents the edge login in a WKWebView. When `/identity` reports an
/// authenticated trusted subject, the controller extracts WebKit's cookies and
/// the model verifies them through `GET /identity` before using them for API
/// calls. The cookie value is never shown, logged or stored in settings.
struct LoginSheet: View {
    @ObservedObject var model: AppModel
    @State private var attempt = 0
    @State private var runtimeError: String?

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                if model.isCompletingLogin {
                    HStack(spacing: 8) {
                        ProgressView()
                        Text("Verifying edge session…")
                            .font(.callout)
                    }
                    .padding(10)
                    .frame(maxWidth: .infinity)
                    .background(Color.appCardBackground)
                }
                if let error = runtimeError ?? model.loginVerificationError {
                    NoticeBanner(text: error, tone: .error)
                        .padding(.horizontal, 12)
                        .padding(.top, 10)
                }
                if let config = model.activeConfiguration {
                    WebLoginWebView(
                        url: config.identityURL,
                        onAuthenticated: { cookies in
                            Task { @MainActor in
                                await model.completeLogin(cookies: cookies)
                            }
                        },
                        onFailure: { message in
                            Task { @MainActor in
                                runtimeError = message
                            }
                        }
                    )
                    .id(attempt)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .overlay(
                        Group {
                            if model.isCompletingLogin {
                                Color.black.opacity(0.08)
                            }
                        }
                    )
                } else {
                    EmptyStateView(
                        systemImage: "lock.slash",
                        title: "Trusted mode not configured",
                        message: "Apply a trusted identity configuration in Settings first."
                    )
                    .frame(maxHeight: .infinity)
                }
                Text("Sign in through the Caddy/oauth2-proxy edge. After the IdP login, the app reads the edge session cookie for /api/v1/* calls. No IdP client secret is embedded; cookies are never logged or written to settings.")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .multilineTextAlignment(.center)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(10)
            }
            .background(Color.appBackground)
            .navigationTitle("Web Login")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") {
                        model.cancelLogin()
                    }
                    .disabled(model.isCompletingLogin)
                }
                ToolbarItem(placement: .primaryAction) {
                    Button {
                        runtimeError = nil
                        model.clearLoginError()
                        attempt += 1
                    } label: {
                        Label("Reload", systemImage: "arrow.clockwise")
                    }
                    .disabled(model.isCompletingLogin)
                }
            }
        }
    }
}
