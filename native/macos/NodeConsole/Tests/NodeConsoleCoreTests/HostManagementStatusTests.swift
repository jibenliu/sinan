import Foundation
import XCTest
@testable import NodeConsoleCore

// MARK: - Evaluator status exposure

final class CoordinatorHostManagedStatusTests: NodeConsoleTestCase {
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
        lastSeen: Date? = nil,
        host: NodeHostMetadata? = nil
    ) -> DirectoryNode {
        DirectoryNode(
            nodeID: id,
            capabilityRef: capability,
            lastSeen: iso(lastSeen ?? now.addingTimeInterval(-5)),
            availableActions: actions,
            environment: harness.map { NodeEnvironment(harness: $0, deviceVersion: "node-2.0") },
            host: host
        )
    }

    private func healthy() -> ProbeResult<CoordinatorHealth> {
        .success(CoordinatorHealth(status: "ok"), latencyMilliseconds: 4.2)
    }

    private func directory(
        _ nodes: [DirectoryNode],
        project: NodeProjectRegistration? = nil
    ) -> ProbeResult<NodeDirectoryPage> {
        .success(NodeDirectoryPage(nodes: nodes, project: project), latencyMilliseconds: 6.5)
    }

    private func activeRegistration() -> NodeProjectRegistration {
        NodeProjectRegistration(
            projectId: "P9",
            registered: true,
            removed: false,
            kind: "git",
            hostId: "host-test",
            hostLabel: "test-machine",
            workerNodeId: "N3"
        )
    }

    private func legacyRegistration() -> NodeProjectRegistration {
        NodeProjectRegistration(
            projectId: "P9",
            registered: false,
            removed: false,
            kind: "unknown"
        )
    }

    private func removedRegistration() -> NodeProjectRegistration {
        NodeProjectRegistration(
            projectId: "P9",
            registered: false,
            removed: true,
            kind: "git"
        )
    }

    private func hostMetadata() -> NodeHostMetadata {
        NodeHostMetadata(
            hostId: "host-test",
            hostLabel: "test-machine",
            sourceLabel: "demo",
            kind: "git"
        )
    }

    func testActiveHostManagedProjectIsExposedAndNeverTaskReady() throws {
        let status = evaluator.evaluate(
            health: healthy(),
            directory: directory([node()], project: activeRegistration()),
            expectation: expectation,
            runnerRunning: true,
            checkedAt: now
        )
        XCTAssertTrue(status.isHostManaged)
        XCTAssertEqual(status.hostManagedProject?.reason, .registered)
        XCTAssertEqual(status.hostManagedProject?.projectID, "P9")
        XCTAssertEqual(status.hostManagedProject?.hostID, "host-test")
        XCTAssertEqual(status.hostManagedProject?.hostLabel, "test-machine")
        XCTAssertEqual(status.hostManagedProject?.workerNodeID, "N3")
        XCTAssertEqual(status.projectRegistration, activeRegistration())
        // Health and node-registration behavior is unchanged.
        XCTAssertEqual(status.health, .healthy(status: "ok", latencyMilliseconds: 4.2))
        XCTAssertEqual(status.registration.state, .registered)
        XCTAssertTrue(status.registration.isSatisfied)
        // Task-ready refuses Host-managed projects with an explicit reason.
        XCTAssertFalse(status.taskReadiness.isReady)
        let reasons = status.taskReadiness.reasons
        XCTAssertEqual(reasons.count, 1, "reasons: \(reasons)")
        XCTAssertTrue(reasons[0].contains("Project P9 is Host-managed"))
        XCTAssertTrue(reasons[0].contains("legacy single-runner"))
        XCTAssertTrue(reasons[0].contains("Web console"))
        XCTAssertTrue(reasons[0].contains("python -m node.host"))

        let message = try XCTUnwrap(status.hostManagedMessage)
        XCTAssertTrue(message.contains("Project P9 is managed by Host \"test-machine\""))
        XCTAssertTrue(message.contains("does not manage Host projects, project profiles, workspace modes, delivery profiles or output directories"))
        XCTAssertTrue(message.contains("Web console"))
        XCTAssertTrue(message.contains("node.host"))
    }

    func testOfflineHostWorkerWithEmptyDirectoryIsStillClassifiedHostManaged() {
        let status = evaluator.evaluate(
            health: healthy(),
            directory: directory([], project: activeRegistration()),
            expectation: expectation,
            runnerRunning: false,
            checkedAt: now
        )
        XCTAssertTrue(status.isHostManaged)
        XCTAssertEqual(status.hostManagedProject?.reason, .registered)
        XCTAssertTrue(status.nodes.isEmpty)
        XCTAssertEqual(status.registration.state, .notRegistered)
        let reasons = status.taskReadiness.reasons
        XCTAssertTrue(reasons.contains { $0.contains("Host-managed project P9") && $0.contains("offline") }, "reasons: \(reasons)")
        XCTAssertTrue(reasons.contains { $0.contains("legacy single-runner") })
        XCTAssertTrue(reasons.contains { $0.contains("runner is not running") })
        XCTAssertFalse(reasons.contains { $0.contains("self-registers") })
        XCTAssertFalse(status.taskReadiness.isReady)
    }

    func testRemovedHostProjectIsExposedAndNeverTaskReady() throws {
        let status = evaluator.evaluate(
            health: healthy(),
            directory: directory([], project: removedRegistration()),
            expectation: expectation,
            runnerRunning: true,
            checkedAt: now
        )
        XCTAssertTrue(status.isHostManaged)
        XCTAssertEqual(status.hostManagedProject?.reason, .removed)
        XCTAssertEqual(status.hostManagedProject?.isRemoved, true)
        XCTAssertEqual(status.projectRegistration?.removed, true)
        XCTAssertFalse(status.taskReadiness.isReady)
        let reasons = status.taskReadiness.reasons
        XCTAssertTrue(reasons.contains { $0.contains("was removed from its Host") }, "reasons: \(reasons)")
        XCTAssertTrue(reasons.contains { $0.contains("tombstone") && $0.contains("legacy single-runner") })
        XCTAssertFalse(reasons.contains { $0.contains("self-registers") })
        let message = try XCTUnwrap(status.hostManagedMessage)
        XCTAssertTrue(message.contains("removed Host project (tombstone"))
        XCTAssertTrue(message.contains("Web console"))
        XCTAssertTrue(message.contains("node.host"))
    }

    func testLegacyUnregisteredProjectPreservesHealthRegistrationAndTaskReady() {
        let status = evaluator.evaluate(
            health: healthy(),
            directory: directory([node()], project: legacyRegistration()),
            expectation: expectation,
            runnerRunning: true,
            checkedAt: now
        )
        XCTAssertFalse(status.isHostManaged)
        XCTAssertNil(status.hostManagedProject)
        XCTAssertNil(status.hostManagedMessage)
        XCTAssertEqual(status.projectRegistration, legacyRegistration())
        XCTAssertEqual(status.health, .healthy(status: "ok", latencyMilliseconds: 4.2))
        XCTAssertEqual(status.registration.state, .registered)
        XCTAssertTrue(status.registration.issues.isEmpty)
        XCTAssertEqual(status.taskReadiness, .ready)
    }

    func testOldPayloadWithoutMetadataPreservesTaskReady() {
        let status = evaluator.evaluate(
            health: healthy(),
            directory: directory([node()], project: nil),
            expectation: expectation,
            runnerRunning: true,
            checkedAt: now
        )
        XCTAssertFalse(status.isHostManaged)
        XCTAssertNil(status.hostManagedProject)
        XCTAssertNil(status.projectRegistration)
        XCTAssertEqual(status.taskReadiness, .ready)
    }

    func testConfiguredNodeHostMetadataFallbackBlocksTaskReady() throws {
        let status = evaluator.evaluate(
            health: healthy(),
            directory: directory([node(host: hostMetadata())], project: nil),
            expectation: expectation,
            runnerRunning: true,
            checkedAt: now
        )
        XCTAssertTrue(status.isHostManaged)
        XCTAssertEqual(status.hostManagedProject?.reason, .nodeHostMetadata)
        XCTAssertEqual(status.hostManagedProject?.hostLabel, "test-machine")
        XCTAssertEqual(status.hostManagedProject?.hostID, "host-test")
        XCTAssertEqual(status.hostManagedProject?.sourceLabel, "demo")
        XCTAssertEqual(status.hostManagedProject?.workerNodeID, "N3")
        XCTAssertEqual(status.registration.state, .registered)
        XCTAssertTrue(status.registration.isSatisfied)
        XCTAssertFalse(status.taskReadiness.isReady)
        XCTAssertEqual(status.taskReadiness.reasons.count, 1, "reasons: \(status.taskReadiness.reasons)")
        XCTAssertTrue(status.taskReadiness.reasons[0].contains("bound to Host"))
        let message = try XCTUnwrap(status.hostManagedMessage)
        XCTAssertTrue(message.contains("Node N3 is bound to Host \"test-machine\""))
        XCTAssertTrue(message.contains("for project P9"))
        XCTAssertTrue(message.contains("project label \"demo\""))
    }

    func testRegisteredProjectStillSurfacesNodeCompatibilityIssues() {
        let status = evaluator.evaluate(
            health: healthy(),
            directory: directory([node(capability: "K2", harness: "claude")], project: activeRegistration()),
            expectation: expectation,
            runnerRunning: true,
            checkedAt: now
        )
        XCTAssertTrue(status.isHostManaged)
        XCTAssertFalse(status.registration.isSatisfied)
        let reasons = status.taskReadiness.reasons
        XCTAssertTrue(reasons.contains { $0.contains("Harness mismatch") }, "reasons: \(reasons)")
        XCTAssertTrue(reasons.contains { $0.contains("Capability mismatch") })
        XCTAssertTrue(reasons.contains { $0.contains("legacy single-runner") })
    }

    func testDirectoryFailureAndInitialStateAreNotClassifiedHostManaged() {
        let unavailable = evaluator.evaluate(
            health: healthy(),
            directory: .failure(.timedOut),
            expectation: expectation,
            runnerRunning: true,
            checkedAt: now
        )
        XCTAssertFalse(unavailable.isHostManaged)
        XCTAssertNil(unavailable.hostManagedProject)
        XCTAssertNil(unavailable.projectRegistration)
        XCTAssertNil(unavailable.hostManagedMessage)
        XCTAssertEqual(unavailable.registration.state, .unavailable)
        XCTAssertFalse(unavailable.taskReadiness.isReady)
        XCTAssertTrue(unavailable.taskReadiness.reasons.contains { $0.contains("Project node directory request failed") })

        let initial = ConsoleStatus.initial(expectation: expectation)
        XCTAssertFalse(initial.isHostManaged)
        XCTAssertNil(initial.hostManagedProject)
        XCTAssertNil(initial.projectRegistration)
        XCTAssertNil(initial.hostManagedMessage)
    }
}

