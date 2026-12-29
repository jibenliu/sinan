import CFNetwork
import Foundation
import XCTest
@testable import NodeConsoleCore

final class DirectSessionFactoryTests: XCTestCase {
    func testConfigurationDisablesAmbientProxiesAndCaching() throws {
        let configuration = DirectSessionFactory.makeConfiguration(timeout: 3.5)
        let proxy = try XCTUnwrap(configuration.connectionProxyDictionary)
        XCTAssertEqual(proxy[kCFNetworkProxiesHTTPEnable as String] as? Bool, false)
        XCTAssertEqual(proxy[kCFNetworkProxiesHTTPSEnable as String] as? Bool, false)
        XCTAssertEqual(proxy[kCFNetworkProxiesSOCKSEnable as String] as? Bool, false)
        XCTAssertEqual(proxy[kCFNetworkProxiesProxyAutoConfigEnable as String] as? Bool, false)
        XCTAssertEqual(proxy[kCFNetworkProxiesProxyAutoDiscoveryEnable as String] as? Bool, false)
        XCTAssertNil(configuration.urlCache)
        XCTAssertNil(configuration.httpCookieStorage)
        XCTAssertNil(configuration.urlCredentialStorage)
        XCTAssertFalse(configuration.httpShouldSetCookies)
        XCTAssertEqual(configuration.httpCookieAcceptPolicy, .never)
        XCTAssertEqual(configuration.requestCachePolicy, .reloadIgnoringLocalCacheData)
        XCTAssertFalse(configuration.waitsForConnectivity)
        XCTAssertEqual(configuration.timeoutIntervalForRequest, 3.5)
        XCTAssertEqual(configuration.timeoutIntervalForResource, 3.5)
    }

    func testRequestIsAnAnonymousJSONGetWithoutNodeToken() throws {
        let url = try XCTUnwrap(URL(string: "http://127.0.0.1:8080/v1/health"))
        let request = DirectSessionFactory.makeRequest(url: url, timeout: 2.0)
        XCTAssertEqual(request.httpMethod, "GET")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Accept"), "application/json")
        XCTAssertTrue(request.value(forHTTPHeaderField: "User-Agent")?.contains("NodeConsole") == true)
        XCTAssertEqual(request.value(forHTTPHeaderField: "X-Client-Kind"), "macos")
        XCTAssertEqual(request.value(forHTTPHeaderField: "X-Client-Version"), "0.1.0")
        XCTAssertFalse(request.httpShouldHandleCookies)
        XCTAssertEqual(request.cachePolicy, .reloadIgnoringLocalCacheData)
        for header in ["X-Node-Token", "X-Node-Id", "X-Actor", "Authorization", "Cookie"] {
            XCTAssertNil(request.value(forHTTPHeaderField: header), "unexpected header \(header)")
        }
    }
}

final class CoordinatorProbeClientTests: NodeConsoleTestCase {
    private let clockNow = Date(timeIntervalSince1970: 1_800_000_000)

    private func iso(_ date: Date) -> String {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        return formatter.string(from: date)
    }

    private func directoryJSON(nodeID: String = "N3", harness: String = "codex", lastSeen: Date? = nil) -> String {
        let timestamp = iso(lastSeen ?? clockNow.addingTimeInterval(-5))
        return """
        {"nodes":[{"nodeId":"\(nodeID)","capabilityRef":"K1","lastSeen":"\(timestamp)","availableActions":["write","read"],"environment":{"harness":"\(harness)","deviceVersion":"native-test"}}]}
        """
    }

