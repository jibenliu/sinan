import Foundation

public enum HTTPBaseURLError: Error, Equatable, LocalizedError, Sendable {
    case empty
    case containsWhitespace
    case invalidURL
    case unsupportedScheme(String)
    case missingHost
    case credentialsNotAllowed
    case queryOrFragmentNotAllowed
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
            return "URL must not embed credentials; configure the node token separately."
        case .queryOrFragmentNotAllowed:
            return "URL must not include a query string or fragment."
        case .invalidPort:
            return "URL port must be between 1 and 65535."
        }
    }
}

/// A validated, normalized `http`/`https` base URL for the coordinator or the
/// browser client. Trailing slashes are removed so endpoint paths can be
/// appended deterministically.
public struct HTTPBaseURL: Equatable, Hashable, Sendable, CustomStringConvertible {
    public let url: URL

    public var absoluteString: String { url.absoluteString }
    public var description: String { url.absoluteString }

    public var host: String { url.host?.lowercased() ?? "" }
    public var port: Int? { url.port }

    /// True when the URL targets the local machine. The console documents
    /// direct connections (no ambient proxy) for all coordinator URLs; this
    /// flag is used to label loopback endpoints in the UI.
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

    public static func parse(_ raw: String) throws -> HTTPBaseURL {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { throw HTTPBaseURLError.empty }
        if trimmed.unicodeScalars.contains(where: { scalar in
            CharacterSet.whitespacesAndNewlines.contains(scalar)
                || scalar.value < 0x20
                || scalar.value == 0x7F
        }) {
            throw HTTPBaseURLError.containsWhitespace
        }
        guard let components = URLComponents(string: trimmed) else {
            throw HTTPBaseURLError.invalidURL
        }
        let scheme = (components.scheme ?? "").lowercased()
        guard scheme == "http" || scheme == "https" else {
            throw HTTPBaseURLError.unsupportedScheme(scheme)
        }
        guard let host = components.host, !host.isEmpty else {
            throw HTTPBaseURLError.missingHost
        }
        if components.user != nil || components.password != nil {
            throw HTTPBaseURLError.credentialsNotAllowed
        }
        if components.query != nil || components.fragment != nil {
            throw HTTPBaseURLError.queryOrFragmentNotAllowed
        }
        if let port = components.port, !(1...65535).contains(port) {
            throw HTTPBaseURLError.invalidPort
        }

        var normalized = URLComponents()
        normalized.scheme = scheme
        normalized.host = host.lowercased()
        normalized.port = components.port
        var path = components.percentEncodedPath
        while path.hasSuffix("/") {
            path.removeLast()
        }
        if !path.isEmpty && !path.hasPrefix("/") {
            path = "/" + path
        }
        normalized.percentEncodedPath = path
        guard let normalizedURL = normalized.url else {
            throw HTTPBaseURLError.invalidURL
        }
        return HTTPBaseURL(url: normalizedURL)
    }

    public var healthURL: URL {
        appendingPercentEncodedPath("/v1/health")
    }

    public func nodeDirectoryURL(projectID: String) -> URL {
        let encoded = Self.encodePathSegment(projectID)
        return appendingPercentEncodedPath("/v1/projects/\(encoded)/nodes")
    }

    private func appendingPercentEncodedPath(_ suffix: String) -> URL {
        guard var components = URLComponents(url: url, resolvingAgainstBaseURL: false) else {
            return url
        }
        components.percentEncodedPath = components.percentEncodedPath + suffix
        return components.url ?? url
    }

    /// Percent-encode a single URL path segment the same way the Python node
    /// client does (`urllib.parse.quote(value, safe="")`): only ASCII
    /// unreserved characters stay literal, including `/` and non-ASCII bytes.
    static func encodePathSegment(_ value: String) -> String {
        let allowed = CharacterSet(charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
        return value.addingPercentEncoding(withAllowedCharacters: allowed) ?? value
    }
}