// MARK: - Pure runner-start policy

final class RunnerStartPolicyTests: NodeConsoleTestCase {
    private let now = Date(timeIntervalSince1970: 1_800_000_000)
    private let policy = RunnerStartPolicy()
    private let evaluator = CoordinatorStatusEvaluator()
    private let expectation = NodeExpectation(
        nodeID: "N3",
        projectID: "P9",
        capabilityRef: "K1",
        harness: .codex,
        staleAfter: 45
    )

    private func iso(_ date: Date) -> String {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        return formatter.string(from: date)
    }

    private func node(host: NodeHostMetadata? = nil) -> DirectoryNode {
        DirectoryNode(
            nodeID: "N3",
            capabilityRef: "K1",
            lastSeen: iso(now.addingTimeInterval(-5)),
            availableActions: ["write", "read"],
            environment: NodeEnvironment(harness: "codex"),
            host: host
        )
    }

    private func healthy() -> ProbeResult<CoordinatorHealth> {
        .success(CoordinatorHealth(status: "ok"), latencyMilliseconds: 4.2)
    }

    private func activeRegistration() -> NodeProjectRegistration {
        NodeProjectRegistration(
            projectId: "P9",
            registered: true,
            removed: false,
            kind: "git",
            hostId: "host-test",
            hostLabel: "test-machine",
            workerNodeId: "N3"
        )
    }

