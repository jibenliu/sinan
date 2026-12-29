import Foundation
import XCTest
@testable import NodeConsoleCore

// MARK: - Tolerant decoding of the additive P1 metadata

final class HostDirectoryDecodingTests: XCTestCase {
    private let decoder = JSONDecoder()

    func testDecodesActiveHostManagedDirectoryProjectAndNodeHostMetadata() throws {
        let json = """
        {
          "nodes": [
            {
              "nodeId": "N3",
              "capabilityRef": "K1",
              "lastSeen": "2026-12-23T04:00:00Z",
              "availableActions": ["write", "read"],
              "environment": {"harness": "codex", "deviceVersion": "node-2.0"},
              "host": {
                "hostId": "host-test",
                "hostLabel": "test-machine",
                "sourceLabel": "demo",
                "kind": "git",
                "futureField": true
              }
            }
          ],
          "project": {
            "projectId": "P9",
            "registered": true,
            "removed": false,
            "kind": "git",
            "hostId": "host-test",
            "hostLabel": "test-machine",
            "workerNodeId": "N3"
          }
        }
        """
        let page = try decoder.decode(NodeDirectoryPage.self, from: Data(json.utf8))
        XCTAssertEqual(page.nodes.count, 1)
        XCTAssertEqual(page.nodes[0].nodeID, "N3")
        XCTAssertEqual(page.nodes[0].host, NodeHostMetadata(
            hostId: "host-test",
            hostLabel: "test-machine",
            sourceLabel: "demo",
            kind: "git"
        ))
        XCTAssertEqual(page.project, NodeProjectRegistration(
            projectId: "P9",
            registered: true,
            removed: false,
            kind: "git",
            hostId: "host-test",
            hostLabel: "test-machine",
            workerNodeId: "N3"
        ))
        XCTAssertEqual(page.project?.registered, true)
        XCTAssertEqual(page.project?.removed, false)
    }

    func testDecodesLegacyUnregisteredProjectMetadata() throws {
        let json = #"{"nodes":[],"project":{"projectId":"P9","registered":false,"removed":false,"kind":"unknown"}}"#
        let page = try decoder.decode(NodeDirectoryPage.self, from: Data(json.utf8))
        XCTAssertTrue(page.nodes.isEmpty)
        XCTAssertEqual(page.project?.projectId, "P9")
        XCTAssertEqual(page.project?.registered, false)
        XCTAssertEqual(page.project?.removed, false)
        XCTAssertEqual(page.project?.kind, "unknown")
        XCTAssertNil(page.project?.hostId)
        XCTAssertNil(page.project?.hostLabel)
        XCTAssertNil(page.project?.workerNodeId)
    }

    func testDecodesRemovedProjectMetadataAndNoHostDetails() throws {
        let json = #"{"nodes":[],"project":{"projectId":"P9","registered":false,"removed":true,"kind":"git"}}"#
        let page = try decoder.decode(NodeDirectoryPage.self, from: Data(json.utf8))
        XCTAssertEqual(page.project?.projectId, "P9")
        XCTAssertEqual(page.project?.registered, false)
        XCTAssertEqual(page.project?.removed, true)
        XCTAssertEqual(page.project?.kind, "git")
        XCTAssertNil(page.project?.hostId)
        XCTAssertNil(page.project?.hostLabel)
        XCTAssertNil(page.project?.workerNodeId)
    }

    func testDecodesOldPayloadWithoutProjectOrHostMetadata() throws {
        let json = """
        {"nodes":[{"nodeId":"N3","capabilityRef":"K1","lastSeen":"2026-12-23T04:00:00Z","availableActions":["write"],"environment":{"harness":"codex"}}]}
        """
        let page = try decoder.decode(NodeDirectoryPage.self, from: Data(json.utf8))
        XCTAssertNil(page.project, "an older coordinator omits project metadata")
        XCTAssertNil(page.nodes[0].host, "an older coordinator omits node host metadata")
        XCTAssertEqual(page.nodes[0].reportedHarness, "codex")
    }

    func testMalformedAdditiveMetadataDoesNotBreakRequiredDirectoryFields() throws {
        // `project` is not an object at all: treated as absent.
        let nonObjectProject = try decoder.decode(
            NodeDirectoryPage.self,
            from: Data(#"{"nodes":[],"project":"oops"}"#.utf8)
        )
        XCTAssertNil(nonObjectProject.project)

        // Individual malformed fields fall back to safe defaults; nodes still decode.
        let json = """
        {
          "nodes": [
            {
              "nodeId": "N3",
              "capabilityRef": "K1",
              "lastSeen": "2026-12-23T04:00:00Z",
              "availableActions": ["write"],
              "host": {"hostId": 42, "hostLabel": ["test-machine"], "sourceLabel": "demo"}
            },
            {
              "nodeId": "N4",
              "capabilityRef": "K1",
              "lastSeen": "2026-12-23T04:00:01Z",
              "availableActions": [],
              "host": "not-an-object"
            }
          ],
          "project": {
            "projectId": 7,
            "registered": "yes",
            "removed": 1,
            "kind": 5,
            "hostId": false,
            "hostLabel": {"label": "test-machine"},
            "workerNodeId": []
          }
        }
        """
        let page = try decoder.decode(NodeDirectoryPage.self, from: Data(json.utf8))
        XCTAssertEqual(page.nodes.map(\.nodeID), ["N3", "N4"])
        XCTAssertNil(page.nodes[1].host)
        let host = try XCTUnwrap(page.nodes[0].host)
        XCTAssertNil(host.hostId)
        XCTAssertNil(host.hostLabel)
        XCTAssertEqual(host.sourceLabel, "demo")
        let project = try XCTUnwrap(page.project)
        XCTAssertNil(project.projectId)
        XCTAssertFalse(project.registered)
        XCTAssertFalse(project.removed)
        XCTAssertNil(project.kind)
        XCTAssertNil(project.hostId)
        XCTAssertNil(project.hostLabel)
        XCTAssertNil(project.workerNodeId)
    }

    func testDirectoryPayloadStillRequiresNodesArray() {
        let missingNodes = #"{"project":{"projectId":"P9","registered":true},"items":[]}"#
        XCTAssertThrowsError(try decoder.decode(NodeDirectoryPage.self, from: Data(missingNodes.utf8)))
    }
}
