import Foundation
import XCTest
@testable import NodeConsoleCore

/// Display/branding assertions for the Sinan rename. Technical identifiers
/// (bundle ids, executable names, settings/Keychain keys, `.agentconsistency`
/// paths, `AC_*`/`NODECONSOLE_*` variables) stay unchanged.
final class DisplayBrandingTests: NodeConsoleTestCase {
    func testUserFacingDisplayStringsUseSinan() {
        XCTAssertEqual(NodeConsoleDisplay.appName, "Sinan Node Console")
        XCTAssertEqual(NodeConsoleDisplay.appDescription, "Sinan managed-node console (internal pilot build)")
        XCTAssertEqual(NodeConsoleDisplay.checkoutLabel, "Sinan checkout")
        XCTAssertEqual(NodeConsoleDisplay.tokenLabel, "Sinan Node Token")
        XCTAssertEqual(KeychainTokenStore.defaultLabel, "Sinan Node Token")
    }

    func testTechnicalIdentifiersRemainUnchanged() {
        XCTAssertEqual(KeychainTokenStore.defaultService, "com.agentconsistency.nodeconsole")
        XCTAssertEqual(KeychainTokenStore.defaultAccount, "node-token")
        XCTAssertEqual(UserDefaultsSettingsStore.defaultKey, "com.agentconsistency.nodeconsole.settings.v1")
        XCTAssertEqual(NodeConsoleConfiguration.default.workspaceRoot, ".agentconsistency/workspaces")
        XCTAssertEqual(NodeConsoleConfiguration.default.nodeStorePath, ".agentconsistency/node.sqlite3")
    }

    func testRepositoryValidationUsesSinanCheckoutWording() {
        let fixture = makeRepoFixture()
        let notRepo = makeTempDirectory(prefix: "nodeconsole-not-sinan")
        var raw = makeRawConfiguration(for: fixture)
        raw.repositoryRoot = notRepo.path
        let invalid = makeResolver(for: fixture).resolve(raw)
        XCTAssertNil(invalid.configuration)
        XCTAssertTrue(
            invalid.issues.contains {
                $0.field == .repositoryRoot
                    && $0.message.contains("Sinan checkout")
                    && $0.message.contains("pyproject.toml")
            },
            "issues: \(invalid.issues)"
        )

        let empty = makeTempDirectory(prefix: "nodeconsole-empty-sinan")
        var missing = makeRawConfiguration(for: fixture)
        missing.repositoryRoot = ""
        let resolver = ConfigurationResolver(
            environment: ["HOME": fixture.home.path, "PATH": "/usr/bin:/bin"],
            currentDirectory: empty,
            executableURL: nil
        )
        let unresolved = resolver.resolve(missing)
        XCTAssertNil(unresolved.configuration)
        XCTAssertTrue(
            unresolved.issues.contains {
                $0.field == .repositoryRoot
                    && $0.message.contains("Set it to the Sinan checkout.")
            },
            "issues: \(unresolved.issues)"
        )
    }
}
