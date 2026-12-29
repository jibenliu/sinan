import Foundation
import XCTest
@testable import NodeClientCore

final class BaseURLTests: XCTestCase {
    func testParsesAndNormalizesOrigin() throws {
        let base = try BaseURL.parse("  http://127.0.0.1:8081/  ")
        XCTAssertEqual(base.absoluteString, "http://127.0.0.1:8081")
        XCTAssertEqual(base.host, "127.0.0.1")
        XCTAssertEqual(base.port, 8081)
        XCTAssertTrue(base.isLoopback)
        XCTAssertFalse(base.isSecure)
        XCTAssertEqual(base.loginURL(path: "/identity").absoluteString, "http://127.0.0.1:8081/identity")
        XCTAssertEqual(base.apiURL(path: "/v1/health").absoluteString, "http://127.0.0.1:8081/api/v1/health")
        XCTAssertEqual(
            base.apiURL(
                path: "/v1/tasks",
                query: [URLQueryItem(name: "projectId", value: "P 9"), URLQueryItem(name: "limit", value: "50")]
            ).absoluteString,
            "http://127.0.0.1:8081/api/v1/tasks?projectId=P%209&limit=50"
        )
    }

    func testHTTPSAndLoopbackVariants() throws {
        let secure = try BaseURL.parse("https://Sinan.Example.com/")
        XCTAssertEqual(secure.absoluteString, "https://sinan.example.com")
        XCTAssertTrue(secure.isSecure)
        XCTAssertFalse(secure.isLoopback)
        XCTAssertTrue(try BaseURL.parse("http://localhost:8081").isLoopback)
        XCTAssertTrue(try BaseURL.parse("http://[::1]:8081").isLoopback)
        XCTAssertFalse(try BaseURL.parse("http://192.168.1.20:8081").isLoopback)
    }

    func testRejectsPathPrefixQueryCredentialsAndBadSchemes() {
        XCTAssertThrowsError(try BaseURL.parse("http://127.0.0.1:8081/app")) { error in
            XCTAssertEqual(error as? BaseURLError, .pathNotAllowed)
        }
        XCTAssertThrowsError(try BaseURL.parse("http://127.0.0.1:8081?x=1")) { error in
            XCTAssertEqual(error as? BaseURLError, .queryOrFragmentNotAllowed)
        }
        XCTAssertThrowsError(try BaseURL.parse("http://user:pass@127.0.0.1:8081")) { error in
            XCTAssertEqual(error as? BaseURLError, .credentialsNotAllowed)
        }
        XCTAssertThrowsError(try BaseURL.parse("ftp://example.com")) { error in
            XCTAssertEqual(error as? BaseURLError, .unsupportedScheme("ftp"))
        }
        XCTAssertThrowsError(try BaseURL.parse("")) { error in
            XCTAssertEqual(error as? BaseURLError, .empty)
        }
        XCTAssertThrowsError(try BaseURL.parse("http://exa mple.com")) { error in
            XCTAssertEqual(error as? BaseURLError, .containsWhitespace)
        }
    }

    func testEncodesPathSegmentsLikePythonQuote() {
        XCTAssertEqual(BaseURL.encodePathSegment("approval-1"), "approval-1")
        XCTAssertEqual(BaseURL.encodePathSegment("a/b c"), "a%2Fb%20c")
        XCTAssertEqual(BaseURL.encodePathSegment("任务"), "%E4%BB%BB%E5%8A%A1")
    }
}

final class ClientConfigurationResolverTests: XCTestCase {
    private let resolver = ClientConfigurationResolver()

    func testDefaultDevConfigurationIsValid() throws {
        let resolution = resolver.resolve(.default)
        XCTAssertTrue(resolution.isValid, "issues: \(resolution.issues)")
        let config = try XCTUnwrap(resolution.configuration)
        XCTAssertEqual(config.baseURL.absoluteString, "http://127.0.0.1:8081")
        XCTAssertEqual(config.identityMode, .dev)
        XCTAssertEqual(config.devActor, "actor:U7")
        XCTAssertEqual(config.projectID, "P9")
        XCTAssertEqual(config.refreshSeconds, 3)
        XCTAssertEqual(config.loginPath, "/identity")
        XCTAssertEqual(config.identityURL.absoluteString, "http://127.0.0.1:8081/identity")
        XCTAssertTrue(config.autoRefreshEnabled)
    }

    func testTrustedConfigurationRequiresHTTPSOrLoopback() {
        var raw = ClientConfiguration.default
        raw.identityMode = .trusted
        raw.baseURL = "http://sinan.example.com"
        let insecure = resolver.resolve(raw)
        XCTAssertNil(insecure.configuration)
        XCTAssertTrue(insecure.issues.contains { $0.field == .baseURL && $0.message.contains("https") })

        raw.baseURL = "https://sinan.example.com"
        let secure = resolver.resolve(raw)
        XCTAssertTrue(secure.isValid, "issues: \(secure.issues)")
        XCTAssertNil(secure.configuration?.devActor)

        raw.baseURL = "http://127.0.0.1:8443"
        let loopback = resolver.resolve(raw)
        XCTAssertTrue(loopback.isValid, "loopback http is allowed for local edge testing: \(loopback.issues)")
    }

