import Foundation
import XCTest
@testable import NodeClientCore

final class TaskQueryServiceTests: XCTestCase {
    private let configuration = makeDevConfiguration()

    private func makeService(_ transport: MockTransport) -> TaskQueryService {
        let api = NodeClientAPI(
            configuration: configuration,
            identity: .dev(actor: "actor:U7"),
            transport: transport
        )
        return TaskQueryService(api: api)
    }

    private func detailJSON(
        taskID: String,
        phase: String,
        rev: String,
        approvals: String = "[]"
    ) -> String {
        """
        {"taskId":"\(taskID)","projectId":"P9","creator":"actor:U7","clientTaskId":"ios-\(taskID)","goalVersion":"1","phase":"\(phase)","rev":"\(rev)","currentRunId":"run-1","approvals":\(approvals)}
        """
    }

    // MARK: - List enrichment

    func testListEnrichesOnlyApprovalPhaseRowsWithPendingApprovals() async throws {
        let correction = #"{"approvalId":"a-corr","taskId":"task-a","kind":"CORRECTION","state":"PENDING","approvalRev":"1","taskRev":"5","boundDigest":"d","expiresAt":"2026-12-23T10:00:00Z","choices":["CORRECT","REPLAN","REQUEST_REVISION","CANCEL"],"remainingSeconds":500,"executable":true}"#
        let nonExecutableFinal = #"{"approvalId":"a-final","taskId":"task-a","kind":"FINAL","state":"PENDING","approvalRev":"1","taskRev":"5","boundDigest":"d","expiresAt":"2026-12-23T10:00:00Z","choices":["ACCEPT","RETURN"],"remainingSeconds":100,"executable":false}"#
        let decided = #"{"approvalId":"a-old","taskId":"task-a","kind":"CORRECTION","state":"DECIDED","approvalRev":"2","taskRev":"4","boundDigest":"d","expiresAt":"2026-12-23T10:00:00Z","choices":["CORRECT"],"remainingSeconds":0,"executable":false,"choice":"CORRECT"}"#

        let finalExecutable = #"{"approvalId":"a-final-c","taskId":"task-c","kind":"FINAL","state":"PENDING","approvalRev":"1","taskRev":"7","boundDigest":"d","expiresAt":"2026-12-23T10:00:00Z","choices":["ACCEPT","RETURN"],"remainingSeconds":300,"executable":true}"#

        let transport = MockTransport(routes: [
            "GET /api/v1/tasks": jsonResponse(json: """
            {"items":[
              {"taskId":"task-a","projectId":"P9","creator":"actor:U7","clientTaskId":"ios-task-a","goalVersion":"1","phase":"WAITING_DECISION","rev":"4"},
              {"taskId":"task-b","projectId":"P9","creator":"actor:U7","clientTaskId":"ios-task-b","goalVersion":"1","phase":"RUNNING","rev":"3"},
              {"taskId":"task-c","projectId":"P9","creator":"actor:U7","clientTaskId":"ios-task-c","goalVersion":"2","phase":"AWAITING_ACCEPTANCE","rev":"6"}
            ],"nextCursor":"0","hasMore":false}
            """),
            "GET /api/v1/tasks/task-a": jsonResponse(json: detailJSON(taskID: "task-a", phase: "WAITING_DECISION", rev: "5", approvals: "[\(decided),\(nonExecutableFinal),\(correction)]")),
            "GET /api/v1/tasks/task-c": jsonResponse(json: detailJSON(taskID: "task-c", phase: "AWAITING_ACCEPTANCE", rev: "7", approvals: "[\(finalExecutable)]")),
        ])

        let items = try await makeService(transport).loadTaskList()
        XCTAssertEqual(items.map(\.taskId), ["task-a", "task-b", "task-c"])

        let a = items[0]
        XCTAssertEqual(a.phase, "WAITING_DECISION")
        XCTAssertEqual(a.rev, "5")
        XCTAssertEqual(a.pendingApprovalCount, 2)
        XCTAssertEqual(a.pendingApprovalKinds, ["CORRECTION", "FINAL"])
        XCTAssertTrue(a.hasActionableApproval)
        XCTAssertEqual(a.pendingApprovals?.map(\.approvalId), ["a-corr", "a-final"], "executable first, CORRECTION before FINAL")

        let b = items[1]
        XCTAssertEqual(b.pendingApprovals, [])
        XCTAssertEqual(b.pendingApprovalCount, 0)
        XCTAssertFalse(b.hasActionableApproval)
        XCTAssertEqual(b.phase, "RUNNING")
        XCTAssertEqual(b.rev, "3")

        let c = items[2]
        XCTAssertEqual(c.pendingApprovalCount, 1)
        XCTAssertEqual(c.pendingApprovalKinds, ["FINAL"])
        XCTAssertTrue(c.hasActionableApproval)

        let paths = transport.requests.map(\.path)
        XCTAssertEqual(paths, ["/api/v1/tasks", "/api/v1/tasks/task-a", "/api/v1/tasks/task-c"])
        XCTAssertFalse(paths.contains("/api/v1/tasks/task-b"), "non-approval phases must not trigger detail lookups")
    }

