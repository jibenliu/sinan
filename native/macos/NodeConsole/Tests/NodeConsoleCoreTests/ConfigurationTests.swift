import Foundation
import XCTest
@testable import NodeConsoleCore

final class HTTPBaseURLTests: XCTestCase {
    func testParsesAndNormalizesLoopbackCoordinator() throws {
        let base = try HTTPBaseURL.parse("  http://127.0.0.1:8080/  ")
        XCTAssertEqual(base.absoluteString, "http://127.0.0.1:8080")
        XCTAssertEqual(base.host, "127.0.0.1")
        XCTAssertEqual(base.port, 8080)
        XCTAssertTrue(base.isLoopback)
        XCTAssertEqual(base.healthURL.absoluteString, "http://127.0.0.1:8080/v1/health")
        XCTAssertEqual(base.nodeDirectoryURL(projectID: "P9").absoluteString, "http://127.0.0.1:8080/v1/projects/P9/nodes")
    }

    func testLoopbackVariants() throws {
        XCTAssertTrue(try HTTPBaseURL.parse("http://localhost:8081").isLoopback)
        XCTAssertTrue(try HTTPBaseURL.parse("http://127.1.2.3:8080").isLoopback)
        XCTAssertTrue(try HTTPBaseURL.parse("http://[::1]:8080").isLoopback)
        XCTAssertFalse(try HTTPBaseURL.parse("http://128.0.0.1:8080").isLoopback)
        XCTAssertFalse(try HTTPBaseURL.parse("http://localhost.example.com:8080").isLoopback)
        XCTAssertFalse(try HTTPBaseURL.parse("http://127.0.0.256:8080").isLoopback)
    }

    func testBasePathIsPreservedForEndpoints() throws {
        let base = try HTTPBaseURL.parse("https://coordinator.example.com/api/")
        XCTAssertEqual(base.absoluteString, "https://coordinator.example.com/api")
        XCTAssertEqual(base.healthURL.absoluteString, "https://coordinator.example.com/api/v1/health")
        XCTAssertEqual(base.nodeDirectoryURL(projectID: "P9").absoluteString, "https://coordinator.example.com/api/v1/projects/P9/nodes")
    }

    func testProjectIDIsPercentEncodedAsASinglePathSegment() throws {
        let base = try HTTPBaseURL.parse("http://127.0.0.1:8080")
        XCTAssertEqual(
            base.nodeDirectoryURL(projectID: "P 9/x").absoluteString,
            "http://127.0.0.1:8080/v1/projects/P%209%2Fx/nodes"
        )
        XCTAssertEqual(
            base.nodeDirectoryURL(projectID: "项目").absoluteString,
            "http://127.0.0.1:8080/v1/projects/%E9%A1%B9%E7%9B%AE/nodes"
        )
    }

    func testRejectsInvalidAndUnsafeURLs() {
        let cases: [(String, HTTPBaseURLError?)] = [
            ("", .empty),
            ("   ", .empty),
            ("ftp://example.com", .unsupportedScheme("ftp")),
            ("example.com:8080", .unsupportedScheme("example.com")),
            ("http://", .missingHost),
            ("http://user:secret@127.0.0.1:8080", .credentialsNotAllowed),
            ("http://127.0.0.1:8080?x=1", .queryOrFragmentNotAllowed),
            ("http://127.0.0.1:8080#frag", .queryOrFragmentNotAllowed),
            ("http://127.0.0.1:0", .invalidPort),
            ("http://exa mple.com:8080", .containsWhitespace),
            ("http://127.0.0.1:8080\n", nil), // trailing newline is trimmed
        ]
        for (raw, expected) in cases {
            do {
                _ = try HTTPBaseURL.parse(raw)
                if expected != nil {
                    XCTFail("Expected \(raw.debugDescription) to be rejected")
                }
            } catch let error as HTTPBaseURLError {
                if let expected {
                    XCTAssertEqual(error, expected, "Unexpected error for \(raw.debugDescription)")
                }
                XCTAssertFalse((error.errorDescription ?? "").isEmpty)
            } catch {
                XCTFail("Unexpected error type for \(raw.debugDescription): \(error)")
            }
        }
        // A hostname with a port parses as a URL scheme, not as missing http.
        XCTAssertThrowsError(try HTTPBaseURL.parse("https://"))
        XCTAssertThrowsError(try HTTPBaseURL.parse("not a url"))
    }
}

