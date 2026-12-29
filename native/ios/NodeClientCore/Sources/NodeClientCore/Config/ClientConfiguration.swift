import Foundation

public enum IdentityMode: String, Codable, CaseIterable, Sendable, Identifiable {
    /// Local development: the web client runs with `AC_IDENTITY_MODE=dev` and
    /// forwards the explicit `X-Actor` header for loopback testing.
    case dev
    /// Production/pilot: sign in through the Caddy + oauth2-proxy edge in a
    /// WKWebView; the API client hands the oauth2-proxy session cookie to
    /// `/api/v1/*` and never sends `X-Actor`.
    case trusted

    public var id: String { rawValue }

    public var displayName: String {
        switch self {
        case .dev: return "Dev actor"
        case .trusted: return "Trusted web login"
        }
    }

    public var explanation: String {
        switch self {
        case .dev:
            return "Local development only. Sends X-Actor to the web client running with AC_IDENTITY_MODE=dev."
        case .trusted:
            return "Sign in through the Caddy/oauth2-proxy edge in a WKWebView. The app hands the session cookie to /api/v1/*; no IdP secrets are embedded."
        }
    }
}

/// User-editable client configuration. Contains no token or cookie: the
/// trusted-mode session is held in memory (and by WebKit's own cookie store)
/// and is never part of this type or of persisted settings.
public struct ClientConfiguration: Codable, Equatable, Sendable {
    /// Web client (dev) or Caddy edge (trusted) origin, e.g.
    /// `http://127.0.0.1:8081` or `https://sinan.example.com`.
    public var baseURL: String
    public var identityMode: IdentityMode
    /// Actor header used only in `.dev` mode, e.g. `actor:U7`.
    public var devActor: String
    public var projectID: String
    /// Auto-refresh interval in seconds; `0` disables auto-refresh.
    public var refreshSeconds: Int
    /// Path loaded in the login WKWebView; `/identity` returns the JSON
    /// identity document once the edge session is authenticated.
    public var loginPath: String

    public init(
        baseURL: String = Defaults.baseURL,
        identityMode: IdentityMode = .dev,
        devActor: String = Defaults.devActor,
        projectID: String = Defaults.projectID,
        refreshSeconds: Int = Defaults.refreshSeconds,
        loginPath: String = Defaults.loginPath
    ) {
        self.baseURL = baseURL
        self.identityMode = identityMode
        self.devActor = devActor
        self.projectID = projectID
        self.refreshSeconds = refreshSeconds
        self.loginPath = loginPath
    }

    public enum Defaults {
        public static let baseURL = "http://127.0.0.1:8081"
        public static let devActor = "actor:U7"
        public static let projectID = "P9"
        public static let refreshSeconds = 3
        public static let loginPath = "/identity"
        public static let maxRefreshSeconds = 60
        public static let defaultNodeID = "N3"
        public static let defaultMode = "MANAGED_WRITE"
        public static let defaultCapabilityRef = "K1"
        public static let defaultSOPRef = "timeline-change@1"
    }

    public static let `default` = ClientConfiguration()
}

public enum ClientConfigurationField: String, CaseIterable, Sendable {
    case baseURL
    case identityMode
    case devActor
    case projectID
    case refreshSeconds
    case loginPath
}

public struct ClientConfigurationIssue: Equatable, Sendable, Identifiable {
    public let field: ClientConfigurationField
    public let message: String

    public var id: String { "\(field.rawValue):\(message)" }

    public init(field: ClientConfigurationField, message: String) {
        self.field = field
        self.message = message
    }
}

public struct ResolvedClientConfiguration: Equatable, Sendable {
    public let baseURL: BaseURL
    public let identityMode: IdentityMode
    /// Present only for `.dev` mode.
    public let devActor: String?
    public let projectID: String
    public let refreshSeconds: Int
    public let loginPath: String

    public init(
        baseURL: BaseURL,
        identityMode: IdentityMode,
        devActor: String?,
        projectID: String,
        refreshSeconds: Int,
        loginPath: String
    ) {
        self.baseURL = baseURL
        self.identityMode = identityMode
        self.devActor = devActor
        self.projectID = projectID
        self.refreshSeconds = refreshSeconds
        self.loginPath = loginPath
    }

