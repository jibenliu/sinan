import XCTest
@testable import NodeClientCore

final class ProjectToolTests: XCTestCase {
    private func node(_ name: String? = "dsh", actions: [String] = ["read"], online: Bool? = true) -> NodeInfo {
        NodeInfo(nodeId: "N3", capabilityRef: "K1", lastSeen: "", online: online,
                 availableActions: actions, environment: NodeEnvironmentInfo(harness: name))
    }

    private func draft() -> TaskCreateDraft {
        var draft = TaskCreateDraft.sample(projectID: "P9", nodeID: "N3", harness: "dsh")
        draft.selectNode(node())
        draft.mode = "READ_ONLY"
        var goal = GoalText.sample()
        goal.allow = []
        draft.goalText = GoalText.prettyJSON(goal)
        return draft
    }

    func testToolIsExplicitAndBoundToOneProjectAndNode() throws {
        var request = TaskCreateDraft.sample(projectID: "P9")
        request.selectNode(node("other-tool", actions: ["write"]))
        XCTAssertTrue(request.harness.isEmpty)
        XCTAssertThrowsError(try TaskCreatePlanner.prepare(request))
        request.harness = "codex"
        XCTAssertThrowsError(try TaskCreatePlanner.prepare(request))
        request.harness = "other-tool"
        let prepared = try TaskCreatePlanner.prepare(request)
        XCTAssertFalse(NodeClientAPI.validateCreateRequest(prepared.request).isEmpty)
        XCTAssertTrue(NodeClientAPI.validateCreateRequest(prepared.request, tool: request.executionTool).isEmpty)
        request.projectId = "P10"
        XCTAssertThrowsError(try TaskCreatePlanner.prepare(request))
        request.projectId = "P9"
        request.nodeId = "N4"
        XCTAssertThrowsError(try TaskCreatePlanner.prepare(request))
    }

    func testInvalidOrUnavailableNodesNeverFallBackToLegacyTool() {
        for invalid in [node(nil), node(""), node("bad/name"), node("codex", actions: []),
                        node("codex", online: false), node("codex", online: nil)] {
            var request = TaskCreateDraft.sample(harness: "codex")
            request.selectNode(invalid)
            XCTAssertNil(request.executionTool)
            XCTAssertThrowsError(try TaskCreatePlanner.prepare(request))
        }
    }

    func testReadOnlyCannotGrantWritePermission() throws {
        var request = draft()
        XCTAssertTrue(TaskCreatePlanner.validate(request).isEmpty)
        for mode in ["MANAGED_WRITE", "IMPLEMENT", "unknown"] {
            request.mode = mode
            XCTAssertThrowsError(try TaskCreatePlanner.prepare(request))
        }
        request.mode = "READ_ONLY"
        request.goalText = GoalText.prettyJSON(GoalText.sample())
        XCTAssertTrue(TaskCreatePlanner.validate(request).contains(TaskCreatePlanner.readOnlyMessage))
        XCTAssertThrowsError(try TaskCreatePlanner.prepare(request))
    }

    private let worker = #"{"nodeId":"N3","capabilityRef":"K1","online":true,"environment":{"harness":"dsh"},"availableActions":["read"]}"#

    private func service(_ transport: MockTransport) -> TaskQueryService {
        let api = NodeClientAPI(configuration: makeDevConfiguration(), identity: .dev(actor: "actor:U7"), transport: transport)
        return TaskQueryService(api: api)
    }

    func testDirectoryRecheckedBeforeSingleCreate() async throws {
        let transport = MockTransport(routes: [
            "GET /api/v1/projects/P9/nodes": jsonResponse(json: #"{"nodes":[\#(worker)]}"#),
            "POST /api/v1/tasks": jsonResponse(status: 201, json: #"{"taskId":"T1","goalVersion":"1","taskRev":"1","phase":"QUEUED","commandId":"C1"}"#)
        ])
        let created = try await service(transport).createTask(draft())
        XCTAssertEqual(created.accepted.taskId, "T1")
        XCTAssertEqual(transport.requests.map(\.method), ["GET", "POST"])
        XCTAssertEqual(transport.requests.first?.queryItems, ["harness": "dsh", "requiredMode": "READ_ONLY"])
        let post = try XCTUnwrap(transport.requests.last)
        XCTAssertEqual(try post.decodeBody(TaskCreateRequest.self).harness, "dsh")
        XCTAssertFalse(String(decoding: post.body ?? Data(), as: UTF8.self).contains("executionTool"))
    }

    func testStaleDirectoryStopsBeforePost() async {
        let response = #"{"nodes":[\#(worker)]}"#
        for page in [response.replacingOccurrences(of: "true", with: "false"),
                     response.replacingOccurrences(of: "K1", with: "K2"),
                     response.replacingOccurrences(of: "dsh", with: "codex"),
                     response.replacingOccurrences(of: "read", with: "write"),
                     #"{"nodes":[\#(worker),\#(worker)]}"#,
                     #"{"project":{"projectId":"P8","removed":false,"registered":false},"nodes":[\#(worker)]}"#,
                     #"{"project":{"projectId":"P9","removed":true,"registered":false},"nodes":[\#(worker)]}"#,
                     #"{"project":{"projectId":"P9","removed":false,"registered":true,"workerNodeId":"N4"},"nodes":[\#(worker)]}"#] {
            let transport = MockTransport(routes: ["GET /api/v1/projects/P9/nodes": jsonResponse(json: page)])
            do {
                _ = try await service(transport).createTask(draft())
                XCTFail("Accepted stale project tool")
            } catch {
                XCTAssertEqual((error as? ClientError)?.kind, .invalidRequest)
            }
            XCTAssertEqual(transport.requests.map(\.method), ["GET"])
        }
    }
}
