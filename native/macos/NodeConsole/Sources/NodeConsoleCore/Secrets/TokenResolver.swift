import Foundation

public enum TokenOrigin: String, Equatable, Sendable {
    case none
    case environment
    case keychain
    case session

    public var displayName: String {
        switch self {
        case .none: return "none"
        case .environment: return "environment"
        case .keychain: return "keychain"
        case .session: return "secure field"
        }
    }
}

/// Result of resolving the node token for a launch.
///
/// The resolved `NodeToken` keeps its raw value redacted in descriptions. The
/// resolution carries human-readable status and validation messages that are
/// safe to show in the UI (they never include the token value).
public struct TokenResolution: Equatable, Sendable {
    public let token: NodeToken?
    public let origin: TokenOrigin
    public let issues: [String]
    public let keychainTokenPresent: Bool
    public let environmentTokenPresent: Bool

    public var hasToken: Bool { token != nil }

    public var summary: String {
        guard issues.isEmpty else {
            return "No usable node token."
        }
        switch origin {
        case .environment:
            return "Using the node token from AC_NODE_TOKEN."
        case .keychain:
            return "Using the node token stored in the Keychain."
        case .session:
            return "Using the token from the secure field (held in memory for this session only)."
        case .none:
            return "No node token configured (token-less local/dev mode)."
        }
    }

    public init(
        token: NodeToken?,
        origin: TokenOrigin,
        issues: [String],
        keychainTokenPresent: Bool,
        environmentTokenPresent: Bool
    ) {
        self.token = token
        self.origin = origin
        self.issues = issues
        self.keychainTokenPresent = keychainTokenPresent
        self.environmentTokenPresent = environmentTokenPresent
    }
}

/// Pure token-selection logic.
///
/// The resolver never reads the Keychain itself; the caller reads the stored
/// value once (`KeychainTokenStore.readToken()`) and passes it in, so this
/// type stays deterministic and testable. Precedence for `.automatic` is:
/// `AC_NODE_TOKEN` → Keychain → secure field → token-less dev mode.
public struct TokenResolver: Sendable {
    public let environment: [String: String]

    public init(environment: [String: String] = ProcessInfo.processInfo.environment) {
        self.environment = environment
    }

    public func resolve(
        source: TokenSource,
        sessionToken: String,
        keychainToken: String?,
        keychainReadError: String? = nil
    ) -> TokenResolution {
        let env = parse(raw: environment["AC_NODE_TOKEN"], location: "AC_NODE_TOKEN")
        let keychain = parseKeychain(raw: keychainToken, readError: keychainReadError)
        let session = parse(raw: sessionToken, location: "the secure field")

        let keychainPresent = keychainToken?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false
        let envPresent = environment["AC_NODE_TOKEN"]?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false

        func resolution(
            _ token: NodeToken?,
            _ origin: TokenOrigin,
            _ issues: [String] = []
        ) -> TokenResolution {
            TokenResolution(
                token: token,
                origin: origin,
                issues: issues,
                keychainTokenPresent: keychainPresent,
                environmentTokenPresent: envPresent
            )
        }

        switch source {
        case .none:
            return resolution(nil, .none)

        case .environment:
            if let issue = env.issue {
                return resolution(nil, .none, [issue])
            }
            guard let token = env.token else {
                return resolution(nil, .none, ["AC_NODE_TOKEN is not set in the console's environment."])
            }
            return resolution(token, .environment)

        case .keychain:
            if let issue = keychain.issue {
                return resolution(nil, .none, [issue])
            }
            guard let token = keychain.token else {
                return resolution(nil, .none, ["No node token is stored in the Keychain. Save one from the secure field or choose another token source."])
            }
            return resolution(token, .keychain)

        case .session:
            if let issue = session.issue {
                return resolution(nil, .none, [issue])
            }
            guard let token = session.token else {
                return resolution(nil, .none, ["Enter a node token in the secure field or choose another token source."])
            }
            return resolution(token, .session)

        case .automatic:
            // Fail closed: an invalid higher-precedence source is reported
            // instead of silently falling through to a lower one.
            if let issue = env.issue {
                return resolution(nil, .none, [issue])
            }
            if let token = env.token {
                return resolution(token, .environment)
            }
            if let issue = keychain.issue {
                return resolution(nil, .none, [issue])
            }
            if let token = keychain.token {
                return resolution(token, .keychain)
            }
            if let issue = session.issue {
                return resolution(nil, .none, [issue])
            }
            if let token = session.token {
                return resolution(token, .session)
            }
            return resolution(nil, .none)
        }
    }

    private struct Parsed {
        let token: NodeToken?
        let issue: String?
    }

    private func parse(raw: String?, location: String) -> Parsed {
        guard let raw else { return Parsed(token: nil, issue: nil) }
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return Parsed(token: nil, issue: nil) }
        do {
            return Parsed(token: try NodeToken(validating: raw), issue: nil)
        } catch {
            let message = (error as? NodeTokenError)?.errorDescription ?? "Token is invalid."
            return Parsed(token: nil, issue: "\(location) is invalid: \(message)")
        }
    }

    private func parseKeychain(raw: String?, readError: String?) -> Parsed {
        if let readError {
            return Parsed(token: nil, issue: "Keychain token could not be read: \(readError)")
        }
        guard let raw else { return Parsed(token: nil, issue: nil) }
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return Parsed(token: nil, issue: nil) }
        do {
            return Parsed(token: try NodeToken(validating: raw), issue: nil)
        } catch {
            let message = (error as? NodeTokenError)?.errorDescription ?? "Token is invalid."
            return Parsed(token: nil, issue: "Keychain token is invalid: \(message)")
        }
    }
}