final class RepositoryLocatorTests: NodeConsoleTestCase {
    func testLocatesCheckoutFromNestedWorkingDirectory() {
        let fixture = makeRepoFixture()
        let nested = fixture.root.appendingPathComponent("native/macos/NodeConsole/Sources")
        try! FileManager.default.createDirectory(at: nested, withIntermediateDirectories: true)
        let locator = RepositoryLocator(
            environment: fixture.environment,
            currentDirectory: nested,
            executableURL: nil
        )
        XCTAssertEqual(locator.locate()?.path, fixture.root.path)
    }

    func testLocatesCheckoutFromExecutableInsideBundle() {
        let fixture = makeRepoFixture()
        let executable = fixture.root.appendingPathComponent("native/macos/NodeConsole/dist/NodeConsole.app/Contents/MacOS/NodeConsole")
        try! FileManager.default.createDirectory(at: executable.deletingLastPathComponent(), withIntermediateDirectories: true)
        try! Data().write(to: executable)
        let outside = makeTempDirectory(prefix: "nodeconsole-outside")
        let locator = RepositoryLocator(
            environment: ["HOME": fixture.home.path, "PATH": "/usr/bin:/bin"],
            currentDirectory: outside,
            executableURL: executable
        )
        XCTAssertEqual(locator.locate()?.path, fixture.root.path)
    }

    func testRepositoryRootOverrideWinsWhenValid() {
        let fixture = makeRepoFixture()
        let other = makeRepoFixture()
        let locator = RepositoryLocator(
            environment: ["AC_REPO_ROOT": other.root.path],
            currentDirectory: fixture.root,
            executableURL: nil
        )
        XCTAssertEqual(locator.locate()?.path, other.root.path)
    }

    func testInvalidOverrideFallsBackToWorkingDirectory() {
        let fixture = makeRepoFixture()
        let missing = fixture.base.appendingPathComponent("does-not-exist")
        let locator = RepositoryLocator(
            environment: ["AC_REPO_ROOT": missing.path],
            currentDirectory: fixture.root,
            executableURL: nil
        )
        XCTAssertEqual(locator.locate()?.path, fixture.root.path)
    }

    func testMissingMarkersAreNotARepository() {
        let fixture = makeRepoFixture()
        let empty = makeTempDirectory(prefix: "nodeconsole-empty")
        XCTAssertFalse(RepositoryLocator.isRepositoryRoot(empty))
        try! FileManager.default.removeItem(at: fixture.root.appendingPathComponent("node/runner/__init__.py"))
        XCTAssertFalse(RepositoryLocator.isRepositoryRoot(fixture.root))
        let locator = RepositoryLocator(
            environment: ["HOME": fixture.home.path, "PATH": "/usr/bin:/bin"],
            currentDirectory: empty,
            executableURL: nil
        )
        XCTAssertNil(locator.locate())
    }
}

final class ExecutableResolverTests: NodeConsoleTestCase {
    func testUsesExplicitExecutableWhenValid() {
        let fixture = makeRepoFixture()
        let resolver = ExecutableResolver(environment: fixture.environment, homeDirectory: fixture.home.path)
        XCTAssertEqual(resolver.resolveUV(explicit: fixture.uv.path)?.path, fixture.uv.path)
        XCTAssertEqual(resolver.resolveUV(explicit: "~/.local/bin/uv")?.path, fixture.uv.path)
    }

    func testRejectsExplicitExecutableThatIsMissingOrNotExecutable() {
        let fixture = makeRepoFixture()
        let resolver = ExecutableResolver(environment: fixture.environment, homeDirectory: fixture.home.path)
        let plain = fixture.base.appendingPathComponent("plain-uv")
        try! "#!/bin/sh\nexit 0\n".write(to: plain, atomically: true, encoding: .utf8)
        XCTAssertNil(resolver.resolveUV(explicit: plain.path))
        XCTAssertNil(resolver.resolveUV(explicit: fixture.base.appendingPathComponent("missing").path))
    }

    func testFindsStandardInstallLocationWhenPathIsMinimal() {
        let fixture = makeRepoFixture()
        let resolver = ExecutableResolver(
            environment: ["HOME": fixture.home.path, "PATH": "/usr/bin:/bin"],
            homeDirectory: fixture.home.path
        )
        XCTAssertEqual(resolver.resolveUV(explicit: nil)?.path, fixture.uv.path)
    }

