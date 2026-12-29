import Foundation
import XCTest
@testable import NodeConsoleCore

/// Regression tests for removing the implicit Codex default: a harness must be
/// chosen explicitly, configuration without one fails closed, and runner
/// commands are built only from an explicitly resolved harness.
final class HarnessSelectionTests: NodeConsoleTestCase {
    private func makeDefaults() -> (UserDefaults, String) {
        let suite = "com.agentconsistency.nodeconsole.harness-tests.\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suite)!
        defaults.removePersistentDomain(forName: suite)
        addTeardownBlock {
            UserDefaults(suiteName: suite)?.removePersistentDomain(forName: suite)
        }
        return (defaults, suite)
    }

    func testDefaultConfigurationHasNoHarnessAndNoProbePlan() {
        XCTAssertNil(NodeConsoleConfiguration.default.harness)
        XCTAssertNil(NodeConsoleConfiguration().harness)
        XCTAssertNil(CoordinatorProbePlan.make(configuration: .default))
        XCTAssertNil(CoordinatorProbePlan.expectation(for: .default))
    }

    func testMissingHarnessFailsValidationClearlyAndProducesNoRunnerConfiguration() {
        let fixture = makeRepoFixture()
        var raw = makeRawConfiguration(for: fixture)
        raw.harness = nil
        let resolution = makeResolver(for: fixture).resolve(raw)

        XCTAssertNil(resolution.configuration, "no resolved runner configuration without an explicit harness")
        XCTAssertFalse(resolution.isValid)
        let harnessIssues = resolution.issues.filter { $0.field == .harness }
        XCTAssertEqual(harnessIssues.count, 1, "issues: \(resolution.issues)")
        XCTAssertTrue(harnessIssues[0].message.contains("Select a harness (Codex or Claude)"))
        XCTAssertTrue(harnessIssues[0].message.contains("No default harness is applied"))
        XCTAssertNil(CoordinatorProbePlan.make(configuration: raw))
    }

    func testExplicitCodexAndClaudeResolveAndBuildRunnerCommands() throws {
        let fixture = makeRepoFixture()
        for harness in Harness.allCases {
            var raw = makeRawConfiguration(for: fixture)
            raw.harness = harness
            let resolution = makeResolver(for: fixture).resolve(raw)
            XCTAssertTrue(resolution.isValid, "issues: \(resolution.issues)")
            let resolved = try XCTUnwrap(resolution.configuration)
            XCTAssertEqual(resolved.harness, harness)

            let builder = RunnerCommandBuilder(
                uvExecutable: fixture.uv,
                baseEnvironment: fixture.environment,
                homeDirectory: fixture.home.path
            )
            let command = try builder.build(configuration: resolved, token: nil)
            let index = try XCTUnwrap(command.arguments.firstIndex(of: "--harness"))
            XCTAssertEqual(command.arguments[index + 1], harness.rawValue)
        }
    }

    func testPersistedSettingsKeepExplicitHarnessAndLeaveMissingHarnessNil() {
        let (defaults, _) = makeDefaults()
        let store = UserDefaultsSettingsStore(defaults: defaults, key: "harness-settings")

        var explicit = NodeConsoleConfiguration.default
        explicit.harness = .claude
        store.save(explicit)
        XCTAssertEqual(store.load()?.harness, .claude)

        var unset = NodeConsoleConfiguration.default
        unset.harness = nil
        store.save(unset)
        XCTAssertNil(store.load()?.harness, "an unset harness must not be restored as Codex")
    }
}
