import Foundation
import XCTest
@testable import NodeClientCore

final class IdentityInfoTests: XCTestCase {
    func testDecodesDevIdentity() throws {
        let json = """
        {"mode":"dev","identityHeader":null,"actor":null,"authenticated":false,"actorEditable":true,"projectClaimsHeader":null,"projects":[]}
        """
        let info = try JSONDecoder().decode(IdentityInfo.self, from: Data(json.utf8))
        XCTAssertEqual(info.mode, "dev")
        XCTAssertFalse(info.isTrusted)
        XCTAssertFalse(info.isAuthenticated)
        XCTAssertEqual(info.actorEditable, true)
        XCTAssertNil(info.trimmedActor)
        XCTAssertEqual(info.projects, [])
    }

    func testDecodesTrustedIdentityAndClaims() throws {
        let json = """
        {"mode":"trusted-header","identityHeader":"X-Authenticated-Subject","actor":"user:alice","authenticated":true,"actorEditable":false,"projectClaimsHeader":"X-Authenticated-Projects","projects":["P9"," P10 ",""]}
        """
        let info = try JSONDecoder().decode(IdentityInfo.self, from: Data(json.utf8))
        XCTAssertTrue(info.isTrusted)
        XCTAssertTrue(info.isAuthenticated)
        XCTAssertEqual(info.trimmedActor, "user:alice")
        XCTAssertEqual(info.trimmedProjects, ["P9", "P10"])
        XCTAssertEqual(info.identityHeader, "X-Authenticated-Subject")
        XCTAssertEqual(info.projectClaimsHeader, "X-Authenticated-Projects")
    }

