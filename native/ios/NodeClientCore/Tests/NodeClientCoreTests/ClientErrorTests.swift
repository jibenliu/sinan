import Foundation
import XCTest
@testable import NodeClientCore

final class ClientErrorTests: XCTestCase {
    private func payload(_ code: String, _ message: String) -> Data {
        Data(#"{"code":"\#(code)","message":"\#(message)"}"#.utf8)
    }

    func testMapsHTTPStatusesWithCoordinatorAndProxyCodes() {
        let unauthorized = ClientError.mapHTTP(
            status: 401,
            data: payload("UNAUTHENTICATED", "trusted identity header is missing"),
            contentType: "application/json",
            identityMode: .trusted
        )
        XCTAssertEqual(unauthorized.kind, .unauthenticated)
        XCTAssertEqual(unauthorized.status, 401)
        XCTAssertEqual(unauthorized.code, "UNAUTHENTICATED")
        XCTAssertEqual(unauthorized.userFacingMessage, "HTTP 401 UNAUTHENTICATED: trusted identity header is missing")
        XCTAssertTrue(unauthorized.isUnauthenticated)

        let stale = ClientError.mapHTTP(
            status: 409,
            data: payload("APPROVAL_STALE", "task revision changed since approval opened"),
            contentType: "application/json",
            identityMode: .dev
        )
        XCTAssertEqual(stale.kind, .conflict)
        XCTAssertEqual(stale.code, "APPROVAL_STALE")
        XCTAssertTrue(stale.isStaleConflict)
        XCTAssertTrue(stale.recoverySuggestion?.contains("Refresh") ?? false)

        let expired = ClientError.mapHTTP(
            status: 410,
            data: payload("EXPIRED", "approval has expired"),
            contentType: "application/json",
            identityMode: .dev
        )
        XCTAssertEqual(expired.kind, .gone)
        XCTAssertTrue(expired.isStaleConflict)

        let precondition = ClientError.mapHTTP(
            status: 412,
            data: payload("BOUND_DIGEST_MISMATCH", "boundDigest does not match"),
            contentType: "application/json",
            identityMode: .dev
        )
        XCTAssertEqual(precondition.kind, .preconditionFailed)
        XCTAssertTrue(precondition.recoverySuggestion?.contains("binding") ?? false)

        let forbidden = ClientError.mapHTTP(
            status: 403,
            data: payload("FORBIDDEN", "the managed Harness session belongs to another subject"),
            contentType: "application/json",
            identityMode: .trusted
        )
        XCTAssertEqual(forbidden.kind, .forbidden)
        XCTAssertEqual(forbidden.code, "FORBIDDEN")

        let proxyUnavailable = ClientError.mapHTTP(
            status: 502,
            data: payload("COORDINATOR_UNAVAILABLE", "connection refused"),
            contentType: "application/json",
            identityMode: .dev
        )
        XCTAssertEqual(proxyUnavailable.kind, .server)
        XCTAssertTrue(proxyUnavailable.isRetryable)
        XCTAssertTrue(proxyUnavailable.recoverySuggestion?.contains("coordinator") ?? false)
        XCTAssertEqual(proxyUnavailable.userFacingMessage, "HTTP 502 COORDINATOR_UNAVAILABLE: connection refused")
    }

    func testMapsOtherStatusesWithFallbackMessages() {
        let badRequest = ClientError.mapHTTP(status: 400, data: Data(), contentType: nil, identityMode: .dev)
        XCTAssertEqual(badRequest.kind, .badRequest)
        XCTAssertEqual(badRequest.userFacingMessage, "HTTP 400: The request was rejected as invalid.")

        let notFound = ClientError.mapHTTP(status: 404, data: Data(), contentType: nil, identityMode: .dev)
        XCTAssertEqual(notFound.kind, .notFound)

        let unsupported = ClientError.mapHTTP(
            status: 422,
            data: payload("UNSUPPORTED", "unsupported correction choice"),
            contentType: "application/json",
            identityMode: .dev
        )
        XCTAssertEqual(unsupported.kind, .unsupported)
        XCTAssertEqual(unsupported.code, "UNSUPPORTED")

        let server = ClientError.mapHTTP(status: 500, data: Data(), contentType: nil, identityMode: .dev)
        XCTAssertEqual(server.kind, .server)
        XCTAssertTrue(server.isRetryable)
    }

    func testRedirectAndHTMLHandlingDifferByMode() {
        let trustedRedirect = ClientError.mapHTTP(
            status: 302,
            data: Data(),
            contentType: "text/html",
            identityMode: .trusted
        )
        XCTAssertEqual(trustedRedirect.kind, .unauthenticated)
        XCTAssertTrue(trustedRedirect.isUnauthenticated)
        XCTAssertTrue(trustedRedirect.message.contains("sign in"))

        let devRedirect = ClientError.mapHTTP(
            status: 302,
            data: Data(),
            contentType: "text/html",
            identityMode: .dev
        )
        XCTAssertEqual(devRedirect.kind, .unexpectedRedirect)
        XCTAssertTrue(devRedirect.isUnauthenticated)

        let trustedHTML = ClientError.mapHTTP(
            status: 200,
            data: Data("<!doctype html><html><body>Sign in</body></html>".utf8),
            contentType: "text/html; charset=utf-8",
            identityMode: .trusted
        )
        XCTAssertEqual(trustedHTML.kind, .unauthenticated)
        XCTAssertTrue(trustedHTML.message.contains("sign-in page"))

        let devHTML = ClientError.mapHTTP(
            status: 200,
            data: Data("<html><body>oops</body></html>".utf8),
            contentType: "text/html",
            identityMode: .dev
        )
        XCTAssertEqual(devHTML.kind, .invalidResponse)
    }

    func testHTMLDetectionAndPayloadTolerance() {
        XCTAssertTrue(ClientError.isHTMLResponse(data: Data("  <html>".utf8), contentType: nil))
        XCTAssertTrue(ClientError.isHTMLResponse(data: Data("{}".utf8), contentType: "text/html"))
        XCTAssertFalse(ClientError.isHTMLResponse(data: Data(#"{"ok":true}"#.utf8), contentType: "application/json"))
        XCTAssertFalse(ClientError.isHTMLResponse(data: Data(), contentType: nil))

        let weirdPayload = ClientError.mapHTTP(
            status: 409,
            data: Data(#"{"code":5,"message":123}"#.utf8),
            contentType: "application/json",
            identityMode: .dev
        )
        XCTAssertEqual(weirdPayload.kind, .conflict)
        XCTAssertNil(weirdPayload.code)
    }

    func testURLErrorMapping() {
        XCTAssertEqual(ClientError.mapURLError(URLError(.timedOut)).kind, .timeout)
        XCTAssertEqual(ClientError.mapURLError(URLError(.cancelled)).kind, .cancelled)
        let refused = ClientError.mapURLError(URLError(.cannotConnectToHost))
        XCTAssertEqual(refused.kind, .transport)
        XCTAssertTrue(refused.message.contains("Could not connect"))
        XCTAssertTrue(refused.isRetryable)
        XCTAssertEqual(ClientError.mapURLError(URLError(.cannotFindHost)).kind, .transport)
        XCTAssertEqual(ClientError.mapURLError(URLError(.notConnectedToInternet)).kind, .transport)
        XCTAssertEqual(ClientError.mapURLError(URLError(.networkConnectionLost)).kind, .transport)
        let tls = ClientError.mapURLError(URLError(.serverCertificateUntrusted))
        XCTAssertEqual(tls.kind, .transport)
        XCTAssertTrue(tls.message.contains("TLS"))
        XCTAssertEqual(ClientError.mapURLError(URLError(.badServerResponse)).kind, .transport)
    }

    func testRecoverySuggestionsForKnownCodes() {
        XCTAssertTrue(ClientError(kind: .conflict, status: 409, code: "KEY_REUSED", message: "x").recoverySuggestion?.contains("fresh idempotency key") ?? false)
        XCTAssertTrue(ClientError(kind: .conflict, status: 409, code: "GOAL_VERSION_CONFLICT", message: "x").recoverySuggestion?.contains("goal version") ?? false)
        XCTAssertTrue(ClientError(kind: .conflict, status: 409, code: "CONTROL_IN_PROGRESS", message: "x").recoverySuggestion?.contains("in flight") ?? false)
        XCTAssertTrue(ClientError(kind: .conflict, status: 409, code: "CONTROL_NOT_RETRYABLE", message: "x").recoverySuggestion?.contains("degraded") ?? false)
        XCTAssertTrue(ClientError(kind: .conflict, status: 409, code: "STEER_IN_PROGRESS", message: "x").recoverySuggestion?.contains("in flight") ?? false)
        XCTAssertTrue(ClientError(kind: .conflict, status: 409, code: "APPROVAL_STALE", message: "x").recoverySuggestion?.contains("Refresh") ?? false)
        XCTAssertTrue(ClientError(kind: .invalidRequest, code: "FORBIDDEN", message: "x").recoverySuggestion?.contains("not authorized") ?? false)
        XCTAssertTrue(ClientError(kind: .forbidden, status: 403, message: "x").recoverySuggestion?.contains("not authorized") ?? false)
        XCTAssertNil(ClientError(kind: .cancelled, message: "x").recoverySuggestion)
        XCTAssertTrue(ClientError(kind: .timeout, message: "x").recoverySuggestion?.contains("connectivity") ?? false)
        XCTAssertFalse(ClientError(kind: .conflict, status: 409, code: "SOMETHING_ELSE", message: "x").recoverySuggestion?.isEmpty ?? true)
    }
}
