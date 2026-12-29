import Foundation
import XCTest
@testable import NodeConsoleCore

/// End-to-end policy checks for the `NodeConsoleCheck` executable.
///
/// Each test launches the built CLI binary against a loopback coordinator stub
/// and a fake `uv` script that only records whether it was invoked. The refusal
/// tests never start a runner; no test starts the real Python runner or calls a
/// model.
final class NodeConsoleCheckHostPolicyTests: NodeConsoleTestCase {
    private struct CLIResult {
        let status: Int32
        let stdout: String
        let stderr: String
    }

    // MARK: - Fixtures

    private func checkBinary() throws -> URL {
        let packageRoot = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent() // NodeConsoleCoreTests
            .deletingLastPathComponent() // Tests
            .deletingLastPathComponent() // NodeConsole
        let candidates = [
            packageRoot.appendingPathComponent(".build/debug/NodeConsoleCheck"),
            packageRoot.appendingPathComponent(".build/release/NodeConsoleCheck"),
        ]
        for candidate in candidates where FileManager.default.isExecutableFile(atPath: candidate.path) {
            return candidate
        }
        throw XCTSkip("NodeConsoleCheck is not built under \(packageRoot.path)/.build; run `swift build` first")
    }

    private func freshTimestamp() -> String {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        return formatter.string(from: Date().addingTimeInterval(-2))
    }

    private func nodeJSON(host: Bool) -> String {
        var json = """
        {"nodeId":"N3","capabilityRef":"K1","lastSeen":"\(freshTimestamp())","availableActions":["write","read"],"environment":{"harness":"codex"}
        """
        if host {
            json += #","host":{"hostId":"host-test","hostLabel":"test-machine","sourceLabel":"demo","kind":"git"}"#
        }
        json += "}"
        return json
    }

    private func activeDirectoryJSON() -> String {
        """
        {"nodes":[\(nodeJSON(host: true))],"project":{"projectId":"P9","registered":true,"removed":false,"kind":"git","hostId":"host-test","hostLabel":"test-machine","workerNodeId":"N3"}}
        """
    }

    private func legacyDirectoryJSON() -> String {
        """
        {"nodes":[\(nodeJSON(host: false))],"project":{"projectId":"P9","registered":false,"removed":false,"kind":"unknown"}}
        """
    }

    private func oldDirectoryJSON(nodeHost: Bool = false) -> String {
        """
        {"nodes":[\(nodeJSON(host: nodeHost))]}
        """
    }

    private func removedDirectoryJSON() -> String {
        #"{"nodes":[],"project":{"projectId":"P9","registered":false,"removed":true,"kind":"git"}}"#
    }

