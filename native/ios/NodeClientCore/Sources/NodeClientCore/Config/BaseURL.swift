import Foundation

public enum BaseURLError: Error, Equatable, LocalizedError, Sendable {
    case empty
    case containsWhitespace
    case invalidURL
    case unsupportedScheme(String)
    case missingHost
    case credentialsNotAllowed
    case queryOrFragmentNotAllowed
    case pathNotAllowed
    case invalidPort

    public var errorDescription: String? {
        switch self {
        case .empty:
            return "URL must not be empty."
        case .containsWhitespace:
            return "URL must not contain whitespace or control characters."
        case .invalidURL:
            return "URL is not a valid absolute URL."
        case .unsupportedScheme(let scheme):
            if scheme.isEmpty {
                return "URL must start with http:// or https://."
            }
            return "URL scheme '\(scheme)' is not supported; use http:// or https://."
        case .missingHost:
            return "URL must include a host."
        case .credentialsNotAllowed:
            return "URL must not embed credentials."
        case .queryOrFragmentNotAllowed:
            return "URL must not include a query string or fragment."
        case .pathNotAllowed:
            return "Base URL must be an origin with no path; the web client/edge serves /api and /identity at the root."
        case .invalidPort:
            return "URL port must be between 1 and 65535."
        }
    }
}

/// Validated origin for the web client (dev mode) or the Caddy/oauth2-proxy
/// edge (trusted web-login mode).
///
/// The native client never talks directly to the coordinator: it uses the
/// browser-facing `/api/v1/*` allowlist and `/identity` on this origin, so the
/// same identity boundary, route allowlist and trusted project-claim handling
/// apply as for the web client.
public struct BaseURL: Equatable, Hashable, Sendable, CustomStringConvertible {
    public let url: URL

    public var absoluteString: String { url.absoluteString }
    public var description: String { url.absoluteString }
    public var host: String { url.host?.lowercased() ?? "" }
    public var port: Int? { url.port }

    public var isSecure: Bool {
        url.scheme?.lowercased() == "https"
    }

    public var isLoopback: Bool {
        let value = host
        if value == "localhost" || value == "::1" || value == "0:0:0:0:0:0:0:1" {
            return true
        }
        if value.hasPrefix("127.") {
            let parts = value.split(separator: ".", omittingEmptySubsequences: false)
            return parts.count == 4 && parts.allSatisfy { part in
                guard let number = Int(part) else { return false }
                return (0...255).contains(number)
            }
        }
        return false
    }

    public static func parse(_ raw: String) throws -> BaseURL {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { throw BaseURLError.empty }
        if trimmed.unicodeScalars.contains(where: { scalar in
            CharacterSet.whitespacesAndNewlines.contains(scalar)
                || scalar.value < 0x20
                || scalar.value == 0x7F
        }) {
            throw BaseURLError.containsWhitespace
        }
        guard let components = URLComponents(string: trimmed) else {
            throw BaseURLError.invalidURL
        }
        let scheme = (components.scheme ?? "").lowercased()
        guard scheme == "http" || scheme == "https" else {
            throw BaseURLError.unsupportedScheme(scheme)
        }
        guard let host = components.host, !host.isEmpty else {
            throw BaseURLError.missingHost
        }
        if components.user != nil || components.password != nil {
            throw BaseURLError.credentialsNotAllowed
        }
        if components.query != nil || components.fragment != nil {
            throw BaseURLError.queryOrFragmentNotAllowed
        }
        if let port = components.port, !(1...65535).contains(port) {
            throw BaseURLError.invalidPort
        }
        let path = components.percentEncodedPath
        if !(path.isEmpty || path == "/") {
            throw BaseURLError.pathNotAllowed
        }

        var normalized = URLComponents()
        normalized.scheme = scheme
        normalized.host = host.lowercased()
        normalized.port = components.port
        normalized.percentEncodedPath = ""
        guard let normalizedURL = normalized.url else {
            throw BaseURLError.invalidURL
        }
        return BaseURL(url: normalizedURL)
    }

    /// Origin plus the given login path (default `/identity`).
    public func loginURL(path: String) -> URL {
        let trimmed = path.trimmingCharacters(in: .whitespacesAndNewlines)
        let normalizedPath = trimmed.isEmpty ? "/identity" : (trimmed.hasPrefix("/") ? trimmed : "/" + trimmed)
        var components = URLComponents(url: url, resolvingAgainstBaseURL: false) ?? URLComponents()
        components.percentEncodedPath = normalizedPath
        return components.url ?? url
    }

    /// `/api` + path, with optional query items. `path` must start with `/`.
    public func apiURL(path: String, query: [URLQueryItem] = []) -> URL {
        var components = URLComponents(url: url, resolvingAgainstBaseURL: false) ?? URLComponents()
        components.percentEncodedPath = "/api" + (path.hasPrefix("/") ? path : "/" + path)
        if !query.isEmpty {
            components.queryItems = query
        }
        return components.url ?? url
    }

    /// Percent-encode one URL path segment (matches Python `quote(value, safe="")`).
    public static func encodePathSegment(_ value: String) -> String {
        let allowed = CharacterSet(charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
        return value.addingPercentEncoding(withAllowedCharacters: allowed) ?? value
    }
}