    func testListDetailFailureMarksRowUnavailableWithoutFailingList() async throws {
        let transport = MockTransport(routes: [
            "GET /api/v1/tasks": jsonResponse(json: """
            {"items":[
              {"taskId":"task-a","projectId":"P9","creator":"actor:U7","clientTaskId":"ios-a","goalVersion":"1","phase":"WAITING_DECISION","rev":"2"},
              {"taskId":"task-b","projectId":"P9","creator":"actor:U7","clientTaskId":"ios-b","goalVersion":"1","phase":"QUEUED","rev":"1"}
            ],"nextCursor":"0","hasMore":false}
            """),
            "GET /api/v1/tasks/task-a": jsonResponse(status: 500, json: #"{"code":"INTERNAL","message":"internal error"}"#),
        ])
        let items = try await makeService(transport).loadTaskList()
        XCTAssertEqual(items.count, 2)
        XCTAssertNil(items[0].pendingApprovals)
        XCTAssertNil(items[0].pendingApprovalCount)
        XCTAssertEqual(items[0].approvalsUnavailableReason, "HTTP 500 INTERNAL: internal error")
        XCTAssertEqual(items[1].pendingApprovals, [])
    }

    func testListPropagatesAuthenticationFailureFromDetail() async {
        let transport = MockTransport(routes: [
            "GET /api/v1/tasks": jsonResponse(json: """
            {"items":[{"taskId":"task-a","projectId":"P9","creator":"actor:U7","clientTaskId":"ios-a","goalVersion":"1","phase":"WAITING_DECISION","rev":"2"}],"nextCursor":"0","hasMore":false}
            """),
            "GET /api/v1/tasks/task-a": jsonResponse(status: 401, json: #"{"code":"UNAUTHENTICATED","message":"session expired"}"#),
        ])
        do {
            _ = try await makeService(transport).loadTaskList()
            XCTFail("expected unauthenticated error to propagate")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .unauthenticated)
        } catch {
            XCTFail("unexpected error: \(error)")
        }
    }

    // MARK: - Create

    func testCreateBuildsRequestWithDeterministicIdempotencyKey() async throws {
        let transport = MockTransport(routes: [
            "POST /api/v1/tasks": jsonResponse(
                status: 201,
                json: #"{"taskId":"task-9","goalVersion":"1","taskRev":"1","phase":"QUEUED","commandId":"cmd-9"}"#
            )
        ])
        var draft = TaskCreateDraft.sample(harness: "codex")
        draft.clientTaskId = "ios-task-manual-1"
        let created = try await makeService(transport).createTask(draft)
        XCTAssertEqual(created.accepted.taskId, "task-9")
        XCTAssertEqual(created.clientTaskId, "ios-task-manual-1")
        XCTAssertEqual(created.idempotencyKey, "nodeclient-task:ios-task-manual-1")

        let request = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(request.header("idempotency-key"), "nodeclient-task:ios-task-manual-1")
        let body = try request.decodeBody(TaskCreateRequest.self)
        XCTAssertEqual(body.clientTaskId, "ios-task-manual-1")
        XCTAssertEqual(body.goal, GoalText.sample())
    }

    func testCreateRejectsInvalidGoalWithoutRequest() async {
        let transport = MockTransport(routes: [:])
        var draft = TaskCreateDraft.sample(harness: "codex")
        draft.goalText = "{not json"
        do {
            _ = try await makeService(transport).createTask(draft)
            XCTFail("expected GoalParseError")
        } catch let error as GoalParseError {
            guard case .invalidJSON = error else {
                XCTFail("unexpected goal error: \(error)")
                return
            }
        } catch {
            XCTFail("unexpected error: \(error)")
        }
        XCTAssertTrue(transport.requests.isEmpty)

        draft = TaskCreateDraft.sample(harness: "codex")
        draft.nodeId = " "
        do {
            _ = try await makeService(transport).createTask(draft)
            XCTFail("expected invalidRequest")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .invalidRequest)
            XCTAssertTrue(error.message.contains("nodeId"))
        } catch {
            XCTFail("unexpected error: \(error)")
        }
        XCTAssertTrue(transport.requests.isEmpty)
    }

