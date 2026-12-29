import Foundation
import XCTest
@testable import NodeClientCore

/// Opt-in integration tests against a real coordinator + web client stack
/// (dev identity mode). Skipped unless `NODECLIENT_LIVE_BASE_URL` is set.
///
/// The `Scripts/live_dev_stack.py` helper starts the stack, seeds tasks and
/// approvals, and drives `NodeClientCheck`; these tests prove the same core
/// path directly from XCTest. They create tasks in the disposable dev database
/// and make no model calls (no node runner is started, so tasks stay QUEUED).
final class LiveDevStackIntegrationTests: XCTestCase {
    private func liveEnvironment() throws -> (baseURL: String, actor: String, project: String) {
        let environment = ProcessInfo.processInfo.environment
        guard let base = environment["NODECLIENT_LIVE_BASE_URL"]?.trimmingCharacters(in: .whitespacesAndNewlines),
              !base.isEmpty else {
            throw XCTSkip("Set NODECLIENT_LIVE_BASE_URL to run live dev-stack tests")
        }
        let actor = environment["NODECLIENT_LIVE_ACTOR"] ?? "actor:U7"
        let project = environment["NODECLIENT_LIVE_PROJECT"] ?? "P9"
        return (base, actor, project)
    }

    private func liveAPI() throws -> (NodeClientAPI, TaskQueryService, ResolvedClientConfiguration) {
        let live = try liveEnvironment()
        var raw = ClientConfiguration.default
        raw.baseURL = live.baseURL
        raw.identityMode = .dev
        raw.devActor = live.actor
        raw.projectID = live.project
        let resolution = ClientConfigurationResolver().resolve(raw)
        guard let configuration = resolution.configuration else {
            XCTFail("live configuration invalid: \(resolution.issues)")
            throw ClientError(kind: .configuration, message: "invalid live configuration")
        }
        let api = NodeClientAPI(configuration: configuration, identity: .dev(actor: live.actor))
        return (api, TaskQueryService(api: api), configuration)
    }

    func testLiveIdentityHealthNodesAndTaskLifecycle() async throws {
        let (api, service, configuration) = try liveAPI()

        let identity = try await api.fetchIdentity()
        XCTAssertFalse(identity.isTrusted, "live stack must run in dev identity mode for these tests")
        XCTAssertFalse(identity.isAuthenticated)

        let health = try await api.fetchHealth()
        XCTAssertTrue(health.isHealthy, "health status: \(health.status)")

        let nodes = try await api.fetchNodes()
        XCTAssertNotNil(nodes as [NodeInfo]?)

        // PR1 accessible project registry. The disposable stack infers legacy
        // P9 from reported nodes; an entirely empty stack may list no projects.
        let projects = try await api.fetchProjects()
        if let project = projects.first(where: { $0.projectId == configuration.projectID }) {
            XCTAssertEqual(project.displayName, configuration.projectID, "legacy displayName falls back to projectId")
            XCTAssertFalse(project.registered, "disposable dev stack has no Host project registration")
            XCTAssertEqual(project.kindValue, .unknown)
        } else {
            XCTAssertTrue(nodes.isEmpty, "nodes exist for P9 but GET /api/v1/projects omitted P9")
        }

        let clientTaskID = "ios-live-\(UUID().uuidString.prefix(8).lowercased())-\(UUID().uuidString.prefix(8).lowercased())"
        var draft = TaskCreateDraft.sample(projectID: configuration.projectID, harness: "codex")
        draft.clientTaskId = clientTaskID
        let created = try await service.createTask(draft)
        XCTAssertEqual(created.accepted.phase, "QUEUED")
        XCTAssertFalse(created.accepted.taskId.isEmpty)
        XCTAssertFalse(created.accepted.commandId.isEmpty)
        XCTAssertEqual(created.idempotencyKey, "nodeclient-task:\(clientTaskID)")

        // Retrying the same P2 request with the same Idempotency-Key replays
        // the original accepted response instead of creating a second task.
        let replay = try await service.createTask(draft)
        XCTAssertEqual(replay.accepted.taskId, created.accepted.taskId)
        XCTAssertEqual(replay.accepted.commandId, created.accepted.commandId)

        let detail = try await service.loadTaskDetail(taskID: created.accepted.taskId)
        XCTAssertEqual(detail.taskId, created.accepted.taskId)
        XCTAssertEqual(detail.phase, "QUEUED")
        XCTAssertEqual(detail.goalVersion, created.accepted.goalVersion)
        XCTAssertEqual(detail.creator, configuration.devActor ?? "")
        XCTAssertEqual(detail.goal?.instructionRef, GoalText.sample().instructionRef)
        XCTAssertEqual(detail.goal?.acceptanceRefs, ["AC01"])
        XCTAssertTrue(detail.approvals.isEmpty)
        XCTAssertNil(detail.latestControlCommand)

        let items = try await service.loadTaskList(limit: 100)
        let item = try XCTUnwrap(items.first { $0.taskId == created.accepted.taskId })
        XCTAssertEqual(item.phase, "QUEUED")
        XCTAssertEqual(item.pendingApprovalCount, 0)
        XCTAssertFalse(item.hasActionableApproval)
        XCTAssertEqual(item.summary.clientTaskId, clientTaskID)

        let guidance = TaskPresentation.guidance(for: detail)
        XCTAssertEqual(guidance.title, "Queued")
    }