    private func status(
        project: NodeProjectRegistration?,
        nodes: [DirectoryNode]? = nil,
        runnerRunning: Bool = true
    ) -> ConsoleStatus {
        evaluator.evaluate(
            health: healthy(),
            directory: .success(
                NodeDirectoryPage(nodes: nodes ?? [node()], project: project),
                latencyMilliseconds: 6.5
            ),
            expectation: expectation,
            runnerRunning: runnerRunning,
            checkedAt: now
        )
    }

    func testAllowsUnknownAndLegacyStatuses() {
        let initial = ConsoleStatus.initial(expectation: expectation)
        XCTAssertEqual(policy.evaluate(status: initial), .allowed)
        XCTAssertTrue(policy.evaluate(status: initial).isAllowed)
        XCTAssertNil(policy.evaluate(status: initial).refusalMessage)
        XCTAssertNil(policy.evaluate(status: initial).project)

        let legacy = status(project: NodeProjectRegistration(
            projectId: "P9",
            registered: false,
            removed: false,
            kind: "unknown"
        ))
        XCTAssertEqual(policy.evaluate(status: legacy), .allowed)

        let oldPayload = status(project: nil)
        XCTAssertEqual(policy.evaluate(status: oldPayload), .allowed)

        let unavailable = evaluator.evaluate(
            health: healthy(),
            directory: .failure(.unreachable(message: "offline")),
            expectation: expectation,
            runnerRunning: false,
            checkedAt: now
        )
        XCTAssertEqual(policy.evaluate(status: unavailable), .allowed)
    }

