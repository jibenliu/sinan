import Foundation
import XCTest
@testable import NodeConsoleCore

// MARK: - Detection and policy helpers

final class HostManagementDetectorTests: XCTestCase {
    private let expectation = NodeExpectation(
        nodeID: "N3",
        projectID: "P9",
        capabilityRef: "K1",
        harness: .codex,
        staleAfter: 45
    )

    private func node(
        id: String = "N3",
        host: NodeHostMetadata? = nil
    ) -> DirectoryNode {
        DirectoryNode(
            nodeID: id,
            capabilityRef: "K1",
            lastSeen: "2026-12-23T04:00:00Z",
            availableActions: ["write", "read"],
            environment: NodeEnvironment(harness: "codex"),
            host: host
        )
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

    func testActiveHostRegistrationIsDetectedEvenWhenWorkerIsOffline() {
        let page = NodeDirectoryPage(nodes: [], project: activeRegistration())
        let detected = HostManagementDetector.detect(page: page, expectation: expectation)
        XCTAssertEqual(detected?.reason, .registered)
        XCTAssertEqual(detected?.projectID, "P9")
        XCTAssertEqual(detected?.kind, "git")
        XCTAssertEqual(detected?.hostID, "host-test")
        XCTAssertEqual(detected?.hostLabel, "test-machine")
        XCTAssertEqual(detected?.workerNodeID, "N3")
        XCTAssertEqual(detected?.isRemoved, false)
        XCTAssertEqual(detected?.sourceLabel, nil)
    }

    func testRemovedProjectIsDetectedAsHostManagedTombstone() {
        let page = NodeDirectoryPage(nodes: [], project: removedRegistration())
        let detected = HostManagementDetector.detect(page: page, expectation: expectation)
        XCTAssertEqual(detected?.reason, .removed)
        XCTAssertEqual(detected?.projectID, "P9")
        XCTAssertEqual(detected?.isRemoved, true)
        XCTAssertEqual(detected?.kind, "git")
        XCTAssertNil(detected?.hostID)
    }

    func testLegacyUnregisteredProjectIsNotHostManaged() {
        let page = NodeDirectoryPage(nodes: [node()], project: legacyRegistration())
        XCTAssertNil(HostManagementDetector.detect(page: page, expectation: expectation))
    }

    func testOldCoordinatorPayloadWithoutMetadataIsNotHostManaged() {
        let page = NodeDirectoryPage(nodes: [node()], project: nil)
        XCTAssertNil(HostManagementDetector.detect(page: page, expectation: expectation))
    }

    func testConfiguredNodeHostMetadataIsFallbackForOlderCoordinator() {
        let page = NodeDirectoryPage(nodes: [node(host: hostMetadata())], project: nil)
        let detected = HostManagementDetector.detect(page: page, expectation: expectation)
        XCTAssertEqual(detected?.reason, .nodeHostMetadata)
        XCTAssertEqual(detected?.projectID, "P9")
        XCTAssertEqual(detected?.hostID, "host-test")
        XCTAssertEqual(detected?.hostLabel, "test-machine")
        XCTAssertEqual(detected?.sourceLabel, "demo")
        XCTAssertEqual(detected?.workerNodeID, "N3")
        XCTAssertEqual(detected?.kind, "git")
    }

    func testHostMetadataOnAnotherNodeDoesNotTriggerFallback() {
        let page = NodeDirectoryPage(
            nodes: [node(id: "N1", host: hostMetadata()), node(id: "N3", host: nil)],
            project: nil
        )
        XCTAssertNil(
            HostManagementDetector.detect(page: page, expectation: expectation),
            "Only the configured node's host metadata is a fallback signal"
        )
    }

    func testActiveRegistrationTakesPrecedenceOverNodeHostAndFillsMissingHostFields() {
        let partial = NodeProjectRegistration(
            projectId: "P9",
            registered: true,
            removed: false,
            kind: nil,
            hostId: nil,
            hostLabel: nil,
            workerNodeId: nil
        )
        let page = NodeDirectoryPage(nodes: [node(host: hostMetadata())], project: partial)
        let detected = HostManagementDetector.detect(page: page, expectation: expectation)
        XCTAssertEqual(detected?.reason, .registered)
        XCTAssertEqual(detected?.hostID, "host-test")
        XCTAssertEqual(detected?.hostLabel, "test-machine")
        XCTAssertEqual(detected?.sourceLabel, "demo")
        XCTAssertEqual(detected?.kind, "git")
        XCTAssertEqual(detected?.workerNodeID, "N3")
    }

    func testRegistrationProjectIDFallsBackToConfiguredProject() {
        let registration = NodeProjectRegistration(
            projectId: nil,
            registered: true,
            removed: false
        )
        let page = NodeDirectoryPage(nodes: [], project: registration)
        let detected = HostManagementDetector.detect(page: page, expectation: expectation)
        XCTAssertEqual(detected?.projectID, "P9")
    }
}

final class HostManagementPolicyTests: XCTestCase {
    private func activeProject() -> HostManagedProject {
        HostManagedProject(
            projectID: "P9",
            kind: "git",
            hostID: "host-test",
            hostLabel: "test-machine",
            workerNodeID: "N3",
            reason: .registered
        )
    }

