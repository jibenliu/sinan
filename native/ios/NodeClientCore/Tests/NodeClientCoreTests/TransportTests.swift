import Foundation
import XCTest
@testable import NodeClientCore

/// URLProtocol stub so `LiveHTTPTransport` (real URLSession, no redirect
/// following, real header handling) can be exercised without a server.
final class StubURLProtocol: URLProtocol, @unchecked Sendable {
    struct Stub: Sendable {
        let status: Int
        let headers: [String: String]
        let body: Data

        init(status: Int = 200, headers: [String: String] = ["Content-Type": "application/json"], body: Data = Data()) {
            self.status = status
            self.headers = headers
            self.body = body
        }

        init(status: Int = 200, json: String) {
            self.init(status: status, headers: ["Content-Type": "application/json"], body: Data(json.utf8))
        }
    }

    private static let lock = NSLock()
    nonisolated(unsafe) private static var handler: (@Sendable (URLRequest) throws -> Stub)?
    nonisolated(unsafe) private static var recorded: [String] = []
    nonisolated(unsafe) private static var recordedHeaders: [[String: String]] = []

    static func install(_ handler: @escaping @Sendable (URLRequest) throws -> Stub) {
        lock.lock()
        self.handler = handler
        recorded = []
        recordedHeaders = []
        lock.unlock()
    }

    static func reset() {
        lock.lock()
        handler = nil
        recorded = []
        recordedHeaders = []
        lock.unlock()
    }

    static var requests: [String] {
        lock.lock()
        defer { lock.unlock() }
        return recorded
    }

    static var requestHeaders: [[String: String]] {
        lock.lock()
        defer { lock.unlock() }
        return recordedHeaders
    }

    override class func canInit(with request: URLRequest) -> Bool {
        true
    }

    override class func canonicalRequest(for request: URLRequest) -> URLRequest {
        request
    }

    override func startLoading() {
        Self.lock.lock()
        let currentHandler = Self.handler
        Self.recorded.append(request.url?.absoluteString ?? "")
        var headers: [String: String] = [:]
        for (key, value) in request.allHTTPHeaderFields ?? [:] {
            headers[key.lowercased()] = value
        }
        Self.recordedHeaders.append(headers)
        Self.lock.unlock()

        guard let currentHandler else {
            client?.urlProtocol(self, didFailWithError: URLError(.badServerResponse))
            return
        }
        do {
            let stub = try currentHandler(request)
            let response = HTTPURLResponse(
                url: request.url ?? URL(string: "http://invalid.invalid")!,
                statusCode: stub.status,
                httpVersion: "HTTP/1.1",
                headerFields: stub.headers
            )!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: stub.body)
            client?.urlProtocolDidFinishLoading(self)
        } catch {
            client?.urlProtocol(self, didFailWithError: error)
        }
    }

    override func stopLoading() {}
}

final class LiveHTTPTransportTests: XCTestCase {
    override func tearDown() {
        StubURLProtocol.reset()
        super.tearDown()
    }

    private func makeTransport(timeout: TimeInterval = 5) -> LiveHTTPTransport {
        let configuration = LiveHTTPTransport.makeConfiguration(timeout: timeout)
        configuration.protocolClasses = [StubURLProtocol.self]
        return LiveHTTPTransport(configuration: configuration)
    }

    func testSessionConfigurationDisablesAmbientCookieJarAndCache() {
        let configuration = LiveHTTPTransport.makeConfiguration(timeout: 7)
        XCTAssertEqual(configuration.timeoutIntervalForRequest, 7)
        XCTAssertFalse(configuration.httpShouldSetCookies)
        XCTAssertNil(configuration.httpCookieStorage)
        XCTAssertEqual(configuration.httpCookieAcceptPolicy, .never)
        XCTAssertNil(configuration.urlCache)
        XCTAssertNil(configuration.urlCredentialStorage)
        XCTAssertEqual(configuration.requestCachePolicy, .reloadIgnoringLocalCacheData)
        XCTAssertFalse(configuration.waitsForConnectivity)
    }

    func testRedirectIsNotFollowed() async throws {
        StubURLProtocol.install { _ in
            StubURLProtocol.Stub(
                status: 302,
                headers: ["Location": "https://idp.example.com/login", "Content-Type": "text/html"],
                body: Data()
            )
        }
        let transport = makeTransport()
        let request = URLRequest(url: URL(string: "https://sinan.example.com/api/v1/health")!)
        let response = try await transport.send(request)
        XCTAssertEqual(response.statusCode, 302)
        XCTAssertEqual(response.headers["location"], "https://idp.example.com/login")
        XCTAssertEqual(StubURLProtocol.requests, ["https://sinan.example.com/api/v1/health"], "the redirect target must not be requested")
    }