    func testDecodesUnauthenticatedAndPartialBodiesTolerantly() throws {
        let unauthenticated = try JSONDecoder().decode(
            IdentityInfo.self,
            from: Data(#"{"mode":"trusted-header","actor":null,"authenticated":false,"code":"UNAUTHENTICATED","message":"trusted identity header is missing","projects":[]}"#.utf8)
        )
        XCTAssertTrue(unauthenticated.isTrusted)
        XCTAssertFalse(unauthenticated.isAuthenticated)
        XCTAssertEqual(unauthenticated.code, "UNAUTHENTICATED")
        XCTAssertEqual(unauthenticated.message, "trusted identity header is missing")

        let partial = try JSONDecoder().decode(IdentityInfo.self, from: Data(#"{"actor":"user:bob"}"#.utf8))
        XCTAssertEqual(partial.mode, "unknown")
        XCTAssertFalse(partial.isTrusted)
        XCTAssertEqual(partial.trimmedActor, "user:bob")
    }
}

final class CookieHeaderBuilderTests: XCTestCase {
    private let now = Date(timeIntervalSince1970: 1_800_000_000)

    private func url(_ raw: String) -> URL { URL(string: raw)! }

    private func cookie(
        _ name: String = "__Host-sinan_sso",
        value: String = "abc123",
        domain: String = "sinan.example.com",
        path: String = "/",
        secure: Bool = true,
        expires: Date? = nil
    ) -> CookieRecord {
        CookieRecord(name: name, value: value, domain: domain, path: path, isSecure: secure, expiresAt: expires)
    }

    func testSelectsOnlyEdgeHostCookiesAndExcludesIdPCookies() {
        let header = CookieHeaderBuilder.header(
            for: url("https://sinan.example.com/api/v1/tasks"),
            cookies: [
                cookie("__Host-sinan_sso", value: "edge-session"),
                cookie("_oidc_idp_session", value: "idp-session", domain: "idp.example.org", secure: true),
                cookie("other_host", value: "nope", domain: "example.net", secure: true),
                cookie("domain_cookie", value: "yes", domain: ".sinan.example.com", secure: true),
            ],
            now: now
        )
        XCTAssertEqual(header, "__Host-sinan_sso=edge-session; domain_cookie=yes")
        XCTAssertFalse(header?.contains("idp-session") ?? true)
    }

    func testDomainMatchingRules() {
        let cookies = [
            cookie("exact", value: "1", domain: "sinan.example.com"),
            cookie("dotted", value: "2", domain: ".sinan.example.com"),
            cookie("parent", value: "3", domain: ".example.com"),
            cookie("sibling", value: "4", domain: ".other.example.com"),
            cookie("suffix_trick", value: "5", domain: "nan.example.com"),
        ]
        let header = CookieHeaderBuilder.header(for: url("https://sinan.example.com/"), cookies: cookies, now: now)
        let names = Set((header ?? "").split(separator: ";").map { $0.trimmingCharacters(in: .whitespaces).components(separatedBy: "=").first ?? "" })
        XCTAssertEqual(names, ["exact", "dotted", "parent"])
    }

    func testIPHostsOnlyMatchExactly() {
        let cookies = [
            cookie("edge", value: "1", domain: "127.0.0.1", secure: false),
            cookie("dotted", value: "2", domain: ".127.0.0.1", secure: false),
            cookie("other", value: "3", domain: "0.0.1", secure: false),
        ]
        let header = CookieHeaderBuilder.header(for: url("http://127.0.0.1:8081/api/v1/tasks"), cookies: cookies, now: now)
        XCTAssertEqual(header, "edge=1")
    }

    func testSecureExpiryAndPathMatching() {
        let expired = now.addingTimeInterval(-1)
        let future = now.addingTimeInterval(60)
        let cookies = [
            cookie("secure_only", value: "s", path: "/", secure: true),
            cookie("plain", value: "p", path: "/", secure: false),
            cookie("expired", value: "e", domain: "sinan.example.com", path: "/", secure: false, expires: expired),
            cookie("valid", value: "v", path: "/", secure: false, expires: future),
            cookie("api_path", value: "a", path: "/api", secure: false),
            cookie("api_slash", value: "b", path: "/api/", secure: false),
            cookie("other_path", value: "o", path: "/admin", secure: false),
        ]
        let httpHeader = CookieHeaderBuilder.header(for: url("http://sinan.example.com/api/v1/tasks"), cookies: cookies, now: now)
        XCTAssertEqual(httpHeader, "api_slash=b; api_path=a; plain=p; valid=v")
        XCTAssertFalse(httpHeader?.contains("secure_only") ?? true)
        XCTAssertFalse(httpHeader?.contains("expired") ?? true)
        XCTAssertFalse(httpHeader?.contains("other_path") ?? true)

        let httpsHeader = CookieHeaderBuilder.header(for: url("https://sinan.example.com/api/v1/tasks"), cookies: cookies, now: now)
        XCTAssertTrue(httpsHeader?.contains("secure_only=s") ?? false)

        // `/api` must not match `/apix`.
        let nonMatching = CookieHeaderBuilder.header(
            for: url("https://sinan.example.com/apix"),
            cookies: [cookie("api_path", value: "a", domain: "sinan.example.com", path: "/api", secure: true)],
            now: now
        )
        XCTAssertNil(nonMatching)
    }

    func testRejectsMalformedNamesAndValuesDefensively() {
        let cookies = [
            CookieRecord(name: "bad;name", value: "v", domain: "sinan.example.com", path: "/", isSecure: true),
            CookieRecord(name: "bad value", value: "v", domain: "sinan.example.com", path: "/", isSecure: true),
            CookieRecord(name: "bad\nname", value: "v", domain: "sinan.example.com", path: "/", isSecure: true),
            CookieRecord(name: "crlf", value: "a\r\nX-Evil: 1", domain: "sinan.example.com", path: "/", isSecure: true),
            CookieRecord(name: "semicolon", value: "a; b=c", domain: "sinan.example.com", path: "/", isSecure: true),
            CookieRecord(name: "good", value: "ok", domain: "sinan.example.com", path: "/", isSecure: true),
        ]
        let header = CookieHeaderBuilder.header(for: url("https://sinan.example.com/"), cookies: cookies, now: now)
        XCTAssertEqual(header, "good=ok")
    }

    func testReturnsNilWhenNoCookieMatches() {
        XCTAssertNil(CookieHeaderBuilder.header(for: url("https://sinan.example.com/"), cookies: [], now: now))
        XCTAssertNil(
            CookieHeaderBuilder.header(
                for: url("https://sinan.example.com/"),
                cookies: [cookie(domain: "idp.example.org")],
                now: now
            )
        )
    }

    func testSessionCookieDescriptionIsRedacted() {
        let session = TrustedWebSession(
            cookieHeader: "__Host-sinan_sso=super-secret-session-value",
            identity: IdentityInfo(mode: "trusted-header", actor: "user:alice", authenticated: true, projects: ["P9"])
        )
        XCTAssertEqual(session.actor, "user:alice")
        XCTAssertEqual(session.projects, ["P9"])
        XCTAssertFalse(String(describing: session).contains("super-secret-session-value"))
        XCTAssertFalse(String(reflecting: session).contains("super-secret-session-value"))
        XCTAssertTrue(String(describing: session).contains("user:alice"))
        XCTAssertTrue(String(describing: session).contains("<redacted>"))

        let identity = ClientIdentity.trusted(session)
        XCTAssertFalse(String(describing: identity).contains("super-secret-session-value"))
        XCTAssertEqual(identity.mode, .trusted)
        XCTAssertEqual(identity.actor, "user:alice")
        XCTAssertEqual(identity.projects, ["P9"])

        let dev = ClientIdentity.dev(actor: "actor:U7")
        XCTAssertEqual(dev.mode, .dev)
        XCTAssertEqual(dev.actor, "actor:U7")
        XCTAssertEqual(dev.projects, [])
    }

    func testReplacingIdentityKeepsCookieHeaderAndStaysRedacted() {
        let session = TrustedWebSession(
            cookieHeader: "__Host-sinan_sso=keep-me",
            identity: IdentityInfo(mode: "trusted-header", actor: "user:old", authenticated: true, projects: [])
        )
        let updated = session.replacingIdentity(
            IdentityInfo(
                mode: "trusted-header",
                actor: "user:new",
                authenticated: true,
                projects: ["P9", "P10"]
            )
        )
        XCTAssertEqual(updated.cookieHeader, "__Host-sinan_sso=keep-me")
        XCTAssertEqual(updated.actor, "user:new")
        XCTAssertEqual(updated.projects, ["P9", "P10"])
        XCTAssertFalse(String(describing: updated).contains("keep-me"))
        XCTAssertTrue(String(describing: updated).contains("user:new"))
    }
}
