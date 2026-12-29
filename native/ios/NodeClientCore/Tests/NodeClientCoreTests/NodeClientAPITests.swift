import Foundation
import XCTest
@testable import NodeClientCore

final class NodeClientAPITests: XCTestCase {
    private let devConfiguration = makeDevConfiguration()
    private let trustedConfiguration = makeTrustedConfiguration()

    private func devAPI(_ transport: MockTransport, configuration: ResolvedClientConfiguration? = nil) -> NodeClientAPI {
        NodeClientAPI(
            configuration: configuration ?? devConfiguration,
            identity: .dev(actor: "actor:U7"),
            transport: transport
        )
    }

    private func trustedAPI(_ transport: MockTransport) -> NodeClientAPI {
        NodeClientAPI(
            configuration: trustedConfiguration,
            identity: makeTrustedIdentity(),
            transport: transport
        )
    }

    // MARK: - Identity / health / nodes

    func testDevIdentityRequestUsesXActorAndNoCookie() async throws {
        let transport = MockTransport(routes: [
            "GET /identity": jsonResponse(json: #"{"mode":"dev","actor":null,"authenticated":false,"actorEditable":true,"projects":[]}"#)
        ])
        let info = try await devAPI(transport).fetchIdentity()
        XCTAssertEqual(info.mode, "dev")
        XCTAssertFalse(info.isTrusted)

        let request = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(request.method, "GET")
        XCTAssertEqual(request.path, "/identity")
        XCTAssertEqual(request.header("x-actor"), "actor:U7")
        XCTAssertEqual(request.header("accept"), "application/json")
        XCTAssertEqual(request.header("cache-control"), "no-store")
        XCTAssertTrue(request.header("user-agent")?.hasPrefix("NodeClient/") == true)
        XCTAssertNil(request.header("cookie"))
        XCTAssertNil(request.header("idempotency-key"))
    }

    func testHealthNodesAndEncoding() async throws {
        let transport = MockTransport(routes: [
            "GET /api/v1/health": jsonResponse(json: #"{"status":"ok"}"#),
            "GET /api/v1/projects/P%209/nodes": jsonResponse(
                json: #"{"nodes":[{"nodeId":"N3","capabilityRef":"K1","lastSeen":"2026-12-23T04:00:00Z","availableActions":["write"],"environment":{"harness":"codex"}}]}"#
            ),
        ])
        let api = devAPI(transport)
        let health = try await api.fetchHealth()
        XCTAssertTrue(health.isHealthy)

        let nodes = try await api.fetchNodes(projectID: "P 9")
        XCTAssertEqual(nodes.map(\.nodeId), ["N3"])
        XCTAssertEqual(nodes.first?.reportedHarness, "codex")

        let requests = transport.requests
        XCTAssertEqual(requests.map(\.path), ["/api/v1/health", "/api/v1/projects/P%209/nodes"])
        XCTAssertTrue(requests.allSatisfy { $0.header("x-actor") == "actor:U7" })
        XCTAssertTrue(requests.allSatisfy { $0.header("x-client-kind") == NodeClientAPI.clientKind })
        XCTAssertTrue(requests.allSatisfy { $0.header("x-client-version") == "0.1.0" })
    }

    func testTrustedModeSendsCookieNeverActor() async throws {
        let transport = MockTransport(routes: [
            "GET /identity": jsonResponse(
                json: #"{"mode":"trusted-header","actor":"user:alice","authenticated":true,"actorEditable":false,"projects":["P9"],"identityHeader":"X-Authenticated-Subject","projectClaimsHeader":"X-Authenticated-Projects"}"#
            ),
            "GET /api/v1/health": jsonResponse(json: #"{"status":"ok"}"#),
            "GET /api/v1/tasks": jsonResponse(json: #"{"items":[],"nextCursor":"0","hasMore":false}"#),
        ])
        let api = trustedAPI(transport)
        let info = try await api.fetchIdentity()
        XCTAssertTrue(info.isTrusted)
        XCTAssertEqual(info.trimmedActor, "user:alice")
        _ = try await api.fetchHealth()
        let page = try await api.fetchTaskList()
        XCTAssertEqual(page.items, [])

        for request in transport.requests {
            XCTAssertEqual(request.header("cookie"), "__Host-sinan_sso=session-cookie-value")
            XCTAssertNil(request.header("x-actor"), "trusted mode must never send X-Actor")
            XCTAssertEqual(request.header("x-client-kind"), NodeClientAPI.clientKind)
            XCTAssertEqual(request.header("x-client-version"), "0.1.0")
        }
        let listRequest = try XCTUnwrap(transport.requests.last)
        XCTAssertEqual(listRequest.queryItems["projectId"], "P9")
        XCTAssertEqual(listRequest.queryItems["creator"], "user:alice")
        XCTAssertEqual(listRequest.queryItems["limit"], "50")
        XCTAssertNil(listRequest.queryItems["afterCursor"])
    }

    func testTrustedModeWithoutCookieFailsBeforeSending() async {
        let transport = MockTransport(routes: [:])
        let identity = ClientIdentity.trusted(
            TrustedWebSession(
                cookieHeader: "   ",
                identity: IdentityInfo(mode: "trusted-header", actor: "user:alice", authenticated: true)
            )
        )
        let api = NodeClientAPI(configuration: trustedConfiguration, identity: identity, transport: transport)
        do {
            _ = try await api.fetchHealth()
            XCTFail("expected unauthenticated")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .unauthenticated)
            XCTAssertTrue(error.message.contains("Sign in"))
        } catch {
            XCTFail("unexpected error: \(error)")
        }
        XCTAssertTrue(transport.requests.isEmpty)
    }

    func testIdentityModeMismatchIsConfigurationError() async {
        let transport = MockTransport(routes: [:])
        let api = NodeClientAPI(
            configuration: trustedConfiguration,
            identity: .dev(actor: "actor:U7"),
            transport: transport
        )
        do {
            _ = try await api.fetchHealth()
            XCTFail("expected configuration error")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .configuration)
            XCTAssertTrue(error.message.contains("Identity mode"))
        } catch {
            XCTFail("unexpected error: \(error)")
        }
        XCTAssertTrue(transport.requests.isEmpty)
    }

    // MARK: - Task list / detail

    func testTaskListQueryParameters() async throws {
        let transport = MockTransport(routes: [
            "GET /api/v1/tasks": jsonResponse(json: #"{"items":[],"nextCursor":"5","hasMore":true}"#)
        ])
        let page = try await devAPI(transport).fetchTaskList(projectID: "P9", creator: "actor:U7", limit: 25, afterCursor: "10")
        XCTAssertEqual(page.nextCursor, "5")
        XCTAssertTrue(page.hasMore)
        let request = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(request.queryItems, ["projectId": "P9", "creator": "actor:U7", "limit": "25", "afterCursor": "10"])
    }

    func testTaskListRejectsInvalidLimitWithoutRequest() async {
        let transport = MockTransport(routes: [:])
        do {
            _ = try await devAPI(transport).fetchTaskList(limit: 101)
            XCTFail("expected invalidRequest")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .invalidRequest)
        } catch {
            XCTFail("unexpected error: \(error)")
        }
        XCTAssertTrue(transport.requests.isEmpty)
    }

    func testFetchTaskEncodesID() async throws {
        let transport = MockTransport(routes: [
            "GET /api/v1/tasks/task%2F1": jsonResponse(
                json: #"{"taskId":"task/1","projectId":"P9","goalVersion":"1","phase":"QUEUED","rev":"1"}"#
            )
        ])
        let detail = try await devAPI(transport).fetchTask(taskID: "task/1")
        XCTAssertEqual(detail.taskId, "task/1")
        XCTAssertEqual(transport.requests.first?.path, "/api/v1/tasks/task%2F1")
    }

    // MARK: - Create / decide

    func testCreateTaskSendsExactBodyAndIdempotencyKey() async throws {
        let transport = MockTransport(routes: [
            "POST /api/v1/tasks": jsonResponse(
                status: 201,
                json: #"{"taskId":"task-1","goalVersion":"1","taskRev":"1","phase":"QUEUED","commandId":"cmd-1"}"#
            )
        ])
        let draft = TaskCreateDraft.sample(harness: "codex")
        let preparation = try TaskCreatePlanner.prepare(draft)
        let accepted = try await devAPI(transport).createTask(preparation.request, idempotencyKey: preparation.idempotencyKey)
        XCTAssertEqual(accepted.taskId, "task-1")
        XCTAssertEqual(accepted.commandId, "cmd-1")

        let request = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(request.method, "POST")
        XCTAssertEqual(request.path, "/api/v1/tasks")
        XCTAssertEqual(request.header("idempotency-key"), "nodeclient-task:\(draft.clientTaskId)")
        XCTAssertEqual(request.header("content-type"), "application/json")
        XCTAssertEqual(request.header("x-actor"), "actor:U7")

        let body = try request.decodeBody(TaskCreateRequest.self)
        XCTAssertEqual(body, preparation.request)
        XCTAssertEqual(body.projectId, "P9")
        XCTAssertEqual(body.nodeId, "N3")
        XCTAssertEqual(body.harness, "codex")
        XCTAssertEqual(body.mode, "MANAGED_WRITE")
        XCTAssertEqual(body.capabilityRef, "K1")
        XCTAssertEqual(body.sopRef, "timeline-change@1")
        XCTAssertEqual(body.goal.acceptanceRefs, ["AC01"])

        let raw = try JSONSerialization.jsonObject(with: request.body ?? Data()) as? [String: Any]
        XCTAssertEqual(Set(raw?.keys.map { $0 } ?? []), ["clientTaskId", "projectId", "nodeId", "harness", "mode", "capabilityRef", "sopRef", "goal"])
    }

    func testCreateTaskRejectsInvalidDraftBeforeSending() async throws {
        let transport = MockTransport(routes: [:])
        let request = TaskCreateRequest(
            clientTaskId: "id-1",
            projectId: "P9",
            nodeId: "N3",
            harness: "codex",
            mode: "MANAGED_WRITE",
            capabilityRef: "K1",
            sopRef: "sop",
            goal: Goal(instructionRef: " ", allow: [], deny: [], acceptanceRefs: [], sourceRefs: [])
        )
        do {
            _ = try await devAPI(transport).createTask(request, idempotencyKey: "key-1")
            XCTFail("expected invalidRequest")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .invalidRequest)
            XCTAssertTrue(error.message.contains("instructionRef"))
            XCTAssertTrue(error.message.contains("acceptanceRefs"))
        } catch {
            XCTFail("unexpected error: \(error)")
        }
        XCTAssertTrue(transport.requests.isEmpty)

        // Empty idempotency key is also rejected before sending.
        let validRequest = try TaskCreatePlanner.prepare(TaskCreateDraft.sample(harness: "codex")).request
        do {
            _ = try await devAPI(transport).createTask(validRequest, idempotencyKey: "  ")
            XCTFail("expected invalidRequest for empty idempotency key")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .invalidRequest)
        } catch {
            XCTFail("unexpected error: \(error)")
        }
        XCTAssertTrue(transport.requests.isEmpty)
    }

