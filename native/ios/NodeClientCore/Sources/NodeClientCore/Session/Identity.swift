import Foundation

/// `GET /identity` response from the web client. In trusted-header mode the
/// web client reports the subject injected by the edge and the project claims
/// parsed from the trusted header.
public struct IdentityInfo: Codable, Equatable, Sendable {
    public let mode: String
    public let actor: String?
    public let authenticated: Bool?
    public let actorEditable: Bool?
    public let projects: [String]
    public let identityHeader: String?
    public let projectClaimsHeader: String?
    public let code: String?
    public let message: String?

    public init(
        mode: String,
        actor: String? = nil,
        authenticated: Bool? = nil,
        actorEditable: Bool? = nil,
        projects: [String] = [],
        identityHeader: String? = nil,
        projectClaimsHeader: String? = nil,
        code: String? = nil,
        message: String? = nil
    ) {
        self.mode = mode
        self.actor = actor
        self.authenticated = authenticated
        self.actorEditable = actorEditable
        self.projects = projects
        self.identityHeader = identityHeader
        self.projectClaimsHeader = projectClaimsHeader
        self.code = code
        self.message = message
    }

    private enum CodingKeys: String, CodingKey {
        case mode
        case actor
        case authenticated
        case actorEditable
        case projects
        case identityHeader
        case projectClaimsHeader
        case code
        case message
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.mode = (try? container.decodeIfPresent(String.self, forKey: .mode)) ?? "unknown"
        self.actor = (try? container.decodeIfPresent(String.self, forKey: .actor)) ?? nil
        self.authenticated = (try? container.decodeIfPresent(Bool.self, forKey: .authenticated)) ?? nil
        self.actorEditable = (try? container.decodeIfPresent(Bool.self, forKey: .actorEditable)) ?? nil
        self.projects = (try? container.decodeIfPresent([String].self, forKey: .projects)) ?? []
        self.identityHeader = (try? container.decodeIfPresent(String.self, forKey: .identityHeader)) ?? nil
        self.projectClaimsHeader = (try? container.decodeIfPresent(String.self, forKey: .projectClaimsHeader)) ?? nil
        self.code = (try? container.decodeIfPresent(String.self, forKey: .code)) ?? nil
        self.message = (try? container.decodeIfPresent(String.self, forKey: .message)) ?? nil
    }

    public var isTrusted: Bool {
        mode == "trusted-header" || mode == "trusted" || mode == "trusted_header"
    }

    public var isAuthenticated: Bool {
        authenticated ?? false
    }

    public var trimmedActor: String? {
        guard let actor = actor?.trimmingCharacters(in: .whitespacesAndNewlines), !actor.isEmpty else {
            return nil
        }
        return actor
    }

    public var trimmedProjects: [String] {
        projects.map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
    }
}

/// A cookie snapshot extracted from WebKit's cookie store. Core matching logic
/// lives in `CookieHeaderBuilder` so only the edge's own cookies (never IdP
/// cookies) are handed to the API client.
public struct CookieRecord: Equatable, Sendable {
    public let name: String
    public let value: String
    public let domain: String
    public let path: String
    public let isSecure: Bool
    public let expiresAt: Date?

    public init(
        name: String,
        value: String,
        domain: String,
        path: String,
        isSecure: Bool,
        expiresAt: Date? = nil
    ) {
        self.name = name
        self.value = value
        self.domain = domain
        self.path = path
        self.isSecure = isSecure
        self.expiresAt = expiresAt
    }

    public var description: String {
        "CookieRecord(name: \(name), domain: \(domain), path: \(path), secure: \(isSecure), value: <redacted>)"
    }
}

public enum CookieHeaderBuilder {
    /// Filter WebKit cookies down to those RFC 6265 would send to `url` and
    /// build the `Cookie` header value. Cookies for other hosts (for example
    /// the IdP's own domain) are excluded. Malformed names/values are rejected
    /// defensively to prevent header injection.
    public static func header(for url: URL, cookies: [CookieRecord], now: Date = Date()) -> String? {
        let eligible = eligibleCookies(for: url, cookies: cookies, now: now)
        guard !eligible.isEmpty else { return nil }
        return eligible.map { "\($0.name)=\($0.value)" }.joined(separator: "; ")
    }