    func testDevActorIsIgnoredInTrustedModeAndRequiredInDevMode() {
        var raw = ClientConfiguration.default
        raw.devActor = ""
        let dev = resolver.resolve(raw)
        XCTAssertNil(dev.configuration)
        XCTAssertTrue(dev.issues.contains { $0.field == .devActor })

        raw.identityMode = .trusted
        raw.baseURL = "https://sinan.example.com"
        let trusted = resolver.resolve(raw)
        XCTAssertTrue(trusted.isValid, "issues: \(trusted.issues)")
        XCTAssertNil(trusted.configuration?.devActor)
    }

    func testCollectsMultipleIssues() {
        var raw = ClientConfiguration.default
        raw.baseURL = "ftp://bad"
        raw.projectID = "  "
        raw.refreshSeconds = 61
        raw.loginPath = "identity"
        raw.devActor = "actor:U7\nX"
        let resolution = resolver.resolve(raw)
        XCTAssertNil(resolution.configuration)
        let fields = Set(resolution.issues.map(\.field))
        XCTAssertTrue(fields.isSuperset(of: [.baseURL, .projectID, .refreshSeconds, .loginPath, .devActor]), "fields: \(fields)")
    }

    func testRefreshBoundsAndLoginPathValidation() {
        var raw = ClientConfiguration.default
        raw.refreshSeconds = 0
        XCTAssertTrue(resolver.resolve(raw).isValid)
        raw.refreshSeconds = 60
        XCTAssertTrue(resolver.resolve(raw).isValid)
        raw.refreshSeconds = -1
        XCTAssertFalse(resolver.resolve(raw).isValid)
        raw.refreshSeconds = 61
        XCTAssertFalse(resolver.resolve(raw).isValid)

        raw = ClientConfiguration.default
        raw.loginPath = ""
        XCTAssertFalse(resolver.resolve(raw).isValid)
        raw.loginPath = "/oauth2/sign_in"
        XCTAssertTrue(resolver.resolve(raw).isValid)
    }

    func testTrimsIdentifiers() throws {
        var raw = ClientConfiguration.default
        raw.devActor = " actor:U9 "
        raw.projectID = " P10 "
        let resolution = resolver.resolve(raw)
        XCTAssertTrue(resolution.isValid)
        XCTAssertEqual(resolution.configuration?.devActor, "actor:U9")
        XCTAssertEqual(resolution.configuration?.projectID, "P10")
    }
}

final class ClientSettingsStoreTests: NodeClientTestCase {
    func testRoundTripPersistsOnlyNonSecretConfiguration() {
        let (defaults, _) = makeIsolatedDefaults()
        let store = UserDefaultsClientSettingsStore(defaults: defaults, key: "settings")
        XCTAssertNil(store.load())

        var configuration = ClientConfiguration.default
        configuration.baseURL = "https://sinan.example.com"
        configuration.identityMode = .trusted
        configuration.projectID = "P10"
        configuration.refreshSeconds = 10
        configuration.loginPath = "/identity"
        store.save(configuration)
        XCTAssertEqual(store.load(), configuration)

        let json = String(data: defaults.data(forKey: "settings") ?? Data(), encoding: .utf8) ?? ""
        XCTAssertFalse(json.contains("cookie"))
        XCTAssertFalse(json.contains("session"))
        XCTAssertFalse(json.contains("token"))
        XCTAssertTrue(json.contains("\"identityMode\""))
    }

    func testCorruptOrFutureSettingsFallBackToNil() {
        let (defaults, _) = makeIsolatedDefaults()
        let store = UserDefaultsClientSettingsStore(defaults: defaults, key: "settings")
        defaults.set(Data("not-json".utf8), forKey: "settings")
        XCTAssertNil(store.load())

        let future = PersistedClientSettings(configuration: .default, schemaVersion: 99)
        defaults.set(try! JSONEncoder().encode(future), forKey: "settings")
        XCTAssertNil(store.load())
    }

    func testResetClearsSettings() {
        let (defaults, _) = makeIsolatedDefaults()
        let store = UserDefaultsClientSettingsStore(defaults: defaults, key: "settings")
        store.save(.default)
        XCTAssertNotNil(store.load())
        store.reset()
        XCTAssertNil(store.load())
    }

    func testClientTaskIDFormatAndUniqueness() {
        let ids = (0..<20).map { _ in ClientTaskID.make() }
        let regex = try! NSRegularExpression(pattern: "^ios-task-[0-9a-f]{8}-[0-9a-f]{8}$")
        for id in ids {
            let range = NSRange(id.startIndex..<id.endIndex, in: id)
            XCTAssertEqual(regex.numberOfMatches(in: id, range: range), 1, "unexpected id \(id)")
        }
        XCTAssertEqual(Set(ids).count, ids.count)
        XCTAssertTrue(ClientTaskID.make(prefix: "cli").hasPrefix("cli-task-"))
    }
}
