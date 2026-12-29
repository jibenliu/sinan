import Foundation
import XCTest
@testable import NodeConsoleCore

/// Opt-in live tests against a real coordinator (and the real Python node
/// runner through the console's own process controller). They are skipped by
/// default so `swift test` stays hermetic and never starts local services.
///
/// Run with a coordinator listening on loopback, for example:
///
///     AC_NODE_TOKEN=live-node-token \
///     NODECONSOLE_LIVE_COORDINATOR_URL=http://127.0.0.1:18080 \
///       swift test --filter LiveCoordinatorIntegrationTests
///
/// Optional: `NODECONSOLE_LIVE_NODE` (default N3), `NODECONSOLE_LIVE_PROJECT`
/// (default P9), `NODECONSOLE_LIVE_REPO_ROOT` (default: auto-detected).
final class LiveCoordinatorIntegrationTests: NodeConsoleTestCase {
    private func liveCoordinatorURL() throws -> URL {
        guard let raw = ProcessInfo.processInfo.environment["NODECONSOLE_LIVE_COORDINATOR_URL"],
              !raw.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            throw XCTSkip("Set NODECONSOLE_LIVE_COORDINATOR_URL to run live coordinator tests")
        }
        return try XCTUnwrap(URL(string: raw.trimmingCharacters(in: .whitespacesAndNewlines)))
    }

    private func liveProjectID() -> String {
        ProcessInfo.processInfo.environment["NODECONSOLE_LIVE_PROJECT"] ?? "P9"
    }

    private func liveNodeID() -> String {
        ProcessInfo.processInfo.environment["NODECONSOLE_LIVE_NODE"] ?? "N3"
    }

    func testLiveCoordinatorHealthAndNodeDirectory() async throws {
        let coordinatorURL = try liveCoordinatorURL()
        let base = try HTTPBaseURL.parse(coordinatorURL.absoluteString)
        let client = CoordinatorProbeClient(baseURL: base, timeout: 2.0)
        let health = await client.fetchHealth()
        guard case .success(let payload, _) = health else {
            XCTFail("live coordinator health probe failed: \(health)")
            return
        }
        XCTAssertTrue(payload.isHealthy, "health status was \(payload.status)")
        let directory = await client.fetchNodeDirectory(projectID: liveProjectID())
        guard case .success(let page, _) = directory else {
            XCTFail("live node directory probe failed: \(directory)")
            return
        }
        // This test only checks the unprotected directory contract; the node
        // registration assertion lives in the runner smoke test below so the
        // two tests stay independent of execution order.
        for node in page.nodes {
            XCTAssertFalse(node.nodeID.isEmpty)
            XCTAssertNotNil(TimestampParser.parse(node.lastSeen), "invalid lastSeen for \(node.nodeID)")
            XCTAssertFalse(node.availableActions.isEmpty, "node \(node.nodeID) should advertise actions")
        }
    }

    /// Launches the real `uv run python -m node.runner ...` through
    /// `NodeRunnerProcess`, waits for D1 self-registration in the project node
    /// directory, asserts task-ready, then stops the runner gracefully with
    /// SIGTERM and verifies the token never appears in captured logs.
    func testLiveRunnerSelfRegistrationTaskReadinessAndGracefulStop() async throws {
        let coordinatorURL = try liveCoordinatorURL()
        let environment = ProcessInfo.processInfo.environment
        let projectID = liveProjectID()
        let nodeID = liveNodeID()
        let liveToken = environment["AC_NODE_TOKEN"]?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""

        let repoRoot: URL
        if let override = environment["NODECONSOLE_LIVE_REPO_ROOT"], !override.isEmpty {
            repoRoot = URL(fileURLWithPath: override, isDirectory: true).standardizedFileURL
        } else {
            let locator = RepositoryLocator(environment: environment)
            repoRoot = try XCTUnwrap(locator.locate(), "Could not locate the Sinan checkout; set NODECONSOLE_LIVE_REPO_ROOT")
        }

        let stateDir = makeTempDirectory(prefix: "nodeconsole-live-state")
        var raw = NodeConsoleConfiguration.default
        raw.coordinatorURL = coordinatorURL.absoluteString
        raw.repositoryRoot = repoRoot.path
        raw.nodeID = nodeID
        raw.projectID = projectID
        raw.capabilityRef = "K1"
        raw.sourceRepository = "examples/demo/repo"
        raw.assertionPacks = ["examples/demo/ac01.json"]
        raw.harness = .codex
        raw.workspaceRoot = stateDir.appendingPathComponent("workspaces").path
        raw.nodeStorePath = stateDir.appendingPathComponent("node.sqlite3").path
        raw.pollSeconds = 1
        raw.tokenSource = liveToken.isEmpty ? .none : .environment

        let resolution = ConfigurationResolver(environment: environment).resolve(raw)
        XCTAssertTrue(resolution.isValid, "live config issues: \(resolution.issues)")
        let configuration = try XCTUnwrap(resolution.configuration)
        let tokenResolution = TokenResolver(environment: environment).resolve(
            source: raw.tokenSource,
            sessionToken: "",
            keychainToken: nil
        )
        XCTAssertTrue(tokenResolution.issues.isEmpty, "token issues: \(tokenResolution.issues)")
        if !liveToken.isEmpty {
            XCTAssertEqual(tokenResolution.origin, .environment)
        }

        let builder = RunnerCommandBuilder(uvExecutable: configuration.uvExecutable, baseEnvironment: environment)
        let command = try builder.build(configuration: configuration, token: tokenResolution.token)
        let logStore = RunnerLogStore(capacity: 2000, token: tokenResolution.token)
        let process = NodeRunnerProcess(logStore: logStore)
        addTeardownBlock {
            _ = process.stop(gracePeriod: 3.0)
        }

        try process.start(command: command)
        let base = configuration.coordinator
        let client = CoordinatorProbeClient(baseURL: base, timeout: 2.0)
        let plan = CoordinatorProbePlan(
            coordinator: base,
            expectation: NodeExpectation(
                nodeID: nodeID,
                projectID: projectID,
                capabilityRef: "K1",
                harness: .codex,
                staleAfter: 45
            )
        )

        var latest: ConsoleStatus?
        let registrationDeadline = Date().addingTimeInterval(30)
        while Date() < registrationDeadline {
            let status = await client.probe(plan, runnerRunning: process.isRunning)
            latest = status
            if status.registration.state == .registered {
                break
            }
            if !process.isActive {
                break
            }
            try await Task.sleep(for: .milliseconds(400))
        }

        guard let status = latest else {
            XCTFail("no probe result")
            return
        }
        XCTAssertEqual(
            status.registration.state,
            .registered,
            "node \(nodeID) did not self-register in project \(projectID). Runner state=\(process.currentState). Logs:\n\(logStore.snapshot().map(\.text).joined(separator: "\n"))"
        )
        XCTAssertTrue(status.registration.issues.isEmpty, "registration issues: \(status.registration.issues)")
        XCTAssertTrue(status.registration.isSatisfied)
        XCTAssertTrue(status.taskReadiness.isReady, "task readiness reasons: \(status.taskReadiness.reasons)")
        XCTAssertEqual(status.registration.node?.reportedHarness, "codex")
        XCTAssertEqual(status.registration.node?.capabilityRef, "K1")

        let beforeStop = logStore.snapshot().map(\.text).joined(separator: "\n")
        XCTAssertTrue(beforeStop.contains("Node runner started (pid "), "runner logs: \(beforeStop)")
        if !liveToken.isEmpty {
            XCTAssertFalse(beforeStop.contains(liveToken), "node token must never appear in runner logs")
            XCTAssertTrue(beforeStop.contains("node protocol token configured"), "expected runner to log token configuration: \(beforeStop)")
        }

        let result = process.stop(gracePeriod: 5.0)
        XCTAssertNotEqual(result.outcome, .failedToStop)
        XCTAssertTrue(result.sentTerminate)
        XCTAssertFalse(result.sentForceKill, "runner should exit on SIGTERM without escalation")
        XCTAssertTrue(
            waitUntil(timeout: 5) {
                if case .exited = process.currentState { return true }
                return false
            },
            "runner did not reach exited state after stop; state=\(process.currentState)"
        )

        let afterStop = logStore.snapshot().map(\.text).joined(separator: "\n")
        XCTAssertTrue(afterStop.contains("Node runner exited:"), "logs after stop: \(afterStop)")
        if !liveToken.isEmpty {
            XCTAssertFalse(afterStop.contains(liveToken))
        }

        // Once the runner is stopped, task-readiness must fall back to not-ready.
        let stoppedStatus = await client.probe(plan, runnerRunning: false)
        XCTAssertFalse(stoppedStatus.taskReadiness.isReady)
        XCTAssertTrue(stoppedStatus.taskReadiness.reasons.contains { $0.contains("runner is not running") })
    }
}
