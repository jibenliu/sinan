import Foundation

public struct HTTPResponse: Sendable, Equatable {
    public let statusCode: Int
    public let headers: [String: String]
    public let data: Data

    public var contentType: String? {
        headers["content-type"]
    }

    public init(statusCode: Int, headers: [String: String] = [:], data: Data = Data()) {
        self.statusCode = statusCode
        var lowered: [String: String] = [:]
        for (key, value) in headers {
            lowered[key.lowercased()] = value
        }
        self.headers = lowered
        self.data = data
    }
}

/// Transport seam so API behavior, identity headers, idempotency keys and
/// error mapping can be tested without a network.
public protocol HTTPTransport: Sendable {
    func send(_ request: URLRequest) async throws -> HTTPResponse
}

private final class NoRedirectDelegate: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    /// Do not follow redirects for API requests: the edge redirects
    /// unauthenticated requests to the IdP sign-in page, and the client must
    /// detect that as "sign in required" instead of trying to decode HTML.
    func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest
    ) async -> URLRequest? {
        nil
    }
}

/// Production transport: ephemeral URLSession with no cookie jar, no cache and
/// no automatic redirect following. The API client manages the trusted-mode
/// `Cookie` header explicitly; a 3xx from the edge is surfaced as an
/// authentication problem rather than silently rendered as a login page.
public final class LiveHTTPTransport: HTTPTransport, @unchecked Sendable {
    private let session: URLSession
    private let redirectDelegate: NoRedirectDelegate

    public init(configuration: URLSessionConfiguration? = nil, timeout: TimeInterval = 15) {
        let sessionConfiguration = configuration ?? LiveHTTPTransport.makeConfiguration(timeout: timeout)
        let delegate = NoRedirectDelegate()
        self.redirectDelegate = delegate
        self.session = URLSession(configuration: sessionConfiguration, delegate: delegate, delegateQueue: nil)
    }

    public static func makeConfiguration(timeout: TimeInterval = 15) -> URLSessionConfiguration {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.httpShouldSetCookies = false
        configuration.httpCookieStorage = nil
        configuration.httpCookieAcceptPolicy = .never
        configuration.urlCache = nil
        configuration.urlCredentialStorage = nil
        configuration.requestCachePolicy = .reloadIgnoringLocalCacheData
        configuration.waitsForConnectivity = false
        configuration.timeoutIntervalForRequest = timeout
        configuration.timeoutIntervalForResource = max(timeout * 2, 30)
        configuration.httpAdditionalHeaders = [
            "Accept": "application/json",
            "User-Agent": "NodeClient/0.1.0 (Apple)",
        ]
        return configuration
    }

    public func send(_ request: URLRequest) async throws -> HTTPResponse {
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse else {
            throw ClientError(kind: .invalidResponse, message: "The server returned a non-HTTP response.")
        }
        var headers: [String: String] = [:]
        for (key, value) in http.allHeaderFields {
            if let name = key as? String, let text = value as? String {
                headers[name] = text
            }
        }
        return HTTPResponse(statusCode: http.statusCode, headers: headers, data: data)
    }
}
