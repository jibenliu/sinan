import Foundation
import CFNetwork

/// Builds the direct, proxy-free URLSession used for coordinator health and
/// node-directory probes.
///
/// `URLSessionConfiguration.ephemeral` plus an explicit
/// `connectionProxyDictionary` that disables HTTP, HTTPS, SOCKS, PAC and
/// auto-discovery proxies keeps probes independent of system proxy settings.
/// Probes disable cookies, URL caching and credential storage and omit the
/// node token and user identity headers.
public enum DirectSessionFactory {
    public static let userAgent = "NodeConsole/0.1.0 (macOS)"
    /// Client minimum-version metadata (opt-in coordinator
    /// gate, OFF by default). Compatibility metadata only, never identity.
    public static let clientKind = "macos"
    public static let clientVersion = "0.1.0"

    public static func makeConfiguration(timeout: TimeInterval) -> URLSessionConfiguration {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.connectionProxyDictionary = [
            kCFNetworkProxiesHTTPEnable as String: false,
            kCFNetworkProxiesHTTPSEnable as String: false,
            kCFNetworkProxiesSOCKSEnable as String: false,
            kCFNetworkProxiesProxyAutoConfigEnable as String: false,
            kCFNetworkProxiesProxyAutoDiscoveryEnable as String: false,
        ]
        configuration.httpCookieStorage = nil
        configuration.httpShouldSetCookies = false
        configuration.httpCookieAcceptPolicy = .never
        configuration.urlCache = nil
        configuration.urlCredentialStorage = nil
        configuration.requestCachePolicy = .reloadIgnoringLocalCacheData
        configuration.waitsForConnectivity = false
        configuration.timeoutIntervalForRequest = timeout
        configuration.timeoutIntervalForResource = timeout
        configuration.httpAdditionalHeaders = [
            "Accept": "application/json",
            "User-Agent": userAgent,
            "X-Client-Kind": clientKind,
            "X-Client-Version": clientVersion,
        ]
        return configuration
    }

    public static func makeSession(timeout: TimeInterval) -> URLSession {
        URLSession(configuration: makeConfiguration(timeout: timeout))
    }

    public static func makeRequest(url: URL, timeout: TimeInterval) -> URLRequest {
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: timeout)
        request.httpMethod = "GET"
        request.httpShouldHandleCookies = false
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        request.setValue(userAgent, forHTTPHeaderField: "User-Agent")
        request.setValue(clientKind, forHTTPHeaderField: "X-Client-Kind")
        request.setValue(clientVersion, forHTTPHeaderField: "X-Client-Version")
        return request
    }
}

/// HTTP client for `GET /v1/health` and `GET /v1/projects/{projectId}/nodes`.
///
/// Uses direct connections (see `DirectSessionFactory`). The node token is
/// intentionally not sent: both endpoints are unprotected in the coordinator
/// contract, and the console keeps the node token scoped to the runner child
/// process.
public final class CoordinatorProbeClient: @unchecked Sendable {
    public let baseURL: HTTPBaseURL
    public let timeout: TimeInterval
    public let evaluator: CoordinatorStatusEvaluator

    private let session: URLSession
    private let clock: @Sendable () -> Date

    public init(
        baseURL: HTTPBaseURL,
        timeout: TimeInterval = 2.0,
        evaluator: CoordinatorStatusEvaluator = CoordinatorStatusEvaluator(),
        clock: @escaping @Sendable () -> Date = { Date() }
    ) {
        self.baseURL = baseURL
        let effectiveTimeout = max(0.05, timeout)
        self.timeout = effectiveTimeout
        self.evaluator = evaluator
        self.clock = clock
        self.session = DirectSessionFactory.makeSession(timeout: effectiveTimeout)
    }

    public func fetchHealth() async -> ProbeResult<CoordinatorHealth> {
        await get(url: baseURL.healthURL)
    }

    public func fetchNodeDirectory(projectID: String) async -> ProbeResult<NodeDirectoryPage> {
        await get(url: baseURL.nodeDirectoryURL(projectID: projectID))
    }

    /// Probe health and the project node directory concurrently and evaluate
    /// them into a `ConsoleStatus`.
    public func probe(_ plan: CoordinatorProbePlan, runnerRunning: Bool) async -> ConsoleStatus {
        async let healthResult = fetchHealth()
        async let directoryResult = fetchNodeDirectory(projectID: plan.expectation.projectID)
        let (health, directory) = await (healthResult, directoryResult)
        return evaluator.evaluate(
            health: health,
            directory: directory,
            expectation: plan.expectation,
            runnerRunning: runnerRunning,
            checkedAt: clock()
        )
    }

    private func get<Value: Decodable & Equatable & Sendable>(url: URL) async -> ProbeResult<Value> {
        let request = DirectSessionFactory.makeRequest(url: url, timeout: timeout)
        let started = Date()
        do {
            let (data, response) = try await session.data(for: request)
            let latency = max(0, Date().timeIntervalSince(started) * 1000)
            guard let http = response as? HTTPURLResponse else {
                return .failure(.invalidResponse(message: "Coordinator returned a non-HTTP response."))
            }
            guard (200...299).contains(http.statusCode) else {
                let payload = try? JSONDecoder().decode(CoordinatorErrorPayload.self, from: data)
                return .failure(.httpStatus(http.statusCode, code: payload?.code, message: payload?.message))
            }
            do {
                let value = try JSONDecoder().decode(Value.self, from: data)
                return .success(value, latencyMilliseconds: latency)
            } catch {
                return .failure(.invalidResponse(message: "Coordinator returned an unexpected response for \(url.path)."))
            }
        } catch is CancellationError {
            return .failure(.cancelled)
        } catch let error as URLError {
            return .failure(Self.mapURLError(error))
        } catch {
            return .failure(.transport(code: -1, message: error.localizedDescription))
        }
    }

    public static func mapURLError(_ error: URLError) -> ProbeFailure {
        switch error.code {
        case .cancelled:
            return .cancelled
        case .timedOut:
            return .timedOut
        case .cannotConnectToHost:
            return .unreachable(message: "Could not connect to the coordinator. Is it running and reachable?")
        case .cannotFindHost, .dnsLookupFailed:
            return .unreachable(message: "Coordinator host could not be resolved.")
        case .notConnectedToInternet:
            return .unreachable(message: "No network route to the coordinator.")
        case .networkConnectionLost:
            return .transport(code: error.code.rawValue, message: "The connection to the coordinator was lost.")
        default:
            return .transport(code: error.code.rawValue, message: error.localizedDescription)
        }
    }
}