    func testLiveExecutionFieldsAndTaskDetailMetadata() async throws {
        let (api, service, configuration) = try liveAPI()

        let nodes = try await api.fetchNodes()
        let projects = try await api.fetchProjects()
        guard let project = projects.first(where: { $0.projectId == configuration.projectID }) else {
            XCTAssertTrue(nodes.isEmpty, "nodes exist for P9 but GET /api/v1/projects omitted P9")
            throw XCTSkip("Live stack has no reported node/project yet; seed a node heartbeat to exercise the project registry")
        }
        XCTAssertEqual(project.displayName, configuration.projectID)
        XCTAssertFalse(project.registered)
        XCTAssertGreaterThanOrEqual(project.nodeCount, 0)

        // Explicit analysis delivery + isolated copy (no session).
        var analysisDraft = TaskCreateDraft.sample(
            projectID: configuration.projectID,
            harness: "codex",
            deliveryType: "analysis",
            workspaceMode: "isolated_copy"
        )
        analysisDraft.clientTaskId = "ios-live-analysis-\(UUID().uuidString.prefix(8).lowercased())"
        let analysisCreated = try await service.createTask(analysisDraft)
        XCTAssertEqual(analysisCreated.accepted.phase, "QUEUED")
        XCTAssertNil(analysisCreated.accepted.developmentSession)
        let analysisDetail = try await service.loadTaskDetail(taskID: analysisCreated.accepted.taskId)
        XCTAssertEqual(analysisDetail.deliveryType, "analysis")
        XCTAssertEqual(analysisDetail.workspaceMode, "isolated_copy")
        XCTAssertNil(analysisDetail.developmentSession)

        // Code worktree + development session + maker-checker quorum 2.
        let sessionID = "ioslive-\(UUID().uuidString.prefix(8).lowercased())"
        var sessionDraft = TaskCreateDraft.sample(
            projectID: configuration.projectID,
            harness: "codex",
            workspaceMode: "git_worktree",
            developmentSession: sessionID,
            makerChecker: true,
            requiredApprovals: 2
        )
        sessionDraft.clientTaskId = "ios-live-session-\(UUID().uuidString.prefix(8).lowercased())"
        let sessionCreated = try await service.createTask(sessionDraft)
        XCTAssertEqual(sessionCreated.accepted.phase, "QUEUED")
        XCTAssertEqual(sessionCreated.accepted.developmentSession, sessionID)
        let sessionDetail = try await service.loadTaskDetail(taskID: sessionCreated.accepted.taskId)
        XCTAssertNil(sessionDetail.deliveryType, "default code delivery is omitted and stored null")
        XCTAssertEqual(sessionDetail.workspaceMode, "git_worktree")
        XCTAssertEqual(sessionDetail.developmentSession, sessionID)
        XCTAssertEqual(TaskPresentation.deliveryText(sessionDetail.deliveryType), "code (legacy default)")
        XCTAssertEqual(TaskPresentation.workspaceText(sessionDetail.workspaceMode), "git_worktree")
        XCTAssertEqual(TaskPresentation.sessionText(sessionDetail.developmentSession), sessionID)
    }
}