    private func removedProject() -> HostManagedProject {
        HostManagedProject(
            projectID: "P9",
            kind: "git",
            reason: .removed
        )
    }

    private func fallbackProject() -> HostManagedProject {
        HostManagedProject(
            projectID: "P9",
            kind: "git",
            hostID: "host-test",
            hostLabel: "test-machine",
            workerNodeID: "N3",
            sourceLabel: "demo",
            reason: .nodeHostMetadata
        )
    }

    func testActiveRefusalMessageNamesProjectHostAndDirectsToHostAndWebConsole() {
        let message = HostManagementPolicy.refusalMessage(for: activeProject())
        XCTAssertTrue(message.contains("Project P9 is managed by Host \"test-machine\" (id: host-test)"))
        XCTAssertTrue(message.contains("worker node N3"))
        XCTAssertTrue(message.contains("legacy single-runner supervisor"))
        XCTAssertTrue(message.contains("does not manage Host projects, project profiles, workspace modes, delivery profiles or output directories"))
        XCTAssertTrue(message.contains("will not start a runner"))
        XCTAssertTrue(message.contains("Keep the Host worker running"))
        XCTAssertTrue(message.contains("Web console"))
        XCTAssertTrue(message.contains("uv run python -m node.host run"))
    }

    func testRemovedRefusalMessageExplainsTombstoneAndNextSteps() {
        let message = HostManagementPolicy.refusalMessage(for: removedProject())
        XCTAssertTrue(message.contains("Project P9 is a removed Host project (tombstone; last known kind: git)"))
        XCTAssertTrue(message.contains("legacy single-runner supervisor"))
        XCTAssertTrue(message.contains("Web console"))
        XCTAssertTrue(message.contains("uv run python -m node.host project add"))
    }

    func testNodeHostFallbackRefusalMessageNamesNodeHostAndProjectLabel() {
        let message = HostManagementPolicy.refusalMessage(for: fallbackProject())
        XCTAssertTrue(message.contains("Node N3 is bound to Host \"test-machine\" (id: host-test) for project P9"))
        XCTAssertTrue(message.contains("project label \"demo\""))
        XCTAssertTrue(message.contains("legacy single-runner supervisor"))
        XCTAssertTrue(message.contains("Web console"))
        XCTAssertTrue(message.contains("uv run python -m node.host run"))
    }

    func testMessagesHandleMissingHostDetailsGracefully() {
        let active = HostManagedProject(projectID: "P9", reason: .registered)
        let activeMessage = HostManagementPolicy.refusalMessage(for: active)
        XCTAssertTrue(activeMessage.contains("Project P9 is managed by a Host."))
        XCTAssertFalse(activeMessage.contains("Host \""))

        let fallback = HostManagedProject(projectID: "P9", reason: .nodeHostMetadata)
        let fallbackMessage = HostManagementPolicy.refusalMessage(for: fallback)
        XCTAssertTrue(fallbackMessage.contains("The configured node is bound to a Host for project P9"))
        XCTAssertTrue(fallbackMessage.contains("legacy single-runner supervisor"))
    }

    func testHostDescriptionHandlesLabelOnlyIdOnlyAndDuplicateValues() {
        let labelOnly = HostManagedProject(
            projectID: "P9",
            hostLabel: "only-label",
            reason: .registered
        )
        let labelOnlyMessage = HostManagementPolicy.refusalMessage(for: labelOnly)
        XCTAssertTrue(labelOnlyMessage.contains("Host \"only-label\""))
        XCTAssertFalse(labelOnlyMessage.contains("id:"))

        let idOnly = HostManagedProject(
            projectID: "P9",
            hostID: "only-id",
            reason: .registered
        )
        let idOnlyMessage = HostManagementPolicy.refusalMessage(for: idOnly)
        XCTAssertTrue(idOnlyMessage.contains("managed by Host only-id"))

        let same = HostManagedProject(
            projectID: "P9",
            hostID: "host-test",
            hostLabel: "host-test",
            reason: .registered
        )
        let sameMessage = HostManagementPolicy.refusalMessage(for: same)
        XCTAssertTrue(sameMessage.contains("Host \"host-test\""))
        XCTAssertFalse(sameMessage.contains("id:"))
    }