    func testPrefersPathOrderOverStandardLocations() {
        let fixture = makeRepoFixture()
        let custom = makeTempDirectory(prefix: "nodeconsole-path")
        let customUV = custom.appendingPathComponent("uv")
        try! "#!/bin/sh\nexit 0\n".write(to: customUV, atomically: true, encoding: .utf8)
        try! FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: customUV.path)
        let resolver = ExecutableResolver(
            environment: ["HOME": fixture.home.path, "PATH": "\(custom.path):/usr/bin:/bin"],
            homeDirectory: fixture.home.path
        )
        XCTAssertEqual(resolver.resolveUV(explicit: nil)?.path, customUV.path)
    }

    func testEnrichedPathPreservesInheritedEntriesAndAddsToolLocations() {
        let home = "/fixtures/operator"
        let enriched = ExecutableResolver.enrichedPATH("/custom/bin:~/tools:/usr/bin:/custom/bin", homeDirectory: home)
        let entries = enriched.split(separator: ":").map(String.init)
        XCTAssertEqual(entries.first, "/custom/bin")
        XCTAssertTrue(entries.contains("/fixtures/operator/tools"))
        XCTAssertTrue(entries.contains("/fixtures/operator/.local/bin"))
        XCTAssertTrue(entries.contains("/opt/homebrew/bin"))
        XCTAssertTrue(entries.contains("/usr/local/bin"))
        XCTAssertTrue(entries.contains("/usr/bin"))
        XCTAssertEqual(entries.filter { $0 == "/custom/bin" }.count, 1, "PATH entries must be deduplicated")
        XCTAssertEqual(ExecutableResolver.enrichedPATH(nil, homeDirectory: home).split(separator: ":").first.map(String.init), "/fixtures/operator/.local/bin")
    }
}

final class ConfigurationResolverTests: NodeConsoleTestCase {
    func testResolvesValidFixtureConfiguration() {
        let fixture = makeRepoFixture()
        var raw = makeRawConfiguration(for: fixture)
        raw.pollSeconds = 5
        let resolution = makeResolver(for: fixture).resolve(raw)
        XCTAssertTrue(resolution.isValid, "issues: \(resolution.issues)")
        let resolved = resolution.configuration
        XCTAssertEqual(resolved?.repositoryRoot.path, fixture.root.path)
        XCTAssertEqual(resolved?.sourceRepository.path, fixture.source.path)
        XCTAssertEqual(resolved?.assertionPacks.map(\.path), [fixture.pack.path])
        XCTAssertEqual(resolved?.workspaceRoot.path, fixture.root.appendingPathComponent(".agentconsistency/workspaces").path)
        XCTAssertEqual(resolved?.nodeStoreLocation, fixture.root.appendingPathComponent(".agentconsistency/node.sqlite3").path)
        XCTAssertEqual(resolved?.uvExecutable.path, fixture.uv.path)
        XCTAssertEqual(resolved?.coordinator.absoluteString, "http://127.0.0.1:8080")
        XCTAssertEqual(resolved?.webClient.absoluteString, "http://127.0.0.1:8081")
        XCTAssertEqual(resolved?.harness, .codex)
        XCTAssertEqual(resolved?.pollSeconds, 5)
        XCTAssertEqual(resolved?.nodeID, "N3")
        XCTAssertEqual(resolved?.projectID, "P9")
        XCTAssertEqual(resolved?.capabilityRef, "K1")
    }

    func testAutoDiscoversRepositoryRootFromWorkingDirectory() {
        let fixture = makeRepoFixture()
        var raw = makeRawConfiguration(for: fixture)
        raw.repositoryRoot = ""
        let resolver = ConfigurationResolver(
            environment: fixture.environment,
            currentDirectory: fixture.root,
            executableURL: fixture.uv
        )
        let resolution = resolver.resolve(raw)
        XCTAssertTrue(resolution.isValid, "issues: \(resolution.issues)")
        XCTAssertEqual(resolution.configuration?.repositoryRoot.path, fixture.root.path)
    }

    func testMultipleAssertionPacksKeepOrderAndDeduplicate() {
        let fixture = makeRepoFixture()
        var raw = makeRawConfiguration(for: fixture)
        raw.assertionPacks = [
            "examples/demo/ac02.json",
            " examples/demo/ac01.json ",
            "examples/demo/ac02.json",
        ]
        let resolution = makeResolver(for: fixture).resolve(raw)
        XCTAssertTrue(resolution.isValid)
        XCTAssertEqual(resolution.configuration?.assertionPacks.map(\.path), [fixture.pack2.path, fixture.pack.path])
    }

    func testMemoryNodeStoreIsAcceptedVerbatim() {
        let fixture = makeRepoFixture()
        var raw = makeRawConfiguration(for: fixture)
        raw.nodeStorePath = " :memory: "
        let resolution = makeResolver(for: fixture).resolve(raw)
        XCTAssertTrue(resolution.isValid, "issues: \(resolution.issues)")
        XCTAssertEqual(resolution.configuration?.nodeStoreLocation, ":memory:")
    }

