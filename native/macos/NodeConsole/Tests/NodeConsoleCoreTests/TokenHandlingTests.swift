import Foundation
import XCTest
@testable import NodeConsoleCore

final class NodeTokenTests: XCTestCase {
    private let secret = "node-token-secret-123456"

    func testValidatesAndTrimsWithoutExposingValue() throws {
        let token = try NodeToken(validating: "  \(secret) \n")
        token.withRawValue { raw in
            XCTAssertEqual(raw, secret)
        }
        XCTAssertEqual(String(describing: token), "NodeToken(<redacted>)")
        XCTAssertEqual(String(reflecting: token), "NodeToken(<redacted>)")
        XCTAssertFalse(String(describing: token).contains(secret))
        XCTAssertFalse(String(reflecting: token).contains(secret))
        XCTAssertFalse("\(token)".contains(secret))
    }

    func testRejectsEmptyAndControlCharacters() {
        XCTAssertThrowsError(try NodeToken(validating: "")) { error in
            XCTAssertEqual(error as? NodeTokenError, .empty)
        }
        XCTAssertThrowsError(try NodeToken(validating: "   \n\t ")) { error in
            XCTAssertEqual(error as? NodeTokenError, .empty)
        }
        for raw in ["a\nb", "a\rb", "a\tb", "abc\u{0}def", "abc\u{7F}"] {
            XCTAssertThrowsError(try NodeToken(validating: raw), "expected rejection for \(raw.debugDescription)") { error in
                XCTAssertEqual(error as? NodeTokenError, .containsControlCharacters)
            }
        }
    }

    func testRedactsEveryOccurrence() throws {
        let token = try NodeToken(validating: secret)
        let text = "token=\(secret) twice=\(secret) end"
        let redacted = token.redacting(text)
        XCTAssertEqual(redacted, "token=*** twice=*** end")
        XCTAssertFalse(redacted.contains(secret))
        XCTAssertEqual(token.redacting("no secret here"), "no secret here")
    }
}

final class TokenResolverTests: XCTestCase {
    private let secret = "synthetic-node-token-abcdef"
    private let keychainSecret = "keychain-token-abcdef"

    private func resolver(env: String? = nil) -> TokenResolver {
        var environment: [String: String] = [:]
        if let env {
            environment["AC_NODE_TOKEN"] = env
        }
        return TokenResolver(environment: environment)
    }

    func testEnvironmentSource() {
        let resolution = resolver(env: "  \(secret) ").resolve(source: .environment, sessionToken: "", keychainToken: nil)
        XCTAssertEqual(resolution.origin, .environment)
        XCTAssertEqual(resolution.issues, [])
        XCTAssertEqual(resolution.token?.withRawValue { $0 }, secret)
        XCTAssertTrue(resolution.environmentTokenPresent)
        XCTAssertTrue(resolution.summary.contains("AC_NODE_TOKEN"))
        XCTAssertFalse(resolution.summary.contains(secret))
    }

    func testEnvironmentSourceReportsMissingAndInvalid() {
        let missing = resolver().resolve(source: .environment, sessionToken: "", keychainToken: nil)
        XCTAssertNil(missing.token)
        XCTAssertEqual(missing.issues.count, 1)
        XCTAssertTrue(missing.issues[0].contains("AC_NODE_TOKEN is not set"))

        let invalid = resolver(env: "bad\nvalue").resolve(source: .environment, sessionToken: "", keychainToken: nil)
        XCTAssertNil(invalid.token)
        XCTAssertEqual(invalid.issues.count, 1)
        XCTAssertTrue(invalid.issues[0].contains("invalid"))
        XCTAssertFalse(invalid.issues[0].contains("bad\nvalue"))
    }

    func testKeychainSource() {
        let resolution = resolver(env: secret).resolve(
            source: .keychain,
            sessionToken: "",
            keychainToken: keychainSecret
        )
        XCTAssertEqual(resolution.origin, .keychain)
        XCTAssertEqual(resolution.token?.withRawValue { $0 }, keychainSecret)
        XCTAssertTrue(resolution.keychainTokenPresent)
        XCTAssertTrue(resolution.summary.contains("Keychain"))
    }

    func testKeychainSourceReportsMissingReadErrorAndInvalid() {
        let missing = resolver().resolve(source: .keychain, sessionToken: secret, keychainToken: nil)
        XCTAssertNil(missing.token)
        XCTAssertEqual(missing.origin, .none)
        XCTAssertTrue(missing.issues[0].contains("No node token is stored in the Keychain"))

        let readError = resolver().resolve(
            source: .keychain,
            sessionToken: "",
            keychainToken: nil,
            keychainReadError: "Keychain error -25308: User interaction is not allowed."
        )
        XCTAssertNil(readError.token)
        XCTAssertTrue(readError.issues[0].contains("could not be read"))

        let invalid = resolver().resolve(source: .keychain, sessionToken: "", keychainToken: "bad\ntoken")
        XCTAssertNil(invalid.token)
        XCTAssertTrue(invalid.issues[0].contains("Keychain token is invalid"))
    }