    private func makeServer(
        directoryBody: String,
        directoryStatus: Int = 200
    ) throws -> LoopbackTestServer {
        let server = LoopbackTestServer { request in
            if request.path == "/v1/health" {
                return .init(
                    status: 200,
                    statusText: "OK",
                    body: Data(#"{"status":"ok"}"#.utf8)
                )
            }
            if request.path.hasPrefix("/v1/projects/") && request.path.hasSuffix("/nodes") {
                return .init(
                    status: directoryStatus,
                    statusText: directoryStatus == 200 ? "OK" : "Internal Server Error",
                    body: Data(directoryBody.utf8)
                )
            }
            return .init(
                status: 404,
                statusText: "Not Found",
                body: Data(#"{"code":"NOT_FOUND","message":"route not found"}"#.utf8)
            )
        }
        try server.start()
        return server
    }

    /// Replaces the fixture's fake `uv` with one that records invocation in a
    /// marker file and exits 0. The real node runner is never involved.
    @discardableResult
    private func installMarkerUV(_ fixture: RepoFixture) -> URL {
        let marker = fixture.base.appendingPathComponent("uv-invoked.marker").standardizedFileURL
        writeFile(
            ".local/bin/uv",
            in: fixture.home,
            contents: "#!/bin/sh\ntouch '\(marker.path)'\nexit 0\n",
            executable: true
        )
        return marker
    }

    private func runProcess(
        binary: URL,
        arguments: [String],
        environment: [String: String]
    ) throws -> CLIResult {
        let process = Process()
        process.executableURL = binary
        process.arguments = arguments
        process.environment = environment
        let stdoutPipe = Pipe()
        let stderrPipe = Pipe()
        process.standardOutput = stdoutPipe
        process.standardError = stderrPipe
        try process.run()
        // Read to EOF before waiting so a child cannot block on a full pipe.
        let stdoutData = stdoutPipe.fileHandleForReading.readDataToEndOfFile()
        let stderrData = stderrPipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        return CLIResult(
            status: process.terminationStatus,
            stdout: String(decoding: stdoutData, as: UTF8.self),
            stderr: String(decoding: stderrData, as: UTF8.self)
        )
    }

    private func runCheck(
        fixture: RepoFixture,
        coordinator: String,
        extra: [String]
    ) throws -> CLIResult {
        let binary = try checkBinary()
        var arguments = [
            "--repo-root", fixture.root.path,
            "--coordinator", coordinator,
            "--node", "N3",
            "--project", "P9",
            "--capability", "K1",
            "--harness", "codex",
            "--source", "examples/demo/repo",
            "--assertion-pack", "examples/demo/ac01.json",
            "--workspace-root", ".agentconsistency/workspaces",
            "--node-store", ":memory:",
            "--poll-seconds", "0",
            "--uv", fixture.uv.path,
            "--token-source", "none",
        ]
        arguments.append(contentsOf: extra)
        var environment = fixture.environment
        environment["TMPDIR"] = NSTemporaryDirectory()
        for key in [
            "AC_NODE_TOKEN", "AC_REPO_ROOT",
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
            "http_proxy", "https_proxy", "all_proxy",
        ] {
            environment.removeValue(forKey: key)
        }
        return try runProcess(binary: binary, arguments: arguments, environment: environment)
    }

    // MARK: - --run-once refusal

    func testRunOnceRefusesHostManagedProjectWithoutSpawningRunner() throws {
        let fixture = makeRepoFixture()
        let marker = installMarkerUV(fixture)
        let server = try makeServer(directoryBody: activeDirectoryJSON())
        defer { server.stop() }

        let result = try runCheck(fixture: fixture, coordinator: server.baseURL, extra: ["--run-once"])

        XCTAssertEqual(result.status, 3, "stdout: \(result.stdout)\nstderr: \(result.stderr)")
        XCTAssertTrue(result.stdout.contains("Project registration: HOST-MANAGED"), result.stdout)
        XCTAssertTrue(result.stdout.contains("Runner policy:     REFUSED (Host-managed project)"), result.stdout)
        XCTAssertTrue(result.stdout.contains("Project P9 is managed by Host \"test-machine\" (id: host-test)"), result.stdout)
        XCTAssertTrue(result.stdout.contains("worker node N3"), result.stdout)
        XCTAssertTrue(result.stdout.contains("legacy single-runner supervisor"), result.stdout)
        XCTAssertTrue(result.stdout.contains("Web console"), result.stdout)
        XCTAssertTrue(result.stdout.contains("uv run python -m node.host run"), result.stdout)
        XCTAssertFalse(result.stdout.contains("Runner:            starting"), result.stdout)
        XCTAssertFalse(result.stdout.contains("exited successfully"), result.stdout)
        XCTAssertFalse(
            FileManager.default.fileExists(atPath: marker.path),
            "the runner (fake uv) must not be spawned for a Host-managed project"
        )
        XCTAssertTrue(
            server.requests.contains { $0.path == "/v1/projects/P9/nodes" },
            "the project node directory must be probed before starting the runner"
        )
    }

    func testRunOnceRefusesRemovedHostProjectWithoutSpawningRunner() throws {
        let fixture = makeRepoFixture()
        let marker = installMarkerUV(fixture)
        let server = try makeServer(directoryBody: removedDirectoryJSON())
        defer { server.stop() }

        let result = try runCheck(fixture: fixture, coordinator: server.baseURL, extra: ["--run-once"])

        XCTAssertEqual(result.status, 3, "stdout: \(result.stdout)\nstderr: \(result.stderr)")
        XCTAssertTrue(result.stdout.contains("Project registration: HOST-MANAGED (removed)"), result.stdout)
        XCTAssertTrue(result.stdout.contains("Runner policy:     REFUSED (Host-managed project)"), result.stdout)
        XCTAssertTrue(result.stdout.contains("removed Host project (tombstone"), result.stdout)
        XCTAssertTrue(result.stdout.contains("legacy single-runner supervisor"), result.stdout)
        XCTAssertTrue(result.stdout.contains("node.host"), result.stdout)
        XCTAssertFalse(result.stdout.contains("Runner:            starting"), result.stdout)
        XCTAssertFalse(FileManager.default.fileExists(atPath: marker.path))
        XCTAssertTrue(server.requests.contains { $0.path == "/v1/projects/P9/nodes" })
    }

    func testRunOnceRefusesWhenDirectoryProbeFails() throws {
        let fixture = makeRepoFixture()
        let marker = installMarkerUV(fixture)
        let server = try makeServer(
            directoryBody: #"{"code":"INTERNAL","message":"boom"}"#,
            directoryStatus: 500
        )
        defer { server.stop() }

        let result = try runCheck(fixture: fixture, coordinator: server.baseURL, extra: ["--run-once"])

        XCTAssertEqual(result.status, 3, "stdout: \(result.stdout)\nstderr: \(result.stderr)")
        XCTAssertTrue(result.stdout.contains("Project registration: unavailable (directory probe failed)"), result.stdout)
        XCTAssertTrue(result.stdout.contains("Runner policy:     REFUSED (project node directory unavailable)"), result.stdout)
        XCTAssertTrue(result.stdout.contains("Could not verify that project P9 is not Host-managed"), result.stdout)
        XCTAssertTrue(result.stdout.contains("boom"), result.stdout)
        XCTAssertFalse(result.stdout.contains("Runner:            starting"), result.stdout)
        XCTAssertFalse(
            FileManager.default.fileExists(atPath: marker.path),
            "fail closed: an unverifiable project directory must not spawn a runner"
        )
        XCTAssertTrue(server.requests.contains { $0.path == "/v1/projects/P9/nodes" })
    }

    // MARK: - --probe reporting

    func testProbeReportsHostManagedProjectAndExitsZero() throws {
        let fixture = makeRepoFixture()
        let marker = installMarkerUV(fixture)
        let server = try makeServer(directoryBody: activeDirectoryJSON())
        defer { server.stop() }

        let result = try runCheck(fixture: fixture, coordinator: server.baseURL, extra: ["--probe"])

        XCTAssertEqual(result.status, 0, "stdout: \(result.stdout)\nstderr: \(result.stderr)")
        XCTAssertTrue(
            result.stdout.contains("Project registration: HOST-MANAGED — registered=true, removed=false, kind=git, hostLabel=\"test-machine\", hostId=host-test, workerNodeId=N3"),
            result.stdout
        )
        XCTAssertTrue(result.stdout.contains("Host-managed:       YES — active Host registration"), result.stdout)
        XCTAssertTrue(result.stdout.contains("runner starts are blocked"), result.stdout)
        XCTAssertTrue(result.stdout.contains("Node readiness:    NOT READY"), result.stdout)
        XCTAssertTrue(result.stdout.contains("legacy single-runner supervisor"), result.stdout)
        XCTAssertTrue(result.stdout.contains("host=[hostLabel=\"test-machine\", hostId=host-test, sourceLabel=\"demo\", kind=git]"), result.stdout)
        XCTAssertFalse(result.stdout.contains("Runner:            starting"), result.stdout)
        XCTAssertFalse(FileManager.default.fileExists(atPath: marker.path))
    }

    func testProbeReportsLegacyUnregisteredProjectAsNotHostManaged() throws {
        let fixture = makeRepoFixture()
        let marker = installMarkerUV(fixture)
        let server = try makeServer(directoryBody: legacyDirectoryJSON())
        defer { server.stop() }

        let result = try runCheck(fixture: fixture, coordinator: server.baseURL, extra: ["--probe"])

        XCTAssertEqual(result.status, 0, "stdout: \(result.stdout)\nstderr: \(result.stderr)")
        XCTAssertTrue(
            result.stdout.contains("Project registration: legacy/unregistered — registered=false, removed=false, kind=unknown"),
            result.stdout
        )
        XCTAssertTrue(result.stdout.contains("Host-managed:       NO"), result.stdout)
        XCTAssertTrue(result.stdout.contains("Node readiness:    READY"), result.stdout)
        XCTAssertFalse(FileManager.default.fileExists(atPath: marker.path))
    }

    func testProbeSupportsOldCoordinatorPayloadWithoutProjectOrHostMetadata() throws {
        let fixture = makeRepoFixture()
        let marker = installMarkerUV(fixture)
        let server = try makeServer(directoryBody: oldDirectoryJSON())
        defer { server.stop() }

        let result = try runCheck(fixture: fixture, coordinator: server.baseURL, extra: ["--probe"])

        XCTAssertEqual(result.status, 0, "stdout: \(result.stdout)\nstderr: \(result.stderr)")
        XCTAssertTrue(
            result.stdout.contains("Project registration: not reported by the coordinator (legacy project or older coordinator)"),
            result.stdout
        )
        XCTAssertTrue(result.stdout.contains("Host-managed:       NO"), result.stdout)
        XCTAssertTrue(result.stdout.contains("Node readiness:    READY"), result.stdout)
        XCTAssertFalse(FileManager.default.fileExists(atPath: marker.path))
    }

    func testProbeReportsConfiguredNodeHostMetadataFallback() throws {
        let fixture = makeRepoFixture()
        let marker = installMarkerUV(fixture)
        let server = try makeServer(directoryBody: oldDirectoryJSON(nodeHost: true))
        defer { server.stop() }

        let result = try runCheck(fixture: fixture, coordinator: server.baseURL, extra: ["--probe"])

        XCTAssertEqual(result.status, 0, "stdout: \(result.stdout)\nstderr: \(result.stderr)")
        XCTAssertTrue(result.stdout.contains("Project registration: not reported by the coordinator"), result.stdout)
        XCTAssertTrue(result.stdout.contains("Host-managed:       YES — configured node carries Host metadata"), result.stdout)
        XCTAssertTrue(result.stdout.contains("test-machine"), result.stdout)
        XCTAssertTrue(result.stdout.contains("project label \"demo\""), result.stdout)
        XCTAssertTrue(result.stdout.contains("Node readiness:    NOT READY"), result.stdout)
        XCTAssertTrue(result.stdout.contains("Node N3 in project P9 is bound to Host"), result.stdout)
        XCTAssertFalse(FileManager.default.fileExists(atPath: marker.path))
    }

    // MARK: - help

    func testHelpDocumentsHostManagedPolicyAndExitCodes() throws {
        let binary = try checkBinary()
        let result = try runProcess(
            binary: binary,
            arguments: ["--help"],
            environment: ["PATH": "/usr/bin:/bin", "HOME": NSHomeDirectory()]
        )
        XCTAssertEqual(result.status, 0, "stderr: \(result.stderr)")
        XCTAssertTrue(result.stdout.contains("Host-managed projects:"), result.stdout)
        XCTAssertTrue(result.stdout.contains("legacy single-project runner supervisor"), result.stdout)
        XCTAssertTrue(result.stdout.contains("refuses Host-managed/removed projects"), result.stdout)
        XCTAssertTrue(result.stdout.contains("project.registered"), result.stdout)
        XCTAssertTrue(result.stdout.contains("project.removed"), result.stdout)
        XCTAssertTrue(result.stdout.contains("Exit codes:"), result.stdout)
        XCTAssertTrue(result.stdout.contains("3 runner failed or runner start refused"), result.stdout)
        XCTAssertTrue(result.stdout.contains("node.host"), result.stdout)
    }
}