    func testRelativeExplicitRepositoryRootResolvesAgainstCurrentDirectory() {
        let fixture = makeRepoFixture()
        let sibling = fixture.base.appendingPathComponent("some-workdir", isDirectory: true)
        try! FileManager.default.createDirectory(at: sibling, withIntermediateDirectories: true)
        var raw = makeRawConfiguration(for: fixture)
        raw.repositoryRoot = "../\(fixture.root.lastPathComponent)"
        let resolver = ConfigurationResolver(
            environment: fixture.environment,
            currentDirectory: sibling,
            executableURL: fixture.uv
        )
        let resolution = resolver.resolve(raw)
        XCTAssertTrue(resolution.isValid, "issues: \(resolution.issues)")
        XCTAssertEqual(resolution.configuration?.repositoryRoot.path, fixture.root.path)
    }

    func testRelativeUVIsResolvedAgainstRepositoryRoot() {
        let fixture = makeRepoFixture()
        writeFile("tools/uv", in: fixture.root, contents: "#!/bin/sh\nexit 0\n", executable: true)
        var raw = makeRawConfiguration(for: fixture)
        raw.uvExecutable = "tools/uv"
        let resolver = ConfigurationResolver(
            environment: ["HOME": fixture.home.path, "PATH": "/usr/bin:/bin"],
            currentDirectory: fixture.root,
            executableURL: nil
        )
        let resolution = resolver.resolve(raw)
        XCTAssertTrue(resolution.isValid, "issues: \(resolution.issues)")
        XCTAssertEqual(resolution.configuration?.uvExecutable.path, fixture.root.appendingPathComponent("tools/uv").path)
    }

    func testAggregatesMultipleIssues() {
        let fixture = makeRepoFixture()
        var raw = makeRawConfiguration(for: fixture)
        raw.coordinatorURL = "ftp://bad"
        raw.webClientURL = "http://user:pw@localhost:8081"
        raw.nodeID = "   "
        raw.projectID = "P9\nX"
        raw.sourceRepository = "examples/missing"
        raw.assertionPacks = ["examples/missing.json", ""]
        raw.workspaceRoot = ""
        raw.nodeStorePath = ""
        raw.pollSeconds = 99
        raw.uvExecutable = "tools/nonexistent-uv"
        let resolution = makeResolver(for: fixture).resolve(raw)
        XCTAssertNil(resolution.configuration)
        let fields = Set(resolution.issues.map(\.field))
        XCTAssertTrue(fields.isSuperset(of: [
            .coordinatorURL, .webClientURL, .nodeID, .projectID, .sourceRepository,
            .assertionPacks, .workspaceRoot, .nodeStore, .pollSeconds, .uvExecutable,
        ]), "fields: \(fields)")
    }

    func testEmptyAssertionPackListIsRejected() {
        let fixture = makeRepoFixture()
        var raw = makeRawConfiguration(for: fixture)
        raw.assertionPacks = []
        let resolution = makeResolver(for: fixture).resolve(raw)
        XCTAssertNil(resolution.configuration)
        XCTAssertTrue(resolution.issues.contains { $0.field == .assertionPacks && $0.message.contains("At least one") })
    }

    func testMissingOrDirectoryAssertionPacksAreRejected() {
        let fixture = makeRepoFixture()
        var raw = makeRawConfiguration(for: fixture)
        raw.assertionPacks = ["examples/missing.json", "examples/demo"]
        let resolution = makeResolver(for: fixture).resolve(raw)
        XCTAssertNil(resolution.configuration)
        let packIssues = resolution.issues.filter { $0.field == .assertionPacks }
        XCTAssertEqual(packIssues.count, 2, "issues: \(packIssues)")
        XCTAssertTrue(packIssues.contains { $0.message.contains("missing.json") })
        XCTAssertTrue(packIssues.contains { $0.message.contains("not a file") })
    }

    func testSourceWorkspaceAndStoreTypeChecks() {
        let fixture = makeRepoFixture()
        writeFile("examples/demo/plain-file.txt", in: fixture.root, contents: "x")
        let dirStore = fixture.root.appendingPathComponent("store-dir")
        try! FileManager.default.createDirectory(at: dirStore, withIntermediateDirectories: true)
        var raw = makeRawConfiguration(for: fixture)
        raw.sourceRepository = "examples/demo/plain-file.txt"
        raw.workspaceRoot = "examples/demo/plain-file.txt"
        raw.nodeStorePath = "store-dir"
        let resolution = makeResolver(for: fixture).resolve(raw)
        XCTAssertNil(resolution.configuration)
        XCTAssertTrue(resolution.issues.contains { $0.field == .sourceRepository })
        XCTAssertTrue(resolution.issues.contains { $0.field == .workspaceRoot })
        XCTAssertTrue(resolution.issues.contains { $0.field == .nodeStore })
    }