    // MARK: - Decide

    func testDecideUsesLoadedApprovalSnapshotAndServerOutcome() async throws {
        let transport = MockTransport(routes: [
            "POST /api/v1/approvals/approval-1/decisions": jsonResponse(
                json: #"{"decisionId":"approval-1:decision:1","approvalId":"approval-1","taskId":"task-1","choice":"CORRECT","taskRev":"4","taskPhase":"CORRECTING","approvalRev":"2","approvalState":"DECIDED","commandId":"cmd-2"}"#
            )
        ])
        let approval = makeApproval(id: "approval-1", approvalRev: "1", taskRev: "3")
        let outcome = try await makeService(transport).decide(approval: approval, choice: "CORRECT", reason: " scope checked ")

        XCTAssertEqual(outcome.approvalID, "approval-1")
        XCTAssertEqual(outcome.choice, "CORRECT")
        XCTAssertEqual(outcome.taskPhase, "CORRECTING")
        XCTAssertEqual(outcome.taskRev, "4")
        XCTAssertEqual(outcome.commandID, "cmd-2")
        XCTAssertEqual(outcome.tone, .success)
        XCTAssertTrue(outcome.message.contains("CORRECTING"))
        XCTAssertTrue(outcome.message.contains("cmd-2"))

        let request = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(request.header("idempotency-key"), "nodeclient-decision:approval-1:CORRECT:1:3")
        let body = try request.decodeBody(ApprovalDecisionRequest.self)
        XCTAssertEqual(body.expectedTaskRev, "3")
        XCTAssertEqual(body.expectedApprovalRev, "1")
        XCTAssertEqual(body.boundDigest, "sha256:bound")
        XCTAssertEqual(body.reason, "scope checked")
    }