    func testHealthAndDirectoryRequestsAreDirectAnonymousGets() async throws {
        let directoryBody = directoryJSON()
        let server = LoopbackTestServer { request in
            switch request.path {
            case "/v1/health":
                return .init(status: 200, statusText: "OK", body: Data(#"{"status":"ok"}"#.utf8))
            case "/v1/projects/P9/nodes":
                return .init(status: 200, statusText: "OK", body: Data(directoryBody.utf8))
            default:
                return .init(status: 404, statusText: "Not Found", body: Data(#"{"code":"NOT_FOUND","message":"route not found"}"#.utf8))
            }
        }
        try server.start()
        defer { server.stop() }

        let base = try HTTPBaseURL.parse(server.baseURL)
        let client = CoordinatorProbeClient(baseURL: base, timeout: 2.0)
        let health = await client.fetchHealth()
        let directory = await client.fetchNodeDirectory(projectID: "P9")

        guard case .success(let healthPayload, let healthLatency) = health else {
            XCTFail("health failed: \(health)")
            return
        }
        XCTAssertEqual(healthPayload, CoordinatorHealth(status: "ok"))
        XCTAssertTrue(healthPayload.isHealthy)
        XCTAssertGreaterThanOrEqual(healthLatency, 0)

        guard case .success(let page, let directoryLatency) = directory else {
            XCTFail("directory failed: \(directory)")
            return
        }
        XCTAssertEqual(page.nodes.map(\.nodeID), ["N3"])
        XCTAssertEqual(page.nodes.first?.reportedHarness, "codex")
        XCTAssertGreaterThanOrEqual(directoryLatency, 0)

        let requests = server.requests
        XCTAssertEqual(requests.map(\.path), ["/v1/health", "/v1/projects/P9/nodes"])
        for request in requests {
            XCTAssertEqual(request.method, "GET")
            XCTAssertEqual(request.headers["accept"], "application/json")
            XCTAssertTrue(request.headers["user-agent"]?.contains("NodeConsole") == true)
            XCTAssertEqual(request.headers["x-client-kind"], "macos")
            XCTAssertEqual(request.headers["x-client-version"], "0.1.0")
            XCTAssertNil(request.headers["x-node-token"], "probes must not send the node token")
            XCTAssertNil(request.headers["x-node-id"])
            XCTAssertNil(request.headers["x-actor"])
            XCTAssertNil(request.headers["authorization"])
            XCTAssertNil(request.headers["cookie"])
        }
    }

    func testProjectIDIsEncodedInDirectoryRequestPath() async throws {
        let server = LoopbackTestServer { _ in
            .init(status: 200, statusText: "OK", body: Data(#"{"nodes":[]}"#.utf8))
        }
        try server.start()
        defer { server.stop() }
        let base = try HTTPBaseURL.parse(server.baseURL)
        let client = CoordinatorProbeClient(baseURL: base, timeout: 2.0)
        _ = await client.fetchNodeDirectory(projectID: "P 9/x")
        let path = try XCTUnwrap(server.requests.first?.path)
        XCTAssertTrue(path.hasPrefix("/v1/projects/"), "path was \(path)")
        XCTAssertTrue(path.contains("P%209%2Fx"), "path was \(path)")
        XCTAssertTrue(path.hasSuffix("/nodes"), "path was \(path)")
    }

    func testProbeEvaluatesTaskReadinessWithRunnerState() async throws {
        let directoryBody = directoryJSON(lastSeen: clockNow.addingTimeInterval(-5))
        let server = LoopbackTestServer { request in
            if request.path == "/v1/health" {
                return .init(status: 200, statusText: "OK", body: Data(#"{"status":"ok"}"#.utf8))
            }
            return .init(status: 200, statusText: "OK", body: Data(directoryBody.utf8))
        }
        try server.start()
        defer { server.stop() }

        let base = try HTTPBaseURL.parse(server.baseURL)
        let fixedNow = clockNow
        let evaluator = CoordinatorStatusEvaluator()
        let client = CoordinatorProbeClient(baseURL: base, timeout: 2.0, evaluator: evaluator, clock: { fixedNow })
        let plan = CoordinatorProbePlan(
            coordinator: base,
            expectation: NodeExpectation(
                nodeID: "N3",
                projectID: "P9",
                capabilityRef: "K1",
                harness: .codex,
                staleAfter: 45
            )
        )

        let running = await client.probe(plan, runnerRunning: true)
        XCTAssertTrue(running.taskReadiness.isReady)
        XCTAssertEqual(running.registration.state, .registered)
        XCTAssertTrue(running.registration.issues.isEmpty)
        XCTAssertEqual(running.checkedAt, clockNow)

        let stopped = await client.probe(plan, runnerRunning: false)
        XCTAssertFalse(stopped.taskReadiness.isReady)
        XCTAssertTrue(stopped.taskReadiness.reasons.contains { $0.contains("runner is not running") })
        XCTAssertEqual(server.requests.count, 4)
    }

    func testHTTPErrorPayloadIsSurfaced() async throws {
        let server = LoopbackTestServer { request in
            if request.path == "/v1/health" {
                return .init(
                    status: 401,
                    statusText: "Unauthorized",
                    body: Data(#"{"code":"NODE_UNAUTHENTICATED","message":"missing node token"}"#.utf8)
                )
            }
            return .init(status: 500, statusText: "Internal Server Error", body: Data("plain failure".utf8))
        }
        try server.start()
        defer { server.stop() }
        let base = try HTTPBaseURL.parse(server.baseURL)
        let client = CoordinatorProbeClient(baseURL: base, timeout: 2.0)

        let unauthorized = await client.fetchHealth()
        XCTAssertEqual(unauthorized.failure, .httpStatus(401, code: "NODE_UNAUTHENTICATED", message: "missing node token"))
        XCTAssertEqual(unauthorized.failure?.message, "HTTP 401 NODE_UNAUTHENTICATED: missing node token")

        let plain = await client.fetchNodeDirectory(projectID: "P9")
        XCTAssertEqual(plain.failure, .httpStatus(500, code: nil, message: nil))
        XCTAssertEqual(plain.failure?.message, "HTTP 500")
    }

    func testMalformedResponsesBecomeInvalidResponse() async throws {
        let server = LoopbackTestServer { request in
            if request.path == "/v1/health" {
                return .init(status: 200, statusText: "OK", body: Data("{not json".utf8))
            }
            if request.path.hasPrefix("/v1/projects/bad-json") {
                return .init(status: 200, statusText: "OK", body: Data(#"{"status":5}"#.utf8))
            }
            return .init(status: 200, statusText: "OK", body: Data(#"{"nodes":"oops"}"#.utf8))
        }
        try server.start()
        defer { server.stop() }
        let base = try HTTPBaseURL.parse(server.baseURL)
        let client = CoordinatorProbeClient(baseURL: base, timeout: 2.0)

        let health = await client.fetchHealth()
        guard case .failure(.invalidResponse(let healthMessage)) = health else {
            XCTFail("expected invalidResponse, got \(health)")
            return
        }
        XCTAssertTrue(healthMessage.contains("/v1/health"))

        let directory = await client.fetchNodeDirectory(projectID: "P9")
        guard case .failure(.invalidResponse(let directoryMessage)) = directory else {
            XCTFail("expected invalidResponse, got \(directory)")
            return
        }
        XCTAssertTrue(directoryMessage.contains("/v1/projects/P9/nodes"))
    }

    func testConnectionRefusedMapsToUnreachable() async throws {
        let server = LoopbackTestServer { _ in .init(body: Data(#"{"status":"ok"}"#.utf8)) }
        try server.start()
        let baseString = server.baseURL
        server.stop()
        let base = try HTTPBaseURL.parse(baseString)
        let client = CoordinatorProbeClient(baseURL: base, timeout: 1.0)
        let result = await client.fetchHealth()
        guard case .failure(.unreachable(let message)) = result else {
            XCTFail("expected unreachable, got \(result)")
            return
        }
        XCTAssertTrue(message.contains("Could not connect to the coordinator"))
    }

    func testSlowServerMapsToTimedOut() async throws {
        let server = LoopbackTestServer { _ in
            .init(status: 200, statusText: "OK", body: Data(#"{"status":"ok"}"#.utf8), delay: 1.0)
        }
        try server.start()
        defer { server.stop() }
        let base = try HTTPBaseURL.parse(server.baseURL)
        let client = CoordinatorProbeClient(baseURL: base, timeout: 0.2)
        let started = Date()
        let result = await client.fetchHealth()
        let elapsed = Date().timeIntervalSince(started)
        XCTAssertEqual(result.failure, .timedOut)
        XCTAssertLessThan(elapsed, 0.9)
    }

    func testProbesStillWorkWithDeadAmbientProxyEnvironment() async throws {
        let names = ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"]
        let previous = names.map { ($0, ProcessInfo.processInfo.environment[$0]) }
        for name in names {
            setenv(name, "http://127.0.0.1:9", 1)
        }
        defer {
            for (name, value) in previous {
                if let value {
                    setenv(name, value, 1)
                } else {
                    unsetenv(name)
                }
            }
        }

        let server = LoopbackTestServer { request in
            if request.path == "/v1/health" {
                return .init(status: 200, statusText: "OK", body: Data(#"{"status":"ok"}"#.utf8))
            }
            return .init(status: 200, statusText: "OK", body: Data(#"{"nodes":[]}"#.utf8))
        }
        try server.start()
        defer { server.stop() }
        let base = try HTTPBaseURL.parse(server.baseURL)
        let client = CoordinatorProbeClient(baseURL: base, timeout: 2.0)
        let health = await client.fetchHealth()
        let directory = await client.fetchNodeDirectory(projectID: "P9")
        XCTAssertNotNil(health.value, "health should bypass dead ambient proxies: \(health)")
        XCTAssertNotNil(directory.value, "directory should bypass dead ambient proxies: \(directory)")
    }

    func testURLErrorMapping() {
        XCTAssertEqual(CoordinatorProbeClient.mapURLError(URLError(.timedOut)), .timedOut)
        XCTAssertEqual(CoordinatorProbeClient.mapURLError(URLError(.cancelled)), .cancelled)
        XCTAssertEqual(
            CoordinatorProbeClient.mapURLError(URLError(.cannotConnectToHost)),
            .unreachable(message: "Could not connect to the coordinator. Is it running and reachable?")
        )
        XCTAssertEqual(
            CoordinatorProbeClient.mapURLError(URLError(.cannotFindHost)),
            .unreachable(message: "Coordinator host could not be resolved.")
        )
        XCTAssertEqual(
            CoordinatorProbeClient.mapURLError(URLError(.notConnectedToInternet)),
            .unreachable(message: "No network route to the coordinator.")
        )
        let transport = CoordinatorProbeClient.mapURLError(URLError(.badServerResponse))
        if case .transport(let code, _) = transport {
            XCTAssertEqual(code, URLError.Code.badServerResponse.rawValue)
        } else {
            XCTFail("expected transport failure, got \(transport)")
        }
    }
}