    func testRepositoryRootMustContainCheckoutMarkers() {
        let fixture = makeRepoFixture()
        let notRepo = makeTempDirectory(prefix: "nodeconsole-not-repo")
        var raw = makeRawConfiguration(for: fixture)
        raw.repositoryRoot = notRepo.path
        let resolution = makeResolver(for: fixture).resolve(raw)
        XCTAssertNil(resolution.configuration)
        XCTAssertTrue(resolution.issues.contains { $0.field == .repositoryRoot && $0.message.contains("Sinan checkout") && $0.message.contains("pyproject.toml") })
    }

    func testMissingUVIsReported() {
        let fixture = makeRepoFixture()
        let emptyHome = makeTempDirectory(prefix: "nodeconsole-empty-home")
        let resolver = ConfigurationResolver(
            environment: ["HOME": emptyHome.path, "PATH": "/usr/bin:/bin"],
            currentDirectory: fixture.root,
            executableURL: fixture.uv
        )
        var raw = makeRawConfiguration(for: fixture)
        let resolution = resolver.resolve(raw)
        XCTAssertNil(resolution.configuration)
        XCTAssertTrue(resolution.issues.contains { $0.field == .uvExecutable })
        raw.uvExecutable = "tools/nope"
        let explicitResolution = resolver.resolve(raw)
        XCTAssertTrue(explicitResolution.issues.contains { $0.field == .uvExecutable && $0.message.contains("not an executable") })
    }

    func testWhitespaceAroundIdentifiersIsTrimmed() {
        let fixture = makeRepoFixture()
        var raw = makeRawConfiguration(for: fixture)
        raw.nodeID = " N9 "
        raw.projectID = " P8 "
        raw.capabilityRef = " K2 "
        let resolution = makeResolver(for: fixture).resolve(raw)
        XCTAssertTrue(resolution.isValid, "issues: \(resolution.issues)")
        XCTAssertEqual(resolution.configuration?.nodeID, "N9")
        XCTAssertEqual(resolution.configuration?.projectID, "P8")
        XCTAssertEqual(resolution.configuration?.capabilityRef, "K2")
    }
}

final class CoordinatorProbePlanTests: NodeConsoleTestCase {
    func testPlanIsBuiltEvenWhenRunnerPathsAreInvalid() {
        var raw = NodeConsoleConfiguration.default
        raw.harness = .codex
        raw.repositoryRoot = "/definitely/missing"
        raw.sourceRepository = "missing"
        raw.assertionPacks = ["missing.json"]
        let plan = CoordinatorProbePlan.make(configuration: raw)
        XCTAssertEqual(plan?.coordinator.absoluteString, "http://127.0.0.1:8080")
        XCTAssertEqual(plan?.expectation.nodeID, "N3")
        XCTAssertEqual(plan?.expectation.projectID, "P9")
        XCTAssertEqual(plan?.expectation.capabilityRef, "K1")
        XCTAssertEqual(plan?.expectation.harness, .codex)
        XCTAssertEqual(plan?.expectation.staleAfter, 45)
    }

    func testPlanIsNilForInvalidCoordinatorOrEmptyIdentity() {
        var raw = NodeConsoleConfiguration.default
        raw.harness = .codex
        raw.coordinatorURL = "not-a-url"
        XCTAssertNil(CoordinatorProbePlan.make(configuration: raw))
        raw = NodeConsoleConfiguration.default
        raw.harness = .codex
        raw.nodeID = " "
        XCTAssertNil(CoordinatorProbePlan.make(configuration: raw))
        raw = NodeConsoleConfiguration.default
        raw.harness = .codex
        raw.projectID = ""
        XCTAssertNil(CoordinatorProbePlan.make(configuration: raw))
        raw = NodeConsoleConfiguration.default
        raw.harness = .codex
        raw.capabilityRef = "\t"
        XCTAssertNil(CoordinatorProbePlan.make(configuration: raw))
    }

    func testPlanIsNilWithoutExplicitHarness() {
        let raw = NodeConsoleConfiguration.default
        XCTAssertNil(raw.harness)
        XCTAssertNil(CoordinatorProbePlan.make(configuration: raw))
        XCTAssertNil(CoordinatorProbePlan.expectation(for: raw))
    }
}