    func testSessionSource() {
        let resolution = resolver().resolve(source: .session, sessionToken: " \(secret) ", keychainToken: keychainSecret)
        XCTAssertEqual(resolution.origin, .session)
        XCTAssertEqual(resolution.token?.withRawValue { $0 }, secret)
        XCTAssertTrue(resolution.summary.contains("secure field"))
        XCTAssertFalse(resolution.summary.contains(secret))

        let empty = resolver().resolve(source: .session, sessionToken: "  ", keychainToken: nil)
        XCTAssertNil(empty.token)
        XCTAssertTrue(empty.issues[0].contains("Enter a node token"))

        let invalid = resolver().resolve(source: .session, sessionToken: "a\rb", keychainToken: nil)
        XCTAssertNil(invalid.token)
        XCTAssertTrue(invalid.issues[0].contains("secure field is invalid"))
    }

    func testNoneSourceIgnoresAvailableTokens() {
        let resolution = resolver(env: secret).resolve(source: .none, sessionToken: secret, keychainToken: keychainSecret)
        XCTAssertNil(resolution.token)
        XCTAssertEqual(resolution.origin, .none)
        XCTAssertEqual(resolution.issues, [])
        XCTAssertTrue(resolution.summary.contains("token-less"))
        XCTAssertFalse(resolution.summary.contains(secret))
    }

    func testAutomaticPrecedenceEnvironmentThenKeychainThenSessionThenNone() {
        let env = resolver(env: secret).resolve(source: .automatic, sessionToken: "session-token-xyz", keychainToken: keychainSecret)
        XCTAssertEqual(env.origin, .environment)
        XCTAssertEqual(env.token?.withRawValue { $0 }, secret)

        let keychain = resolver().resolve(source: .automatic, sessionToken: "session-token-xyz", keychainToken: keychainSecret)
        XCTAssertEqual(keychain.origin, .keychain)
        XCTAssertEqual(keychain.token?.withRawValue { $0 }, keychainSecret)

        let session = resolver().resolve(source: .automatic, sessionToken: "session-token-xyz", keychainToken: nil)
        XCTAssertEqual(session.origin, .session)
        XCTAssertEqual(session.token?.withRawValue { $0 }, "session-token-xyz")

        let none = resolver(env: "   ").resolve(source: .automatic, sessionToken: "  ", keychainToken: nil)
        XCTAssertNil(none.token)
        XCTAssertEqual(none.origin, .none)
        XCTAssertEqual(none.issues, [])
        XCTAssertFalse(none.summary.contains("AC_NODE_TOKEN"))
        XCTAssertTrue(none.summary.contains("token-less"))
    }

    func testAutomaticFailsClosedForInvalidOrUnreadableHigherPrecedenceSources() {
        let invalidEnv = resolver(env: "line1\nline2").resolve(
            source: .automatic,
            sessionToken: "session-token-xyz",
            keychainToken: keychainSecret
        )
        XCTAssertNil(invalidEnv.token)
        XCTAssertEqual(invalidEnv.issues.count, 1)
        XCTAssertTrue(invalidEnv.issues[0].contains("AC_NODE_TOKEN is invalid"))

        let unreadableKeychain = resolver().resolve(
            source: .automatic,
            sessionToken: "session-token-xyz",
            keychainToken: nil,
            keychainReadError: "Keychain access denied"
        )
        XCTAssertNil(unreadableKeychain.token)
        XCTAssertEqual(unreadableKeychain.issues.count, 1)
        XCTAssertTrue(unreadableKeychain.issues[0].contains("could not be read"))

        let invalidSession = resolver().resolve(source: .automatic, sessionToken: "bad\ntoken", keychainToken: nil)
        XCTAssertNil(invalidSession.token)
        XCTAssertTrue(invalidSession.issues[0].contains("secure field is invalid"))
    }
}

final class TokenStoreTests: XCTestCase {
    func testInMemoryTokenStoreCRUD() throws {
        let store = InMemoryTokenStore()
        XCTAssertNil(try store.readToken())
        try store.saveToken("first")
        XCTAssertEqual(try store.readToken(), "first")
        try store.saveToken("second")
        XCTAssertEqual(try store.readToken(), "second")
        try store.deleteToken()
        XCTAssertNil(try store.readToken())
        try store.deleteToken()
        XCTAssertNil(try store.readToken())
    }