    public var identityURL: URL {
        baseURL.loginURL(path: loginPath)
    }

    public var autoRefreshEnabled: Bool {
        refreshSeconds > 0
    }
}

public struct ClientConfigurationResolution: Equatable, Sendable {
    public let issues: [ClientConfigurationIssue]
    public let configuration: ResolvedClientConfiguration?

    public var isValid: Bool {
        issues.isEmpty && configuration != nil
    }

    public init(issues: [ClientConfigurationIssue], configuration: ResolvedClientConfiguration?) {
        self.issues = issues
        self.configuration = configuration
    }
}

/// Validates the editable configuration and resolves the origin/identity
/// inputs used by the API client. Collects all issues at once.
public struct ClientConfigurationResolver: Sendable {
    public init() {}

    public func resolve(_ raw: ClientConfiguration) -> ClientConfigurationResolution {
        var issues: [ClientConfigurationIssue] = []
        func add(_ field: ClientConfigurationField, _ message: String) {
            issues.append(ClientConfigurationIssue(field: field, message: message))
        }

        let base: BaseURL?
        do {
            base = try BaseURL.parse(raw.baseURL)
        } catch {
            base = nil
            let message = (error as? BaseURLError)?.errorDescription ?? "URL is invalid."
            add(.baseURL, "Base URL is invalid: \(message)")
        }

        if let base, raw.identityMode == .trusted, !base.isSecure, !base.isLoopback {
            add(.baseURL, "Trusted web-login mode requires an https edge URL (plain http is only allowed for loopback local testing).")
        }

        let projectID = trimmedIdentifier(raw.projectID)
        if projectID == nil {
            add(.projectID, raw.projectID.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                ? "Project id must not be empty."
                : "Project id must not contain control characters.")
        }

        let devActor: String?
        switch raw.identityMode {
        case .dev:
            let actor = trimmedIdentifier(raw.devActor)
            if actor == nil {
                add(.devActor, raw.devActor.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                    ? "Dev actor must not be empty in dev mode (for example actor:U7)."
                    : "Dev actor must not contain control characters.")
            }
            devActor = actor
        case .trusted:
            devActor = nil
        }

        let loginPath = raw.loginPath.trimmingCharacters(in: .whitespacesAndNewlines)
        if loginPath.isEmpty {
            add(.loginPath, "Login path must not be empty (default: /identity).")
        } else if !loginPath.hasPrefix("/") {
            add(.loginPath, "Login path must start with '/' (for example /identity).")
        } else if loginPath.unicodeScalars.contains(where: { scalar in
            CharacterSet.whitespacesAndNewlines.contains(scalar) || scalar.value < 0x20 || scalar.value == 0x7F
        }) {
            add(.loginPath, "Login path must not contain whitespace or control characters.")
        }

        if !(0...ClientConfiguration.Defaults.maxRefreshSeconds).contains(raw.refreshSeconds) {
            add(.refreshSeconds, "Auto-refresh interval must be between 0 and \(ClientConfiguration.Defaults.maxRefreshSeconds) seconds (0 disables it).")
        }

        guard issues.isEmpty,
              let base,
              let projectID,
              let loginPathChecked = loginPath.isEmpty ? nil : loginPath
        else {
            return ClientConfigurationResolution(issues: issues, configuration: nil)
        }

        let resolved = ResolvedClientConfiguration(
            baseURL: base,
            identityMode: raw.identityMode,
            devActor: devActor,
            projectID: projectID,
            refreshSeconds: raw.refreshSeconds,
            loginPath: loginPathChecked
        )
        return ClientConfigurationResolution(issues: [], configuration: resolved)
    }

    private func trimmedIdentifier(_ raw: String) -> String? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        guard !trimmed.unicodeScalars.contains(where: { $0.value < 0x20 || $0.value == 0x7F }) else {
            return nil
        }
        return trimmed
    }
}

/// Generates unique `clientTaskId` values for P2 task creation. The web client
/// rotates the id after a successful create so a second task cannot collide on
/// the idempotency key; the native app does the same.
public enum ClientTaskID {
    public static func make(prefix: String = "ios") -> String {
        let uuid = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
        let start = uuid.prefix(8)
        let end = uuid.suffix(8)
        return "\(prefix)-task-\(start)-\(end)"
    }
}
