import Foundation
import XCTest
@testable import NodeConsoleCore

final class CoordinatorDecodingTests: XCTestCase {
    private let decoder = JSONDecoder()

    func testDecodesHealthPayloads() throws {
        let ok = try decoder.decode(CoordinatorHealth.self, from: Data(#"{"status":"ok","extra":true}"#.utf8))
        XCTAssertTrue(ok.isHealthy)
        XCTAssertEqual(ok.status, "ok")

        let degraded = try decoder.decode(CoordinatorHealth.self, from: Data(#"{"status":"degraded"}"#.utf8))
        XCTAssertFalse(degraded.isHealthy)

        XCTAssertThrowsError(try decoder.decode(CoordinatorHealth.self, from: Data(#"{"status":123}"#.utf8)))
        XCTAssertThrowsError(try decoder.decode(CoordinatorHealth.self, from: Data("[]".utf8)))
    }

    func testDecodesNodeDirectoryContractPayload() throws {
        let json = """
        {
          "nodes": [
            {
              "nodeId": "N3",
              "capabilityRef": "K1",
              "lastSeen": "2026-12-23T04:00:00Z",
              "availableActions": ["write", "read"],
              "environment": {"harness": "codex", "deviceVersion": "node-2.0", "futureField": 42}
            },
            {
              "nodeId": "N4",
              "capabilityRef": "",
              "lastSeen": "2026-12-23T04:00:01Z",
              "availableActions": []
            },
            {
              "nodeId": "N5",
              "capabilityRef": "K2",
              "lastSeen": "2026-12-23T04:00:02Z",
              "availableActions": ["read"],
              "environment": {"harness": 7}
            }
          ]
        }
        """
        let page = try decoder.decode(NodeDirectoryPage.self, from: Data(json.utf8))
        XCTAssertEqual(page.nodes.map(\.nodeID), ["N3", "N4", "N5"])
        XCTAssertEqual(page.nodes[0].capabilityRef, "K1")
        XCTAssertEqual(page.nodes[0].availableActions, ["write", "read"])
        XCTAssertEqual(page.nodes[0].reportedHarness, "codex")
        XCTAssertEqual(page.nodes[0].environment?.deviceVersion, "node-2.0")
        XCTAssertNil(page.nodes[1].environment)
        XCTAssertNil(page.nodes[1].reportedHarness)
        XCTAssertNil(page.nodes[2].reportedHarness, "non-string environment fields must be ignored, not fail decoding")
    }

    func testDecodesEmptyDirectory() throws {
        let page = try decoder.decode(NodeDirectoryPage.self, from: Data(#"{"nodes":[]}"#.utf8))
        XCTAssertTrue(page.nodes.isEmpty)
    }

    func testRejectsDirectoryPayloadMissingRequiredFields() {
        let missingNodeID = #"{"nodes":[{"capabilityRef":"K1","lastSeen":"2026-12-23T04:00:00Z","availableActions":[]}]}"#
        XCTAssertThrowsError(try decoder.decode(NodeDirectoryPage.self, from: Data(missingNodeID.utf8)))
        let missingNodes = #"{"items":[]}"#
        XCTAssertThrowsError(try decoder.decode(NodeDirectoryPage.self, from: Data(missingNodes.utf8)))
        XCTAssertThrowsError(try decoder.decode(NodeDirectoryPage.self, from: Data("not-json".utf8)))
    }

    func testDecodesCoordinatorErrorPayloadTolerantly() throws {
        let full = try decoder.decode(CoordinatorErrorPayload.self, from: Data(#"{"code":"NODE_FORBIDDEN","message":"bad token","details":{}}"#.utf8))
        XCTAssertEqual(full.code, "NODE_FORBIDDEN")
        XCTAssertEqual(full.message, "bad token")
        let partial = try decoder.decode(CoordinatorErrorPayload.self, from: Data(#"{"message":"only message"}"#.utf8))
        XCTAssertNil(partial.code)
        XCTAssertEqual(partial.message, "only message")
        let weird = try decoder.decode(CoordinatorErrorPayload.self, from: Data(#"{"code":5}"#.utf8))
        XCTAssertNil(weird.code)
    }

    func testTimestampParserAcceptsCoordinatorFormats() {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        XCTAssertEqual(TimestampParser.parse("2026-12-23T04:00:00Z"), formatter.date(from: "2026-12-23T04:00:00Z"))
        XCTAssertNotNil(TimestampParser.parse("2026-12-23T04:00:00.250Z"))
        XCTAssertNotNil(TimestampParser.parse("2026-12-23T12:00:00+08:00"))
        XCTAssertNil(TimestampParser.parse(""))
        XCTAssertNil(TimestampParser.parse("not a timestamp"))
        XCTAssertNil(TimestampParser.parse("2026-12-23"))
    }
}

final class CoordinatorStatusEvaluatorTests: NodeConsoleTestCase {
    private let now = Date(timeIntervalSince1970: 1_800_000_000)
    private let expectation = NodeExpectation(
        nodeID: "N3",
        projectID: "P9",
        capabilityRef: "K1",
        harness: .codex,
        staleAfter: 45
    )
    private let evaluator = CoordinatorStatusEvaluator()

    private func iso(_ date: Date) -> String {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        return formatter.string(from: date)
    }

    private func node(
        id: String = "N3",
        capability: String = "K1",
        harness: String? = "codex",
        actions: [String] = ["write", "read"],
        lastSeen: Date? = nil
    ) -> DirectoryNode {
        DirectoryNode(
            nodeID: id,
            capabilityRef: capability,
            lastSeen: iso(lastSeen ?? now.addingTimeInterval(-5)),
            availableActions: actions,
            environment: harness.map { NodeEnvironment(harness: $0, deviceVersion: "node-2.0") }
        )
    }

    private func healthy() -> ProbeResult<CoordinatorHealth> {
        .success(CoordinatorHealth(status: "ok"), latencyMilliseconds: 4.2)
    }

    private func directory(_ nodes: [DirectoryNode]) -> ProbeResult<NodeDirectoryPage> {
        .success(NodeDirectoryPage(nodes: nodes), latencyMilliseconds: 6.5)
    }

    func testReadyWhenHealthyRegisteredCompatibleFreshAndRunnerRunning() {
        let status = evaluator.evaluate(
            health: healthy(),
            directory: directory([node()]),
            expectation: expectation,
            runnerRunning: true,
            checkedAt: now
        )
        XCTAssertEqual(status.health, .healthy(status: "ok", latencyMilliseconds: 4.2))
        XCTAssertEqual(status.directory, .loaded(nodes: [node()], latencyMilliseconds: 6.5))
        XCTAssertEqual(status.registration.state, .registered)
        XCTAssertTrue(status.registration.issues.isEmpty)
        XCTAssertTrue(status.registration.isSatisfied)
        XCTAssertEqual(status.registration.ageSeconds ?? 0, 5, accuracy: 0.01)
        XCTAssertEqual(status.taskReadiness, .ready)
        XCTAssertTrue(status.taskReadiness.isReady)
        XCTAssertEqual(status.taskReadiness.reasons, [])
        XCTAssertEqual(status.checkedAt, now)
        XCTAssertEqual(status.nodes.count, 1)
    }

    func testRunnerNotRunningBlocksReady() {
        let status = evaluator.evaluate(
            health: healthy(),
            directory: directory([node()]),
            expectation: expectation,
            runnerRunning: false,
            checkedAt: now
        )
        XCTAssertTrue(status.registration.isSatisfied)
        XCTAssertFalse(status.taskReadiness.isReady)
        XCTAssertTrue(status.taskReadiness.reasons.contains { $0.contains("runner is not running") })
    }

    func testNotRegisteredNodeExplainsSelfRegistration() {
        let status = evaluator.evaluate(
            health: healthy(),
            directory: directory([node(id: "N9")]),
            expectation: expectation,
            runnerRunning: true,
            checkedAt: now
        )
        XCTAssertEqual(status.registration.state, .notRegistered)
        XCTAssertFalse(status.registration.isRegistered)
        XCTAssertFalse(status.taskReadiness.isReady)
        XCTAssertEqual(status.taskReadiness.reasons.count, 1)
        let reason = status.taskReadiness.reasons[0]
        XCTAssertTrue(reason.contains("N3"))
        XCTAssertTrue(reason.contains("P9"))
        XCTAssertTrue(reason.contains("heartbeat"))
    }

    func testHarnessCapabilityAndActionMismatchesAreReportedTogether() {
        let status = evaluator.evaluate(
            health: healthy(),
            directory: directory([node(capability: "K2", harness: "claude", actions: ["read"])]),
            expectation: expectation,
            runnerRunning: true,
            checkedAt: now
        )
        XCTAssertEqual(status.registration.state, .registered)
        XCTAssertFalse(status.registration.isSatisfied)
        let issues = status.registration.issues
        XCTAssertEqual(issues.count, 3, "issues: \(issues)")
        XCTAssertTrue(issues.contains { $0.contains("Harness mismatch") && $0.contains("claude") && $0.contains("codex") })
        XCTAssertTrue(issues.contains { $0.contains("Capability mismatch") && $0.contains("K2") && $0.contains("K1") })
        XCTAssertTrue(issues.contains { $0.contains("does not advertise write capability") })
        XCTAssertFalse(status.taskReadiness.isReady)
        XCTAssertEqual(status.taskReadiness.reasons, issues)
    }

    func testMissingHarnessIsReported() {
        let status = evaluator.evaluate(
            health: healthy(),
            directory: directory([node(harness: nil)]),
            expectation: expectation,
            runnerRunning: true,
            checkedAt: now
        )
        XCTAssertEqual(status.registration.state, .registered)
        XCTAssertTrue(status.registration.issues.contains { $0.contains("did not report a harness") })
    }

    func testStaleHeartbeatThresholdUsesStrictGreaterThan() {
        let stale = evaluator.evaluate(
            health: healthy(),
            directory: directory([node(lastSeen: now.addingTimeInterval(-46))]),
            expectation: expectation,
            runnerRunning: true,
            checkedAt: now
        )
        XCTAssertTrue(stale.registration.issues.contains { $0.contains("stale after 45s") })

        let boundary = evaluator.evaluate(
            health: healthy(),
            directory: directory([node(lastSeen: now.addingTimeInterval(-45))]),
            expectation: expectation,
            runnerRunning: true,
            checkedAt: now
        )
        XCTAssertTrue(boundary.registration.issues.isEmpty, "issues: \(boundary.registration.issues)")
        XCTAssertTrue(boundary.taskReadiness.isReady)
    }

    func testInvalidLastSeenIsReportedAndAgeIsNil() {
        let badNode = DirectoryNode(
            nodeID: "N3",
            capabilityRef: "K1",
            lastSeen: "yesterday-ish",
            availableActions: ["write"],
            environment: NodeEnvironment(harness: "codex")
        )
        let status = evaluator.evaluate(
            health: healthy(),
            directory: directory([badNode]),
            expectation: expectation,
            runnerRunning: true,
            checkedAt: now
        )
        XCTAssertNil(status.registration.lastSeen)
        XCTAssertNil(status.registration.ageSeconds)
        XCTAssertTrue(status.registration.issues.contains { $0.contains("not a valid ISO-8601 timestamp") })
    }

    func testHealthFailureAndDirectoryFailureAreBothSurfaced() {
        let failure = ProbeFailure.unreachable(message: "Could not connect to the coordinator.")
        let status = evaluator.evaluate(
            health: .failure(failure),
            directory: .failure(.timedOut),
            expectation: expectation,
            runnerRunning: true,
            checkedAt: now
        )
        XCTAssertEqual(status.health, .unreachable(failure))
        XCTAssertEqual(status.directory, .unavailable(.timedOut))
        XCTAssertEqual(status.registration.state, .unavailable)
        XCTAssertFalse(status.taskReadiness.isReady)
        XCTAssertEqual(status.taskReadiness.reasons.count, 2)
        XCTAssertTrue(status.taskReadiness.reasons[0].contains("health check failed"))
        XCTAssertTrue(status.taskReadiness.reasons[1].contains("node directory request failed"))
    }

    func testUnhealthyCoordinatorBlocksReadyEvenWhenNodeLooksGood() {
        let status = evaluator.evaluate(
            health: .success(CoordinatorHealth(status: "degraded"), latencyMilliseconds: 1),
            directory: directory([node()]),
            expectation: expectation,
            runnerRunning: true,
            checkedAt: now
        )
        XCTAssertEqual(status.health, .unhealthy(status: "degraded", latencyMilliseconds: 1))
        XCTAssertFalse(status.taskReadiness.isReady)
        XCTAssertTrue(status.taskReadiness.reasons.contains { $0.contains("degraded") })
        XCTAssertTrue(status.registration.isSatisfied)
    }

    func testPicksConfiguredNodeAmongMany() {
        let status = evaluator.evaluate(
            health: healthy(),
            directory: directory([node(id: "N1", harness: "claude"), node(), node(id: "N4")]),
            expectation: expectation,
            runnerRunning: true,
            checkedAt: now
        )
        XCTAssertEqual(status.registration.node?.nodeID, "N3")
        XCTAssertTrue(status.taskReadiness.isReady)
        XCTAssertEqual(status.nodes.count, 3)
    }

    func testInitialStatusIsUnknown() {
        let status = ConsoleStatus.initial(expectation: expectation)
        XCTAssertEqual(status.health, .unknown)
        XCTAssertEqual(status.directory, .unknown)
        XCTAssertEqual(status.registration.state, .unknown)
        XCTAssertEqual(status.taskReadiness, .unknown)
        XCTAssertNil(status.checkedAt)
        XCTAssertTrue(status.nodes.isEmpty)
    }
}