    /// Opt-in integration test for the real login Keychain. Disabled by
    /// default so `swift test` never prompts macOS for Keychain access.
    func testKeychainTokenStoreRoundTripOptIn() throws {
        guard ProcessInfo.processInfo.environment["NODECONSOLE_RUN_KEYCHAIN_TESTS"] == "1" else {
            throw XCTSkip("Set NODECONSOLE_RUN_KEYCHAIN_TESTS=1 to exercise the login Keychain")
        }
        let store = KeychainTokenStore(
            service: "com.agentconsistency.nodeconsole.tests.\(UUID().uuidString)",
            account: "node-token"
        )
        defer { try? store.deleteToken() }
        XCTAssertNil(try store.readToken())
        try store.saveToken("first-keychain-value")
        XCTAssertEqual(try store.readToken(), "first-keychain-value")
        try store.saveToken("second-keychain-value")
        XCTAssertEqual(try store.readToken(), "second-keychain-value")
        try store.deleteToken()
        XCTAssertNil(try store.readToken())
    }
}

final class PersistedSettingsTests: NodeConsoleTestCase {
    private func makeDefaults() -> (UserDefaults, String) {
        let suite = "com.agentconsistency.nodeconsole.tests.\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suite)!
        defaults.removePersistentDomain(forName: suite)
        addTeardownBlock {
            UserDefaults(suiteName: suite)?.removePersistentDomain(forName: suite)
        }
        return (defaults, suite)
    }

    func testRoundTripPersistsOnlyNonSecretConfiguration() {
        let (defaults, _) = makeDefaults()
        let store = UserDefaultsSettingsStore(defaults: defaults, key: "settings")

        XCTAssertNil(store.load())

        var configuration = NodeConsoleConfiguration.default
        configuration.coordinatorURL = "https://coordinator.example.com"
        configuration.webClientURL = "https://app.example.com"
        configuration.nodeID = "N7"
        configuration.projectID = "P4"
        configuration.capabilityRef = "K9"
        configuration.sourceRepository = "/srv/source"
        configuration.assertionPacks = ["/srv/a.json", "/srv/b.json"]
        configuration.harness = .claude
        configuration.pollSeconds = 7
        configuration.tokenSource = .keychain
        store.save(configuration)

        XCTAssertEqual(store.load(), configuration)

        let raw = defaults.data(forKey: "settings") ?? Data()
        let json = String(data: raw, encoding: .utf8) ?? ""
        XCTAssertFalse(json.contains("\"nodeToken\""))
        XCTAssertFalse(json.contains("\"token\""))
        XCTAssertTrue(json.contains("\"tokenSource\""))
        XCTAssertFalse(json.contains("secret-token-value"))
    }

    func testSessionTokenSourceIsDowngradedToAutomaticWhenPersisted() {
        let (defaults, _) = makeDefaults()
        let store = UserDefaultsSettingsStore(defaults: defaults, key: "settings")
        var configuration = NodeConsoleConfiguration.default
        configuration.tokenSource = .session
        configuration.nodeID = "N5"
        store.save(configuration)

        let loaded = store.load()
        XCTAssertEqual(loaded?.tokenSource, .automatic)
        XCTAssertEqual(loaded?.nodeID, "N5")
        XCTAssertEqual(PersistedSettings.sanitizedForPersistence(configuration).tokenSource, .automatic)
        XCTAssertEqual(configuration.tokenSource, .session, "sanitization must not mutate the caller's value")
    }

    func testAllNonSessionTokenSourcesRoundTrip() {
        let (defaults, _) = makeDefaults()
        let store = UserDefaultsSettingsStore(defaults: defaults, key: "settings")
        for source in [TokenSource.automatic, .environment, .keychain, .none] {
            var configuration = NodeConsoleConfiguration.default
            configuration.tokenSource = source
            store.save(configuration)
            XCTAssertEqual(store.load()?.tokenSource, source)
        }
    }

    func testCorruptOrUnknownSchemaFallsBackToNil() {
        let (defaults, _) = makeDefaults()
        let store = UserDefaultsSettingsStore(defaults: defaults, key: "settings")
        defaults.set(Data("not json".utf8), forKey: "settings")
        XCTAssertNil(store.load())

        let future = PersistedSettings(configuration: .default, schemaVersion: 99)
        defaults.set(try! JSONEncoder().encode(future), forKey: "settings")
        XCTAssertNil(store.load())
    }

    func testResetClearsPersistedSettings() {
        let (defaults, _) = makeDefaults()
        let store = UserDefaultsSettingsStore(defaults: defaults, key: "settings")
        store.save(.default)
        XCTAssertNotNil(store.load())
        store.reset()
        XCTAssertNil(store.load())
    }
}