    func testTrustedAPIMapsEdgeRedirectToUnauthenticated() async {
        StubURLProtocol.install { _ in
            StubURLProtocol.Stub(
                status: 302,
                headers: ["Location": "https://sinan.example.com/oauth2/sign_in", "Content-Type": "text/html"],
                body: Data()
            )
        }
        let api = NodeClientAPI(
            configuration: makeTrustedConfiguration(),
            identity: makeTrustedIdentity(),
            transport: makeTransport()
        )
        do {
            _ = try await api.fetchHealth()
            XCTFail("expected unauthenticated")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .unauthenticated)
            XCTAssertEqual(error.status, 302)
            XCTAssertTrue(error.message.contains("Sign in"))
        } catch {
            XCTFail("unexpected error: \(error)")
        }
        XCTAssertEqual(StubURLProtocol.requests.count, 1)
    }

    func testDevAPIThroughLiveTransportSendsActorAndDecodesJSON() async throws {
        StubURLProtocol.install { _ in
            StubURLProtocol.Stub(status: 200, json: #"{"status":"ok"}"#)
        }
        let api = NodeClientAPI(
            configuration: makeDevConfiguration(),
            identity: .dev(actor: "actor:U7"),
            transport: makeTransport()
        )
        let health = try await api.fetchHealth()
        XCTAssertTrue(health.isHealthy)
        let headers = try XCTUnwrap(StubURLProtocol.requestHeaders.first)
        XCTAssertEqual(headers["x-actor"], "actor:U7")
        XCTAssertEqual(headers["accept"], "application/json")
        XCTAssertEqual(headers["cache-control"], "no-store")
        XCTAssertEqual(headers["x-client-kind"], NodeClientAPI.clientKind)
        XCTAssertEqual(headers["x-client-version"], "0.1.0")
#if os(macOS)
        XCTAssertEqual(headers["x-client-kind"], "macos")
#else
        XCTAssertEqual(headers["x-client-kind"], "ios")
#endif
        XCTAssertNil(headers["cookie"])
        XCTAssertTrue(StubURLProtocol.requests.first?.contains("/api/v1/health") ?? false)
    }

    func testTrustedAPIThroughLiveTransportSendsCookieAndNoActor() async throws {
        StubURLProtocol.install { _ in
            StubURLProtocol.Stub(status: 200, json: #"{"items":[],"nextCursor":"0","hasMore":false}"#)
        }
        let api = NodeClientAPI(
            configuration: makeTrustedConfiguration(),
            identity: makeTrustedIdentity(cookie: "__Host-sinan_sso=live-cookie"),
            transport: makeTransport()
        )
        _ = try await api.fetchTaskList(projectID: "P9", limit: 10)
        let headers = try XCTUnwrap(StubURLProtocol.requestHeaders.first)
        XCTAssertEqual(headers["cookie"], "__Host-sinan_sso=live-cookie")
        XCTAssertNil(headers["x-actor"])
        XCTAssertEqual(headers["x-client-kind"], NodeClientAPI.clientKind)
        XCTAssertEqual(headers["x-client-version"], "0.1.0")
        let url = try XCTUnwrap(StubURLProtocol.requests.first)
        XCTAssertTrue(url.contains("/api/v1/tasks?"), "url: \(url)")
        XCTAssertTrue(url.contains("projectId=P9"))
        XCTAssertTrue(url.contains("limit=10"))
    }

    func testLiveTransportMapsTransportFailure() async {
        StubURLProtocol.install { _ in throw URLError(.timedOut) }
        let transport = makeTransport()
        do {
            _ = try await transport.send(URLRequest(url: URL(string: "https://sinan.example.com/api/v1/health")!))
            XCTFail("expected error")
        } catch let error as URLError {
            XCTAssertEqual(error.code, .timedOut)
        } catch {
            XCTFail("unexpected error: \(error)")
        }

        let api = NodeClientAPI(
            configuration: makeDevConfiguration(),
            identity: .dev(actor: "actor:U7"),
            transport: transport
        )
        do {
            _ = try await api.fetchHealth()
            XCTFail("expected timeout")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .timeout)
        } catch {
            XCTFail("unexpected error: \(error)")
        }
    }
}