    public static func eligibleCookies(for url: URL, cookies: [CookieRecord], now: Date = Date()) -> [CookieRecord] {
        guard let scheme = url.scheme?.lowercased(), let host = url.host?.lowercased(), !host.isEmpty else {
            return []
        }
        let requestPath = url.path.isEmpty ? "/" : url.path

        var selected: [CookieRecord] = []
        for cookie in cookies {
            guard isValidName(cookie.name), isValidValue(cookie.value) else { continue }
            if cookie.isSecure && scheme != "https" {
                continue
            }
            if let expiresAt = cookie.expiresAt, expiresAt <= now {
                continue
            }
            guard domainMatches(cookieDomain: cookie.domain, host: host) else { continue }
            guard pathMatches(cookiePath: cookie.path, requestPath: requestPath) else { continue }
            selected.append(cookie)
        }

        // Longest path first, then name, for deterministic headers.
        selected.sort { left, right in
            let leftPath = left.path.isEmpty ? "/" : left.path
            let rightPath = right.path.isEmpty ? "/" : right.path
            if leftPath.count != rightPath.count {
                return leftPath.count > rightPath.count
            }
            return left.name < right.name
        }
        return selected
    }

    private static func domainMatches(cookieDomain: String, host: String) -> Bool {
        var domain = cookieDomain.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !domain.isEmpty else { return false }
        let isDomainCookie = domain.hasPrefix(".")
        if isDomainCookie {
            domain.removeFirst()
        }
        guard !domain.isEmpty else { return false }
        // IP addresses only match host-only cookies exactly; a Domain cookie
        // (leading dot) or suffix match is never valid for an IP literal.
        if isIPAddress(host) {
            return !isDomainCookie && host == domain
        }
        if host == domain {
            return true
        }
        return isDomainCookie && host.hasSuffix("." + domain)
    }

    private static func pathMatches(cookiePath: String, requestPath: String) -> Bool {
        let path = cookiePath.isEmpty ? "/" : cookiePath
        guard path.hasPrefix("/") else { return false }
        if path == "/" {
            return true
        }
        if requestPath == path {
            return true
        }
        if path.hasSuffix("/") {
            return requestPath.hasPrefix(path)
        }
        return requestPath.hasPrefix(path + "/")
    }

    private static func isIPAddress(_ host: String) -> Bool {
        if host.contains(":") { return true }
        let parts = host.split(separator: ".", omittingEmptySubsequences: false)
        return parts.count == 4 && parts.allSatisfy { Int($0) != nil }
    }

    private static func isValidName(_ name: String) -> Bool {
        guard !name.isEmpty else { return false }
        for scalar in name.unicodeScalars {
            if scalar.value <= 0x20 || scalar.value >= 0x7F {
                return false
            }
            if CharacterSet(charactersIn: "()<>@,;:\\\"/[]?={} \t").contains(scalar) {
                return false
            }
        }
        return true
    }

    private static func isValidValue(_ value: String) -> Bool {
        if value.unicodeScalars.contains(where: { $0.value < 0x20 || $0.value == 0x7F || $0 == ";" }) {
            return false
        }
        return true
    }
}

/// Trusted-mode web session handed from the WKWebView login flow to the API
/// client. The cookie value is hidden from descriptions, never printed and
/// never persisted by `NodeClientCore`.
public struct TrustedWebSession: Equatable, Sendable, CustomStringConvertible, CustomDebugStringConvertible {
    let cookieHeader: String
    public let identity: IdentityInfo

    public init(cookieHeader: String, identity: IdentityInfo) {
        self.cookieHeader = cookieHeader
        self.identity = identity
    }

    public var actor: String? { identity.trimmedActor }
    public var projects: [String] { identity.trimmedProjects }

    /// Return a copy with a refreshed identity document while keeping the same
    /// captured cookie header (used after verifying `/identity`).
    public func replacingIdentity(_ identity: IdentityInfo) -> TrustedWebSession {
        TrustedWebSession(cookieHeader: cookieHeader, identity: identity)
    }

    public var description: String {
        "TrustedWebSession(actor: \(actor ?? "none"), projects: \(projects.joined(separator: ",")), cookie: <redacted>)"
    }

    public var debugDescription: String { description }
}

/// Resolved request identity. Dev mode sends `X-Actor`; trusted mode sends the
/// oauth2-proxy session cookie and never sends `X-Actor`.
public enum ClientIdentity: Equatable, Sendable {
    case dev(actor: String)
    case trusted(TrustedWebSession)

    public var mode: IdentityMode {
        switch self {
        case .dev: return .dev
        case .trusted: return .trusted
        }
    }

    public var actor: String? {
        switch self {
        case .dev(let actor): return actor
        case .trusted(let session): return session.actor
        }
    }

    public var projects: [String] {
        switch self {
        case .dev: return []
        case .trusted(let session): return session.projects
        }
    }

    public var description: String {
        switch self {
        case .dev(let actor):
            return "ClientIdentity.dev(actor: \(actor))"
        case .trusted(let session):
            return "ClientIdentity.trusted(\(session.description))"
        }
    }
}