    func testDecideApprovalSendsExactBodyAndKey() async throws {
        let transport = MockTransport(routes: [
            "POST /api/v1/approvals/approval-1/decisions": jsonResponse(
                json: #"{"decisionId":"approval-1:decision:1","approvalId":"approval-1","taskId":"task-1","choice":"CORRECT","taskRev":"4","taskPhase":"CORRECTING","approvalRev":"2","approvalState":"DECIDED","commandId":"cmd-2"}"#
            )
        ])
        let approval = makeApproval(id: "approval-1", approvalRev: "1", taskRev: "3")
        let decisionRequest = try ApprovalPlanner.buildRequest(approval: approval, choice: "CORRECT", reason: "  looks good  ")
        let response = try await devAPI(transport).decideApproval(
            approvalID: "approval-1",
            request: decisionRequest,
            idempotencyKey: ApprovalPlanner.idempotencyKey(approval: approval, choice: "CORRECT")
        )
        XCTAssertEqual(response.taskPhase, "CORRECTING")
        XCTAssertEqual(response.commandId, "cmd-2")

        let request = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(request.method, "POST")
        XCTAssertEqual(request.path, "/api/v1/approvals/approval-1/decisions")
        XCTAssertEqual(request.header("idempotency-key"), "nodeclient-decision:approval-1:CORRECT:1:3")
        XCTAssertEqual(request.header("content-type"), "application/json")
        let body = try request.decodeBody(ApprovalDecisionRequest.self)
        XCTAssertEqual(body.choice, "CORRECT")
        XCTAssertEqual(body.expectedTaskRev, "3")
        XCTAssertEqual(body.expectedApprovalRev, "1")
        XCTAssertEqual(body.boundDigest, "sha256:bound")
        XCTAssertEqual(body.reason, "looks good")
    }