    func testBannerTitlesDistinguishHostManagedRemovedAndFallback() {
        XCTAssertTrue(HostManagementPolicy.bannerTitle(for: activeProject()).contains("Host-managed project"))
        XCTAssertTrue(HostManagementPolicy.bannerTitle(for: removedProject()).contains("Removed Host project"))
        XCTAssertTrue(HostManagementPolicy.bannerTitle(for: fallbackProject()).contains("Host-bound node"))
        for project in [activeProject(), removedProject(), fallbackProject()] {
            XCTAssertTrue(HostManagementPolicy.bannerTitle(for: project).contains("legacy runner blocked"))
        }
    }

    func testShortReasonDistinguishesStates() {
        let active = HostManagementPolicy.shortReason(for: activeProject())
        XCTAssertTrue(active.contains("Project P9 is Host-managed by Host \"test-machine\" (id: host-test), worker node N3"))
        XCTAssertTrue(active.contains("legacy single-runner"))
        XCTAssertTrue(active.contains("python -m node.host"))

        let removed = HostManagementPolicy.shortReason(for: removedProject())
        XCTAssertTrue(removed.contains("removed Host project (tombstone)"))
        XCTAssertTrue(removed.contains("legacy single-runner"))

        let fallback = HostManagementPolicy.shortReason(for: fallbackProject())
        XCTAssertTrue(fallback.contains("Node N3 in project P9 is bound to Host \"test-machine\""))
        XCTAssertTrue(fallback.contains("legacy single-runner"))
    }

    func testDescribeReportsHowHostManagedWasDetected() {
        let active = HostManagementPolicy.describe(activeProject())
        XCTAssertTrue(active.contains("active Host registration"))
        XCTAssertTrue(active.contains("Host \"test-machine\" (id: host-test)"))
        XCTAssertTrue(active.contains("worker node N3"))

        let removed = HostManagementPolicy.describe(removedProject())
        XCTAssertTrue(removed.contains("removed Host project (tombstone"))
        XCTAssertTrue(removed.contains("last known kind: git"))

        let fallback = HostManagementPolicy.describe(fallbackProject())
        XCTAssertTrue(fallback.contains("configured node carries Host metadata"))
        XCTAssertTrue(fallback.contains("project label \"demo\""))
    }

    func testRegistrationSummaryCoversActiveLegacyRemovedAndAbsent() {
        let active = HostManagementPolicy.registrationSummary(NodeProjectRegistration(
            projectId: "P9",
            registered: true,
            removed: false,
            kind: "git",
            hostId: "host-test",
            hostLabel: "test-machine",
            workerNodeId: "N3"
        ))
        XCTAssertTrue(active.hasPrefix("HOST-MANAGED — "))
        XCTAssertTrue(active.contains("registered=true"))
        XCTAssertTrue(active.contains("removed=false"))
        XCTAssertTrue(active.contains("kind=git"))
        XCTAssertTrue(active.contains("hostLabel=\"test-machine\""))
        XCTAssertTrue(active.contains("hostId=host-test"))
        XCTAssertTrue(active.contains("workerNodeId=N3"))

        let legacy = HostManagementPolicy.registrationSummary(NodeProjectRegistration(
            projectId: "P9",
            registered: false,
            removed: false,
            kind: "unknown"
        ))
        XCTAssertTrue(legacy.hasPrefix("legacy/unregistered — "))
        XCTAssertTrue(legacy.contains("registered=false"))
        XCTAssertTrue(legacy.contains("removed=false"))
        XCTAssertTrue(legacy.contains("kind=unknown"))

        let removed = HostManagementPolicy.registrationSummary(NodeProjectRegistration(
            projectId: "P9",
            registered: false,
            removed: true,
            kind: "git"
        ))
        XCTAssertTrue(removed.hasPrefix("HOST-MANAGED (removed) — "))
        XCTAssertTrue(removed.contains("removed=true"))

        let absent = HostManagementPolicy.registrationSummary(nil)
        XCTAssertTrue(absent.contains("not reported by the coordinator"))
    }
}