    func testRefusesActiveRemovedAndNodeHostFallbackStatuses() throws {
        let active = status(project: activeRegistration())
        let activeVerdict = policy.evaluate(status: active)
        XCTAssertFalse(activeVerdict.isAllowed)
        XCTAssertEqual(activeVerdict.project?.reason, .registered)
        XCTAssertEqual(activeVerdict.refusalMessage, active.hostManagedMessage)
        XCTAssertTrue(try XCTUnwrap(activeVerdict.refusalMessage).contains("Web console"))

        let removed = status(
            project: NodeProjectRegistration(
                projectId: "P9",
                registered: false,
                removed: true,
                kind: "git"
            ),
            nodes: []
        )
        let removedVerdict = policy.evaluate(status: removed)
        XCTAssertFalse(removedVerdict.isAllowed)
        XCTAssertEqual(removedVerdict.project?.reason, .removed)
        XCTAssertEqual(removedVerdict.refusalMessage, removed.hostManagedMessage)

        let fallback = status(
            project: nil,
            nodes: [node(host: NodeHostMetadata(
                hostId: "host-test",
                hostLabel: "test-machine",
                sourceLabel: "demo",
                kind: "git"
            ))]
        )
        let fallbackVerdict = policy.evaluate(status: fallback)
        XCTAssertFalse(fallbackVerdict.isAllowed)
        XCTAssertEqual(fallbackVerdict.project?.reason, .nodeHostMetadata)
        XCTAssertEqual(fallbackVerdict.refusalMessage, fallback.hostManagedMessage)
        XCTAssertTrue(try XCTUnwrap(fallbackVerdict.refusalMessage).contains("bound to Host"))
    }

    func testEvaluatePageMatchesEvaluatorDecision() throws {
        let activePage = NodeDirectoryPage(nodes: [node()], project: activeRegistration())
        let verdict = policy.evaluate(page: activePage, expectation: expectation)
        XCTAssertFalse(verdict.isAllowed)
        XCTAssertEqual(verdict.project, HostManagementProjectFixture.active)
        XCTAssertEqual(
            verdict.refusalMessage,
            HostManagementPolicy.refusalMessage(for: try XCTUnwrap(verdict.project))
        )

        let legacyPage = NodeDirectoryPage(
            nodes: [node()],
            project: NodeProjectRegistration(
                projectId: "P9",
                registered: false,
                removed: false,
                kind: "unknown"
            )
        )
        XCTAssertEqual(policy.evaluate(page: legacyPage, expectation: expectation), .allowed)

        let oldPage = NodeDirectoryPage(nodes: [node()], project: nil)
        XCTAssertEqual(policy.evaluate(page: oldPage, expectation: expectation), .allowed)
    }
}

private enum HostManagementProjectFixture {
    static let active = HostManagedProject(
        projectID: "P9",
        kind: "git",
        hostID: "host-test",
        hostLabel: "test-machine",
        workerNodeID: "N3",
        reason: .registered
    )
}