    func testDecideApprovalRejectsIncompleteRequestBeforeSending() async {
        let transport = MockTransport(routes: [:])
        let incomplete = ApprovalDecisionRequest(
            choice: "",
            expectedTaskRev: "3",
            expectedApprovalRev: "",
            boundDigest: " ",
            reason: nil
        )
        do {
            _ = try await devAPI(transport).decideApproval(approvalID: "a1", request: incomplete, idempotencyKey: "k")
            XCTFail("expected invalidRequest")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .invalidRequest)
            XCTAssertTrue(error.message.contains("choice"))
            XCTAssertTrue(error.message.contains("expectedApprovalRev"))
            XCTAssertTrue(error.message.contains("boundDigest"))
        } catch {
            XCTFail("unexpected error: \(error)")
        }
        XCTAssertTrue(transport.requests.isEmpty)
    }

    // MARK: - Error mapping through the API

    func testUnauthorizedResponseBecomesUnauthenticated() async {
        let transport = MockTransport(routes: [
            "GET /api/v1/health": jsonResponse(
                status: 401,
                json: #"{"code":"UNAUTHENTICATED","message":"trusted identity header X-Authenticated-Subject is missing"}"#
            )
        ])
        do {
            _ = try await trustedAPI(transport).fetchHealth()
            XCTFail("expected unauthenticated")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .unauthenticated)
            XCTAssertEqual(error.status, 401)
            XCTAssertEqual(error.code, "UNAUTHENTICATED")
            XCTAssertTrue(error.userFacingMessage.contains("trusted identity header"))
        } catch {
            XCTFail("unexpected error: \(error)")
        }
    }

    func testConflictAndStaleApprovalResponsesPreserveCode() async {
        let transport = MockTransport(routes: [
            "POST /api/v1/approvals/a1/decisions": jsonResponse(
                status: 409,
                json: #"{"code":"APPROVAL_STALE","message":"task revision changed since approval opened"}"#
            )
        ])
        let request = ApprovalDecisionRequest(choice: "CORRECT", expectedTaskRev: "1", expectedApprovalRev: "1", boundDigest: "d")
        do {
            _ = try await devAPI(transport).decideApproval(approvalID: "a1", request: request, idempotencyKey: "k")
            XCTFail("expected conflict")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .conflict)
            XCTAssertEqual(error.code, "APPROVAL_STALE")
            XCTAssertTrue(error.isStaleConflict)
            XCTAssertNotNil(error.recoverySuggestion)
        } catch {
            XCTFail("unexpected error: \(error)")
        }
    }

    func testRedirectFromEdgeInTrustedModeBecomesUnauthenticated() async {
        let transport = MockTransport(routes: [
            "GET /api/v1/tasks": HTTPResponse(
                statusCode: 302,
                headers: ["Location": "/oauth2/sign_in?rd=https://sinan.example.com/api/v1/tasks", "Content-Type": "text/html"],
                data: Data()
            )
        ])
        do {
            _ = try await trustedAPI(transport).fetchTaskList()
            XCTFail("expected unauthenticated")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .unauthenticated)
            XCTAssertTrue(error.message.contains("Sign in"))
        } catch {
            XCTFail("unexpected error: \(error)")
        }
    }

    func testRedirectInDevModeBecomesUnexpectedRedirect() async {
        let transport = MockTransport(routes: [
            "GET /api/v1/health": HTTPResponse(statusCode: 302, headers: ["Location": "https://example.com"], data: Data())
        ])
        do {
            _ = try await devAPI(transport).fetchHealth()
            XCTFail("expected unexpectedRedirect")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .unexpectedRedirect)
            XCTAssertTrue(error.message.contains("dev"))
        } catch {
            XCTFail("unexpected error: \(error)")
        }
    }

    func testHTML200ResponseBecomesUnauthenticatedInTrustedModeAndInvalidInDevMode() async {
        let htmlResponse = HTTPResponse(
            statusCode: 200,
            headers: ["Content-Type": "text/html; charset=utf-8"],
            data: Data("<!doctype html><html><body>Sign in</body></html>".utf8)
        )
        let trustedTransport = MockTransport(routes: ["GET /api/v1/health": htmlResponse])
        do {
            _ = try await trustedAPI(trustedTransport).fetchHealth()
            XCTFail("expected unauthenticated")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .unauthenticated)
        } catch {
            XCTFail("unexpected error: \(error)")
        }

        let devTransport = MockTransport(routes: ["GET /api/v1/health": htmlResponse])
        do {
            _ = try await devAPI(devTransport).fetchHealth()
            XCTFail("expected invalidResponse")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .invalidResponse)
            XCTAssertTrue(error.message.contains("HTML"))
        } catch {
            XCTFail("unexpected error: \(error)")
        }
    }

    func testMalformedJSONSuccessBecomesInvalidResponse() async {
        let transport = MockTransport(routes: ["GET /api/v1/health": jsonResponse(json: "{not json")])
        do {
            _ = try await devAPI(transport).fetchHealth()
            XCTFail("expected invalidResponse")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .invalidResponse)
            XCTAssertEqual(error.status, 200)
            XCTAssertTrue(error.message.contains("/api/v1/health"))
        } catch {
            XCTFail("unexpected error: \(error)")
        }
    }

    func testTransportErrorsAreMapped() async {
        let cases: [(URLError.Code, ClientError.Kind)] = [
            (.timedOut, .timeout),
            (.cannotConnectToHost, .transport),
            (.notConnectedToInternet, .transport),
            (.cancelled, .cancelled),
        ]
        for (code, expectedKind) in cases {
            let transport = MockTransport { _ in throw URLError(code) }
            do {
                _ = try await devAPI(transport).fetchHealth()
                XCTFail("expected error for \(code)")
            } catch let error as ClientError {
                XCTAssertEqual(error.kind, expectedKind, "code \(code)")
            } catch {
                XCTFail("unexpected error for \(code): \(error)")
            }
        }

        let passthrough = MockTransport { _ in
            throw ClientError(kind: .invalidResponse, message: "custom transport failure")
        }
        do {
            _ = try await devAPI(passthrough).fetchHealth()
            XCTFail("expected custom error")
        } catch let error as ClientError {
            XCTAssertEqual(error.message, "custom transport failure")
        } catch {
            XCTFail("unexpected error: \(error)")
        }
    }

    func testApprovalAndTaskIDsAreEncodedInPaths() async throws {
        let transport = MockTransport(routes: [
            "GET /api/v1/approvals/approval%2F1": jsonResponse(
                json: #"{"approvalId":"approval/1","kind":"FINAL","state":"PENDING","approvalRev":"1","taskRev":"1","boundDigest":"d","expiresAt":"2026-12-23T10:00:00Z","choices":["ACCEPT","RETURN"],"executable":true}"#
            ),
            "POST /api/v1/approvals/approval%2F1/decisions": jsonResponse(
                json: #"{"decisionId":"d1","taskRev":"2","taskPhase":"DONE","choice":"ACCEPT"}"#
            ),
        ])
        let api = devAPI(transport)
        let approval = try await api.fetchApproval(approvalID: "approval/1")
        XCTAssertEqual(approval.approvalId, "approval/1")
        let request = ApprovalDecisionRequest(choice: "ACCEPT", expectedTaskRev: "1", expectedApprovalRev: "1", boundDigest: "d")
        _ = try await api.decideApproval(approvalID: "approval/1", request: request, idempotencyKey: "k")
        XCTAssertEqual(transport.requests.map(\.path), ["/api/v1/approvals/approval%2F1", "/api/v1/approvals/approval%2F1/decisions"])
    }

    // MARK: - P3 / P4 / Q6 endpoints

    func testReviseGoalPostsFullBodyWithIdempotencyAndDevActor() async throws {
        let transport = MockTransport(routes: [
            "POST /api/v1/tasks/task-9/goals": jsonResponse(
                status: 202,
                json: #"{"taskId":"task-9","goalVersion":"2","previousGoalVersion":"1","phase":"QUEUED","taskRev":"6","commandId":"cmd-start-2"}"#
            )
        ])
        let goal = GoalText.sample()
        let request = GoalRevisionRequest(
            expectedTaskRev: "5",
            parentGoalVersion: "1",
            goal: goal,
            reason: "narrow scope"
        )
        let accepted = try await devAPI(transport).reviseGoal(
            taskID: "task-9",
            request: request,
            idempotencyKey: "nodeclient-goal:task-9:5:1:abc"
        )
        XCTAssertEqual(accepted.goalVersion, "2")
        XCTAssertEqual(accepted.previousGoalVersion, "1")
        XCTAssertEqual(accepted.commandId, "cmd-start-2")

        let recorded = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(recorded.method, "POST")
        XCTAssertEqual(recorded.path, "/api/v1/tasks/task-9/goals")
        XCTAssertEqual(recorded.header("x-actor"), "actor:U7")
        XCTAssertNil(recorded.header("cookie"))
        XCTAssertEqual(recorded.header("idempotency-key"), "nodeclient-goal:task-9:5:1:abc")
        XCTAssertEqual(recorded.header("content-type"), "application/json")
        let body = try recorded.decodeBody(GoalRevisionRequest.self)
        XCTAssertEqual(body, request)
        let raw = try XCTUnwrap(String(data: try XCTUnwrap(recorded.body), encoding: .utf8))
        XCTAssertTrue(raw.contains("instructionRef"))
        XCTAssertTrue(raw.contains("acceptanceRefs"))
        XCTAssertTrue(raw.contains("sourceRefs"))
    }

    func testTaskControlPostsFullBodyWithIdempotencyAndDevActor() async throws {
        let transport = MockTransport(routes: [
            "POST /api/v1/tasks/task-9/commands": jsonResponse(
                status: 202,
                json: #"{"taskId":"task-9","commandId":"cmd-c1","kind":"REQUEST_STOP","status":"PENDING","phase":"STOPPING","taskRev":"7","commandUrl":"/v1/commands/cmd-c1"}"#
            )
        ])
        let request = TaskControlRequest(
            expectedTaskRev: "6",
            runId: "run-2",
            epoch: "2",
            kind: "REQUEST_STOP",
            reason: "native client: request stop"
        )
        let accepted = try await devAPI(transport).requestCommand(
            taskID: "task-9",
            request: request,
            idempotencyKey: "nodeclient-control:task-9:REQUEST_STOP:6:run-2:2"
        )
        XCTAssertEqual(accepted.phase, "STOPPING")
        XCTAssertEqual(accepted.commandId, "cmd-c1")

        let recorded = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(recorded.method, "POST")
        XCTAssertEqual(recorded.path, "/api/v1/tasks/task-9/commands")
        XCTAssertEqual(recorded.header("x-actor"), "actor:U7")
        XCTAssertEqual(recorded.header("idempotency-key"), "nodeclient-control:task-9:REQUEST_STOP:6:run-2:2")
        let body = try recorded.decodeBody(TaskControlRequest.self)
        XCTAssertEqual(body, request)
        let raw = try XCTUnwrap(String(data: try XCTUnwrap(recorded.body), encoding: .utf8))
        XCTAssertTrue(raw.contains(#""expectedTaskRev":"6""#))
        XCTAssertTrue(raw.contains(#""epoch":"2""#))
    }

    func testFetchContextManifestsUsesQueryAndTrustedCookieNeverActor() async throws {
        let transport = MockTransport(routes: [
            "GET /api/v1/tasks/task-9/context-manifests": jsonResponse(
                json: #"{"items":[{"manifestId":"m-1","taskId":"task-9","runId":"run-2","goalVersion":"2","p0Digest":"sha256:p0","manifestDigest":"sha256:m","createdAt":"2026-12-23T04:00:00Z","manifest":{"goalVersion":"2","planRef":"S1","p0Digest":"sha256:p0","includedEvidence":[{"kind":"GOAL","ref":"goal:v2"}],"omittedEntries":[],"summarySources":[],"renderer":{"name":"r","version":"1"},"tokenEstimate":{"method":"heuristic","value":10}}}],"nextCursor":"1","hasMore":true}"#
            )
        ])
        let page = try await trustedAPI(transport).fetchContextManifests(
            taskID: "task-9",
            runID: "run-2",
            limit: 25,
            afterCursor: "3"
        )
        XCTAssertEqual(page.items.map(\.manifestId), ["m-1"])
        XCTAssertTrue(page.hasMore)
        let recorded = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(recorded.method, "GET")
        XCTAssertEqual(recorded.path, "/api/v1/tasks/task-9/context-manifests")
        XCTAssertEqual(recorded.queryItems, ["limit": "25", "runId": "run-2", "afterCursor": "3"])
        XCTAssertEqual(recorded.header("cookie"), "__Host-sinan_sso=session-cookie-value")
        XCTAssertNil(recorded.header("x-actor"), "trusted mode never sends X-Actor")
        XCTAssertNil(recorded.header("idempotency-key"), "Q6 is a read")
        XCTAssertEqual(recorded.header("cache-control"), "no-store")
    }

    func testP3P4TrustedModeSendsCookieAndNeverActor() async throws {
        let transport = MockTransport(routes: [
            "POST /api/v1/tasks/task-9/goals": jsonResponse(
                status: 202,
                json: #"{"taskId":"task-9","goalVersion":"2","phase":"QUEUED","taskRev":"6","commandId":"c1"}"#
            ),
            "POST /api/v1/tasks/task-9/commands": jsonResponse(
                status: 202,
                json: #"{"taskId":"task-9","commandId":"c2","kind":"CANCEL_RUN","status":"PENDING","phase":"STOPPING","taskRev":"7"}"#
            ),
            "GET /api/v1/tasks/task-9/context-manifests": jsonResponse(json: #"{"items":[],"nextCursor":"0","hasMore":false}"#),
        ])
        let api = trustedAPI(transport)
        _ = try await api.reviseGoal(
            taskID: "task-9",
            request: GoalRevisionRequest(expectedTaskRev: "5", parentGoalVersion: "1", goal: GoalText.sample(), reason: "r"),
            idempotencyKey: "k1"
        )
        _ = try await api.requestCommand(
            taskID: "task-9",
            request: TaskControlRequest(expectedTaskRev: "6", runId: "run-2", epoch: "2", kind: "CANCEL_RUN", reason: "r"),
            idempotencyKey: "k2"
        )
        _ = try await api.fetchContextManifests(taskID: "task-9")
        XCTAssertEqual(transport.requests.count, 3)
        for request in transport.requests {
            XCTAssertEqual(request.header("cookie"), "__Host-sinan_sso=session-cookie-value")
            XCTAssertNil(request.header("x-actor"), "trusted mode must never send X-Actor")
        }
        XCTAssertEqual(transport.requests.map { $0.header("idempotency-key") }, ["k1", "k2", nil])
    }

    func testP3P4ValidationRejectsInvalidRequestsBeforeNetwork() async {
        let transport = MockTransport(routes: [:])
        let api = devAPI(transport)
        let badGoal = GoalRevisionRequest(expectedTaskRev: "x", parentGoalVersion: " ", goal: GoalText.sample(), reason: " ")
        do {
            _ = try await api.reviseGoal(taskID: "task-9", request: badGoal, idempotencyKey: "k")
            XCTFail("expected invalidRequest")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .invalidRequest)
            XCTAssertTrue(error.message.contains("expectedTaskRev"))
            XCTAssertTrue(error.message.contains("parentGoalVersion"))
            XCTAssertTrue(error.message.contains("reason"))
        } catch {
            XCTFail("unexpected error: \(error)")
        }

        let badControl = TaskControlRequest(expectedTaskRev: "1", runId: " ", epoch: "x", kind: "START_RUN", reason: " ")
        do {
            _ = try await api.requestCommand(taskID: "task-9", request: badControl, idempotencyKey: "k")
            XCTFail("expected invalidRequest")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .invalidRequest)
            XCTAssertTrue(error.message.contains("runId"))
            XCTAssertTrue(error.message.contains("epoch"))
            XCTAssertTrue(error.message.contains("kind"))
            XCTAssertTrue(error.message.contains("reason"))
        } catch {
            XCTFail("unexpected error: \(error)")
        }

        do {
            _ = try await api.fetchContextManifests(taskID: "task-9", limit: 0)
            XCTFail("expected invalidRequest")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .invalidRequest)
        } catch {
            XCTFail("unexpected error: \(error)")
        }
        do {
            _ = try await api.fetchContextManifests(taskID: "task-9", runID: "   ")
            XCTFail("expected invalidRequest")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .invalidRequest)
        } catch {
            XCTFail("unexpected error: \(error)")
        }
        XCTAssertTrue(transport.requests.isEmpty)
    }

    func testP3P4ConflictResponsesMapToExplicitCodes() async {
        let cases: [(String, Int, String, String)] = [
            ("POST /api/v1/tasks/task-9/goals", 409, "REV_CONFLICT", "REV_CONFLICT"),
            ("POST /api/v1/tasks/task-9/goals", 409, "GOAL_VERSION_CONFLICT", "GOAL_VERSION_CONFLICT"),
            ("POST /api/v1/tasks/task-9/goals", 409, "INVALID_TASK_STATE", "INVALID_TASK_STATE"),
            ("POST /api/v1/tasks/task-9/goals", 409, "KEY_REUSED", "KEY_REUSED"),
            ("POST /api/v1/tasks/task-9/commands", 409, "CONTROL_IN_PROGRESS", "CONTROL_IN_PROGRESS"),
            ("POST /api/v1/tasks/task-9/commands", 409, "CONTROL_NOT_RETRYABLE", "CONTROL_NOT_RETRYABLE"),
            ("POST /api/v1/tasks/task-9/commands", 409, "INVALID_TASK_STATE", "INVALID_TASK_STATE"),
            ("POST /api/v1/tasks/task-9/commands", 412, "EPOCH_STALE", "EPOCH_STALE"),
        ]
        for (route, status, code, expectedCode) in cases {
            let transport = MockTransport(routes: [
                route: jsonResponse(status: status, json: #"{"code":"\#(code)","message":"conflict detail"}"#)
            ])
            do {
                if route.hasSuffix("/goals") {
                    _ = try await devAPI(transport).reviseGoal(
                        taskID: "task-9",
                        request: GoalRevisionRequest(expectedTaskRev: "5", parentGoalVersion: "1", goal: GoalText.sample(), reason: "r"),
                        idempotencyKey: "k"
                    )
                } else {
                    _ = try await devAPI(transport).requestCommand(
                        taskID: "task-9",
                        request: TaskControlRequest(expectedTaskRev: "5", runId: "run-1", epoch: "1", kind: "REQUEST_STOP", reason: "r"),
                        idempotencyKey: "k"
                    )
                }
                XCTFail("expected error for \(code)")
            } catch let error as ClientError {
                XCTAssertEqual(error.code, expectedCode, code)
                XCTAssertEqual(error.status, status, code)
                XCTAssertTrue(error.isStaleConflict || error.kind == .conflict || error.kind == .preconditionFailed, code)
            } catch {
                XCTFail("unexpected error for \(code): \(error)")
            }
        }
    }

    // MARK: - STEER_RUN (soft active-turn steer)

    func testSteerRunPostsInstructionAndIdempotencyKey() async throws {
        let transport = MockTransport(routes: [
            "POST /api/v1/tasks/task-9/commands": jsonResponse(
                status: 202,
                json: #"{"taskId":"task-9","commandId":"cmd-steer-1","kind":"STEER_RUN","status":"PENDING","phase":"RUNNING","taskRev":"6","commandUrl":"/v1/commands/cmd-steer-1"}"#
            )
        ])
        let request = TaskControlRequest(
            expectedTaskRev: "6",
            runId: "run-2",
            epoch: "2",
            kind: "STEER_RUN",
            reason: "native client: steer active turn",
            instruction: "Prefer smaller edits."
        )
        let accepted = try await devAPI(transport).requestCommand(
            taskID: "task-9",
            request: request,
            idempotencyKey: "nodeclient-steer:task-9:6:run-2:2:21:deadbeef:deadbeef:none"
        )
        XCTAssertEqual(accepted.kind, "STEER_RUN")
        XCTAssertEqual(accepted.status, "PENDING")
        XCTAssertEqual(accepted.phase, "RUNNING")
        XCTAssertEqual(accepted.taskRev, "6")

        let recorded = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(recorded.method, "POST")
        XCTAssertEqual(recorded.path, "/api/v1/tasks/task-9/commands")
        XCTAssertEqual(recorded.header("x-actor"), "actor:U7")
        XCTAssertNil(recorded.header("cookie"))
        XCTAssertEqual(recorded.header("idempotency-key"), "nodeclient-steer:task-9:6:run-2:2:21:deadbeef:deadbeef:none")
        let body = try recorded.decodeBody(TaskControlRequest.self)
        XCTAssertEqual(body, request)
        let raw = try XCTUnwrap(String(data: try XCTUnwrap(recorded.body), encoding: .utf8))
        XCTAssertTrue(raw.contains(#""kind":"STEER_RUN""#))
        XCTAssertTrue(raw.contains(#""instruction":"Prefer smaller edits.""#))
        XCTAssertTrue(raw.contains(#""expectedTaskRev":"6""#))
        XCTAssertTrue(raw.contains(#""runId":"run-2""#))
        XCTAssertTrue(raw.contains(#""epoch":"2""#))
        XCTAssertFalse(raw.contains("X-Node-Id"))
    }

    func testHardControlRequestsOmitInstructionOnTheWire() throws {
        let request = TaskControlRequest(
            expectedTaskRev: "6",
            runId: "run-2",
            epoch: "2",
            kind: "REQUEST_STOP",
            reason: "native client: request stop"
        )
        let raw = String(data: try JSONEncoder().encode(request), encoding: .utf8) ?? ""
        XCTAssertFalse(raw.contains("instruction"), "hard controls must not send instruction")
        let decoded = try JSONDecoder().decode(TaskControlRequest.self, from: Data(raw.utf8))
        XCTAssertNil(decoded.instruction)
        XCTAssertEqual(decoded, request)

        let withInstruction = TaskControlRequest(
            expectedTaskRev: "6",
            runId: "run-2",
            epoch: "2",
            kind: "REQUEST_STOP",
            reason: "native client: request stop",
            instruction: "steer-only"
        )
        let rawWith = String(data: try JSONEncoder().encode(withInstruction), encoding: .utf8) ?? ""
        XCTAssertTrue(rawWith.contains("instruction"))
    }

    func testSteerTrustedModeSendsCookieNeverActor() async throws {
        let transport = MockTransport(routes: [
            "POST /api/v1/tasks/task-9/commands": jsonResponse(
                status: 202,
                json: #"{"taskId":"task-9","commandId":"cmd-steer-1","kind":"STEER_RUN","status":"PENDING","phase":"PREPARING","taskRev":"6"}"#
            )
        ])
        _ = try await trustedAPI(transport).requestCommand(
            taskID: "task-9",
            request: TaskControlRequest(expectedTaskRev: "6", runId: "run-2", epoch: "2", kind: "STEER_RUN", reason: "r", instruction: "Keep going."),
            idempotencyKey: "k-steer"
        )
        let recorded = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(recorded.header("cookie"), "__Host-sinan_sso=session-cookie-value")
        XCTAssertNil(recorded.header("x-actor"), "trusted mode never sends X-Actor, including for STEER_RUN")
        XCTAssertEqual(recorded.header("idempotency-key"), "k-steer")
        let raw = try XCTUnwrap(String(data: try XCTUnwrap(recorded.body), encoding: .utf8))
        XCTAssertTrue(raw.contains(#""instruction":"Keep going.""#))
    }

    func testSteerValidationRejectsInvalidInstructionsWithoutNetwork() async {
        let transport = MockTransport(routes: [:])
        let api = devAPI(transport)

        func check(_ request: TaskControlRequest, _ expected: String) async {
            do {
                _ = try await api.requestCommand(taskID: "task-9", request: request, idempotencyKey: "k")
                XCTFail("expected invalidRequest for \(expected)")
            } catch let error as ClientError {
                XCTAssertEqual(error.kind, .invalidRequest)
                XCTAssertTrue(error.message.contains(expected), "got: \(error.message)")
            } catch {
                XCTFail("unexpected error: \(error)")
            }
        }

        await check(TaskControlRequest(expectedTaskRev: "3", runId: "run-1", epoch: "1", kind: "STEER_RUN", reason: "r"), "instruction is required for STEER_RUN")
        await check(TaskControlRequest(expectedTaskRev: "3", runId: "run-1", epoch: "1", kind: "STEER_RUN", reason: "r", instruction: "   \n\t"), "instruction must not be empty or whitespace-only")
        await check(TaskControlRequest(expectedTaskRev: "3", runId: "run-1", epoch: "1", kind: "STEER_RUN", reason: "r", instruction: "ok\u{0000}bad"), "instruction must not contain NUL characters")
        await check(TaskControlRequest(expectedTaskRev: "3", runId: "run-1", epoch: "1", kind: "STEER_RUN", reason: "r", instruction: String(repeating: "x", count: 4001)), "instruction must be at most 4000 characters")
        await check(TaskControlRequest(expectedTaskRev: "3", runId: "run-1", epoch: "1", kind: "REQUEST_STOP", reason: "r", instruction: "not allowed"), "instruction is only valid for STEER_RUN")
        XCTAssertTrue(transport.requests.isEmpty)

        // Valid boundary: 4000 code points (outer whitespace trimmed by the planner).
        let validTransport = MockTransport(routes: [
            "POST /api/v1/tasks/task-9/commands": jsonResponse(status: 202, json: #"{"taskId":"task-9","commandId":"c","kind":"STEER_RUN","status":"PENDING","phase":"RUNNING","taskRev":"3"}"#)
        ])
        _ = try? await devAPI(validTransport).requestCommand(
            taskID: "task-9",
            request: TaskControlRequest(expectedTaskRev: "3", runId: "run-1", epoch: "1", kind: "STEER_RUN", reason: "r", instruction: String(repeating: "a", count: 4000)),
            idempotencyKey: "k"
        )
        XCTAssertEqual(validTransport.requests.count, 1)
    }

    func testSteerConflictResponsesMapToExplicitCodes() async {
        let cases: [(Int, String)] = [
            (409, "STEER_IN_PROGRESS"),
            (409, "CONTROL_IN_PROGRESS"),
            (409, "INVALID_TASK_STATE"),
            (409, "REV_CONFLICT"),
            (409, "RUN_CONFLICT"),
            (409, "KEY_REUSED"),
            (412, "EPOCH_STALE"),
            (403, "FORBIDDEN"),
        ]
        for (status, code) in cases {
            let transport = MockTransport(routes: [
                "POST /api/v1/tasks/task-9/commands": jsonResponse(status: status, json: #"{"code":"\#(code)","message":"steer conflict detail"}"#)
            ])
            do {
                _ = try await devAPI(transport).requestCommand(
                    taskID: "task-9",
                    request: TaskControlRequest(expectedTaskRev: "3", runId: "run-1", epoch: "1", kind: "STEER_RUN", reason: "r", instruction: "go"),
                    idempotencyKey: "k"
                )
                XCTFail("expected error for \(code)")
            } catch let error as ClientError {
                XCTAssertEqual(error.code, code)
                XCTAssertEqual(error.status, status)
            } catch {
                XCTFail("unexpected error for \(code): \(error)")
            }
        }
    }
}