    func testDecideRejectsNonExecutableApprovalWithoutRequest() async {
        let transport = MockTransport(routes: [:])
        let approval = makeApproval(id: "a1", executable: false)
        do {
            _ = try await makeService(transport).decide(approval: approval, choice: "CORRECT")
            XCTFail("expected conflict")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .conflict)
            XCTAssertEqual(error.code, "APPROVAL_NOT_EXECUTABLE")
            XCTAssertTrue(error.message.contains("not executable"))
        } catch {
            XCTFail("unexpected error: \(error)")
        }
        XCTAssertTrue(transport.requests.isEmpty)
    }

    func testDecideRejectsAlreadyDecidedExpiredAndUnknownChoices() async {
        let transport = MockTransport(routes: [:])
        let queryService = makeService(transport)

        do {
            _ = try await queryService.decide(approval: makeApproval(id: "a1", state: "DECIDED"), choice: "CORRECT")
            XCTFail("expected conflict")
        } catch let error as ClientError {
            XCTAssertEqual(error.code, "APPROVAL_FINAL")
        } catch {
            XCTFail("unexpected error: \(error)")
        }

        do {
            _ = try await queryService.decide(approval: makeApproval(id: "a1"), choice: "NOPE")
            XCTFail("expected invalidRequest")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .invalidRequest)
            XCTAssertTrue(error.message.contains("NOPE"))
        } catch {
            XCTFail("unexpected error: \(error)")
        }

        do {
            _ = try await queryService.decide(approval: makeApproval(id: "a1", kind: "FINAL", choices: ["ACCEPT", "RETURN"]), choice: "CORRECT")
            XCTFail("expected invalidRequest")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .invalidRequest)
        } catch {
            XCTFail("unexpected error: \(error)")
        }
        XCTAssertTrue(transport.requests.isEmpty)
    }

    func testDecidePropagatesServerConflictWithoutOptimisticOutcome() async {
        let transport = MockTransport(routes: [
            "POST /api/v1/approvals/approval-1/decisions": jsonResponse(
                status: 409,
                json: #"{"code":"APPROVAL_STALE","message":"task revision changed since approval opened"}"#
            )
        ])
        let approval = makeApproval(id: "approval-1")
        do {
            _ = try await makeService(transport).decide(approval: approval, choice: "CANCEL")
            XCTFail("expected conflict")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .conflict)
            XCTAssertEqual(error.code, "APPROVAL_STALE")
        } catch {
            XCTFail("unexpected error: \(error)")
        }
        XCTAssertEqual(transport.requests.count, 1, "the request was attempted once; nothing was retried or mutated locally")
    }

    // MARK: - Trusted mode

    func testTrustedServiceUsesCookieAndActorFromIdentity() async throws {
        let transport = MockTransport(routes: [
            "GET /api/v1/tasks": jsonResponse(json: #"{"items":[],"nextCursor":"0","hasMore":false}"#)
        ])
        let api = NodeClientAPI(
            configuration: makeTrustedConfiguration(),
            identity: makeTrustedIdentity(actor: "user:alice", projects: ["P9"]),
            transport: transport
        )
        _ = try await TaskQueryService(api: api).loadTaskList()
        let request = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(request.header("cookie"), "__Host-sinan_sso=session-cookie-value")
        XCTAssertNil(request.header("x-actor"))
        XCTAssertEqual(request.queryItems["creator"], "user:alice")
    }

    // MARK: - P3 goal revision

    func testReviseGoalSendsPreparedRequestAndReturnsOutcome() async throws {
        let transport = MockTransport(routes: [
            "POST /api/v1/tasks/task-9/goals": jsonResponse(
                status: 202,
                json: #"{"taskId":"task-9","goalVersion":"2","previousGoalVersion":"1","phase":"QUEUED","taskRev":"6","commandId":"cmd-start-2"}"#
            )
        ])
        let task = makeTaskDetail(taskID: "task-9", phase: "HOLDING", rev: "5", approvals: [], goalVersion: "1")
        let draft = GoalRevisionDraft(
            taskID: "task-9",
            expectedTaskRev: "5",
            parentGoalVersion: "1",
            reason: "narrow scope",
            goalText: GoalText.prettyJSON(GoalText.sample())
        )
        let outcome = try await makeService(transport).reviseGoal(task: task, draft: draft)
        XCTAssertEqual(outcome.title, "Goal revised to v2")
        XCTAssertEqual(outcome.accepted.commandId, "cmd-start-2")
        XCTAssertTrue(outcome.message.contains("phase QUEUED"))

        let request = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(request.method, "POST")
        XCTAssertEqual(request.path, "/api/v1/tasks/task-9/goals")
        XCTAssertTrue(request.header("idempotency-key")?.hasPrefix("nodeclient-goal:task-9:5:1:") ?? false)
        let body = try request.decodeBody(GoalRevisionRequest.self)
        XCTAssertEqual(body.expectedTaskRev, "5")
        XCTAssertEqual(body.parentGoalVersion, "1")
        XCTAssertEqual(body.reason, "narrow scope")
        XCTAssertEqual(body.goal, GoalText.sample())
    }

    func testReviseGoalConflictPropagatesWithoutLocalSuccess() async {
        let transport = MockTransport(routes: [
            "POST /api/v1/tasks/task-9/goals": jsonResponse(status: 409, json: #"{"code":"GOAL_VERSION_CONFLICT","message":"parent goal version is not the current version"}"#)
        ])
        let task = makeTaskDetail(taskID: "task-9", phase: "WAITING_DECISION", rev: "5", approvals: [], goalVersion: "1")
        let draft = GoalRevisionDraft(taskID: "task-9", expectedTaskRev: "5", parentGoalVersion: "1", reason: "r", goalText: GoalText.prettyJSON(GoalText.sample()))
        do {
            _ = try await makeService(transport).reviseGoal(task: task, draft: draft)
            XCTFail("expected conflict")
        } catch let error as ClientError {
            XCTAssertEqual(error.code, "GOAL_VERSION_CONFLICT")
            let failure = GoalRevisionPlanner.failure(for: error)
            XCTAssertTrue(failure.shouldRefresh)
            XCTAssertTrue(failure.message.contains("GOAL_VERSION_CONFLICT"))
        } catch {
            XCTFail("unexpected error: \(error)")
        }
        XCTAssertEqual(transport.requests.count, 1)
    }

    func testReviseGoalRejectsIneligiblePhaseWithoutNetwork() async {
        let transport = MockTransport(routes: [:])
        let task = makeTaskDetail(taskID: "task-9", phase: "RUNNING", rev: "5", approvals: [])
        let draft = GoalRevisionDraft(taskID: "task-9", expectedTaskRev: "5", parentGoalVersion: "1", reason: "r", goalText: GoalText.prettyJSON(GoalText.sample()))
        do {
            _ = try await makeService(transport).reviseGoal(task: task, draft: draft)
            XCTFail("expected invalidRequest")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .invalidRequest)
            XCTAssertTrue(error.message.contains("HOLDING or WAITING_DECISION"))
        } catch {
            XCTFail("unexpected error: \(error)")
        }
        XCTAssertTrue(transport.requests.isEmpty)
    }

    // MARK: - P4 controls

    func testSendControlNormalBuildsRequestAndOutcome() async throws {
        let transport = MockTransport(routes: [
            "POST /api/v1/tasks/task-9/commands": jsonResponse(
                status: 202,
                json: #"{"taskId":"task-9","commandId":"cmd-stop-1","kind":"REQUEST_STOP","status":"PENDING","phase":"STOPPING","taskRev":"7"}"#
            )
        ])
        let task = makeTaskDetail(
            taskID: "task-9",
            phase: "RUNNING",
            rev: "6",
            approvals: [],
            goalVersion: "1",
            currentRunId: "run-2",
            currentRunEpoch: "2"
        )
        let outcome = try await makeService(transport).sendControl(task: task, kind: "REQUEST_STOP", retry: false)
        XCTAssertEqual(outcome.title, "Stop requested — awaiting node confirmation")
        XCTAssertTrue(outcome.message.contains("NOT cancelled"))
        XCTAssertEqual(outcome.accepted.commandId, "cmd-stop-1")

        let request = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(request.method, "POST")
        XCTAssertEqual(request.path, "/api/v1/tasks/task-9/commands")
        XCTAssertEqual(request.header("idempotency-key"), "nodeclient-control:task-9:REQUEST_STOP:6:run-2:2")
        let body = try request.decodeBody(TaskControlRequest.self)
        XCTAssertEqual(body.expectedTaskRev, "6")
        XCTAssertEqual(body.runId, "run-2")
        XCTAssertEqual(body.epoch, "2")
        XCTAssertEqual(body.kind, "REQUEST_STOP")
        XCTAssertEqual(body.reason, "native client: request stop")
    }

    func testSendControlRetryUsesDegradedCommandKeyAndPreviousControl() async throws {
        let transport = MockTransport(routes: [
            "POST /api/v1/tasks/task-9/commands": jsonResponse(
                status: 202,
                json: #"{"taskId":"task-9","commandId":"cmd-stop-2","kind":"REQUEST_STOP","status":"PENDING","phase":"STOPPING","taskRev":"8"}"#
            )
        ])
        let degraded = makeControl(
            id: "cmd-stop-1",
            kind: "REQUEST_STOP",
            status: "UNSUPPORTED",
            runId: "run-2",
            epoch: "2",
            receipt: ControlReceipt(status: "UNSUPPORTED", reason: "native turn cancellation is not supported")
        )
        let task = makeTaskDetail(
            taskID: "task-9",
            phase: "STOPPING",
            rev: "7",
            approvals: [],
            control: degraded,
            goalVersion: "1",
            currentRunId: "run-2",
            currentRunEpoch: "2"
        )
        let outcome = try await makeService(transport).sendControl(task: task, kind: "REQUEST_STOP", retry: true)
        XCTAssertEqual(outcome.title, "Retry queued — task remains STOPPING")
        XCTAssertTrue(outcome.message.contains("cmd-stop-1"))
        XCTAssertTrue(outcome.message.contains("UNSUPPORTED"))

        let request = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(
            request.header("idempotency-key"),
            "nodeclient-control-retry:task-9:REQUEST_STOP:7:run-2:2:cmd-stop-1"
        )
        let body = try request.decodeBody(TaskControlRequest.self)
        XCTAssertEqual(body.reason, "native client: retry request stop after UNSUPPORTED")
    }

    func testSendControlConflictPropagatesWithoutLocalSuccess() async {
        let transport = MockTransport(routes: [
            "POST /api/v1/tasks/task-9/commands": jsonResponse(status: 409, json: #"{"code":"CONTROL_IN_PROGRESS","message":"control command cmd-1 is already PENDING"}"#)
        ])
        let task = makeTaskDetail(taskID: "task-9", phase: "STOPPING", rev: "7", approvals: [], control: makeControl(id: "cmd-1", status: "PENDING"))
        do {
            _ = try await makeService(transport).sendControl(task: task, kind: "REQUEST_STOP", retry: true)
            XCTFail("expected local gating or server conflict")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .invalidRequest, "local planner blocks retry while a control is in flight")
            XCTAssertTrue(error.message.contains("already PENDING"))
        } catch {
            XCTFail("unexpected error: \(error)")
        }
        XCTAssertTrue(transport.requests.isEmpty)

        // Server-side race: a fresh snapshot passed local gating, then the server reports in-flight.
        let reused = MockTransport(routes: [
            "POST /api/v1/tasks/task-9/commands": jsonResponse(status: 409, json: #"{"code":"CONTROL_IN_PROGRESS","message":"control command cmd-1 is already PENDING"}"#)
        ])
        let running = makeTaskDetail(taskID: "task-9", phase: "RUNNING", rev: "6", approvals: [], goalVersion: "1", currentRunId: "run-2", currentRunEpoch: "2")
        do {
            _ = try await makeService(reused).sendControl(task: running, kind: "CANCEL_RUN", retry: false)
            XCTFail("expected server conflict")
        } catch let error as ClientError {
            XCTAssertEqual(error.code, "CONTROL_IN_PROGRESS")
            let failure = TaskControlPlanner.failure(for: error, retry: false)
            XCTAssertTrue(failure.shouldRefresh)
        } catch {
            XCTFail("unexpected error: \(error)")
        }
        XCTAssertEqual(reused.requests.count, 1)
    }

    // MARK: - Q6 context manifests

    func testLoadContextManifestsReadsQ6AndSummarises() async throws {
        let transport = MockTransport(routes: [
            "GET /api/v1/tasks/task-9/context-manifests": jsonResponse(
                json: #"{"items":[{"manifestId":"m-1","taskId":"task-9","runId":"run-1","goalVersion":"1","p0Digest":"sha256:p0","manifestDigest":"sha256:m1","createdAt":"2026-12-23T04:00:00Z","manifest":{"goalVersion":"1","planRef":"S1","p0Digest":"sha256:p0","includedEvidence":[{"kind":"GOAL","ref":"goal:1"}],"omittedEntries":[],"summarySources":[],"renderer":{"name":"r","version":"1"},"tokenEstimate":{"method":"heuristic","value":10}}},{"manifestId":"m-2","taskId":"task-9","runId":"run-2","goalVersion":"2","p0Digest":"sha256:p0-2","manifestDigest":"sha256:m2","createdAt":"2026-12-23T04:05:00Z","manifest":{"goalVersion":"2","planRef":"S2","p0Digest":"sha256:p0-2","includedEvidence":[{"kind":"GOAL","ref":"goal:2"}],"omittedEntries":[],"summarySources":[],"renderer":{"name":"r","version":"1"},"tokenEstimate":{"method":"heuristic","value":20}}}],"nextCursor":"2","hasMore":false}"#
            )
        ])
        let page = try await makeService(transport).loadContextManifests(taskID: "task-9")
        let summaries = ContextAudit.summaries(for: page)
        XCTAssertEqual(summaries.map(\.runId), ["run-2", "run-1"])
        XCTAssertEqual(summaries.map(\.tokenEstimate), ["20 tokens (heuristic)", "10 tokens (heuristic)"])
        let request = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(request.path, "/api/v1/tasks/task-9/context-manifests")
        XCTAssertEqual(request.queryItems["limit"], "100")
        XCTAssertNil(request.queryItems["runId"])
        XCTAssertNil(request.header("idempotency-key"))
    }

    func testLoadContextManifestsFollowsPaginationAndRespectsCap() async throws {
        let transport = MockTransport { request in
            let cursor = request.queryItems["afterCursor"]
            let page = cursor == "2"
                ? "{\"items\":[\(tableTestManifestRecordJSON("m-2", "run-2"))],\"nextCursor\":\"3\",\"hasMore\":false}"
                : "{\"items\":[\(tableTestManifestRecordJSON("m-1", "run-1"))],\"nextCursor\":\"2\",\"hasMore\":true}"
            return jsonResponse(json: page)
        }
        let page = try await makeService(transport).loadContextManifests(taskID: "task-9")
        XCTAssertEqual(page.items.map(\.manifestId), ["m-1", "m-2"])
        XCTAssertFalse(page.hasMore)
        XCTAssertEqual(transport.requests.count, 2)
        XCTAssertNil(transport.requests[0].queryItems["afterCursor"])
        XCTAssertEqual(transport.requests[1].queryItems["afterCursor"], "2")
        XCTAssertEqual(transport.requests[1].queryItems["limit"], "100")

        // Cap: if the first page says hasMore, a 1-page cap reports truncation
        // rather than pretending the list is complete.
        let capTransport = MockTransport(routes: [
            "GET /api/v1/tasks/task-9/context-manifests": jsonResponse(
                json: "{\"items\":[\(tableTestManifestRecordJSON("m-1", "run-1"))],\"nextCursor\":\"2\",\"hasMore\":true}"
            )
        ])
        let capped = try await makeService(capTransport).loadContextManifests(taskID: "task-9", maxPages: 1)
        XCTAssertEqual(capped.items.map(\.manifestId), ["m-1"])
        XCTAssertTrue(capped.hasMore)
        XCTAssertEqual(capTransport.requests.count, 1)
    }
}

private func tableTestManifestRecordJSON(_ manifestID: String, _ runID: String) -> String {
    """
    {"manifestId":"\(manifestID)","taskId":"task-9","runId":"\(runID)","goalVersion":"1","p0Digest":"sha256:p0","manifestDigest":"sha256:\(manifestID)","createdAt":"2026-12-23T04:00:00Z","manifest":{"goalVersion":"1","planRef":"S1","p0Digest":"sha256:p0","includedEvidence":[{"kind":"GOAL","ref":"goal:1"}],"omittedEntries":[],"summarySources":[],"renderer":{"name":"r","version":"1"},"tokenEstimate":{"method":"heuristic","value":10}}}
    """
}
