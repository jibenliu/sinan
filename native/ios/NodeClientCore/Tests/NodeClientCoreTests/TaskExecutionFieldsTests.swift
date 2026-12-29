import Foundation
import XCTest
@testable import NodeClientCore

/// P2 execution/approval-policy additions: defaults keep the legacy 8-field
/// request, non-default values are sent explicitly, and local validation
/// mirrors the coordinator's enum/session/quorum rules before any network call.
final class TaskExecutionFieldsTests: XCTestCase {
    private func validDraft() -> TaskCreateDraft {
        TaskCreateDraft.sample(harness: "codex")
    }

    private func rawJSON(_ request: TaskCreateRequest) throws -> [String: Any] {
        let data = try JSONEncoder().encode(request)
        return try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
    }

    // MARK: - Defaults / legacy wire shape

    func testDefaultsPreserveLegacyDraftAndExactEightFieldBody() throws {
        let draft = validDraft()
        XCTAssertEqual(draft.deliveryType, "code")
        XCTAssertEqual(draft.workspaceMode, "auto")
        XCTAssertEqual(draft.developmentSession, "")
        XCTAssertNil(draft.trimmedDevelopmentSession)
        XCTAssertFalse(draft.makerChecker)
        XCTAssertEqual(draft.requiredApprovals, 1)
        XCTAssertTrue(TaskCreatePlanner.validate(draft).isEmpty)

        let preparation = try TaskCreatePlanner.prepare(draft)
        XCTAssertNil(preparation.request.deliveryType)
        XCTAssertNil(preparation.request.workspaceMode)
        XCTAssertNil(preparation.request.developmentSession)
        XCTAssertNil(preparation.request.approvalPolicy)
        XCTAssertTrue(NodeClientAPI.validateCreateRequest(preparation.request).isEmpty)

        let raw = try rawJSON(preparation.request)
        XCTAssertEqual(
            Set(raw.keys),
            ["clientTaskId", "projectId", "nodeId", "harness", "mode", "capabilityRef", "sopRef", "goal"],
            "default execution fields must be omitted to keep legacy requests unchanged"
        )
        XCTAssertNil(raw["deliveryType"])
        XCTAssertNil(raw["workspaceMode"])
        XCTAssertNil(raw["developmentSession"])
        XCTAssertNil(raw["approvalPolicy"])
    }

    func testSampleAndInitDefaultsRemainBackwardCompatible() {
        let fromInit = TaskCreateDraft()
        let fromSample = TaskCreateDraft.sample()
        for draft in [fromInit, fromSample] {
            XCTAssertEqual(draft.deliveryType, TaskCreateDraft.defaultDeliveryType)
            XCTAssertEqual(draft.workspaceMode, TaskCreateDraft.defaultWorkspaceMode)
            XCTAssertEqual(draft.developmentSession, "")
            XCTAssertFalse(draft.makerChecker)
            XCTAssertEqual(draft.requiredApprovals, TaskCreateDraft.defaultRequiredApprovals)
        }
    }

    // MARK: - Wire shape for non-default values

    func testNonDefaultDeliveryAndWorkspaceArePresentOnWire() throws {
        var draft = validDraft()
        draft.deliveryType = "analysis"
        draft.workspaceMode = "isolated_copy"
        XCTAssertTrue(TaskCreatePlanner.validate(draft).isEmpty)
        let preparation = try TaskCreatePlanner.prepare(draft)
        XCTAssertEqual(preparation.request.deliveryType, "analysis")
        XCTAssertEqual(preparation.request.workspaceMode, "isolated_copy")
        XCTAssertNil(preparation.request.developmentSession)
        XCTAssertNil(preparation.request.approvalPolicy)
        XCTAssertTrue(NodeClientAPI.validateCreateRequest(preparation.request).isEmpty)

        let raw = try rawJSON(preparation.request)
        XCTAssertEqual(raw["deliveryType"] as? String, "analysis")
        XCTAssertEqual(raw["workspaceMode"] as? String, "isolated_copy")
        XCTAssertNil(raw["developmentSession"])
        XCTAssertNil(raw["approvalPolicy"])
    }

    func testDevelopmentSessionAndApprovalPolicyWireShape() throws {
        var draft = validDraft()
        draft.deliveryType = "code"
        draft.workspaceMode = "git_worktree"
        draft.developmentSession = "  feature-x_1.2  "
        draft.makerChecker = true
        draft.requiredApprovals = 2
        XCTAssertTrue(TaskCreatePlanner.validate(draft).isEmpty)

        let preparation = try TaskCreatePlanner.prepare(draft)
        XCTAssertNil(preparation.request.deliveryType, "default code is omitted on the wire")
        XCTAssertEqual(preparation.request.workspaceMode, "git_worktree")
        XCTAssertEqual(preparation.request.developmentSession, "feature-x_1.2", "session is trimmed before sending")
        XCTAssertEqual(
            preparation.request.approvalPolicy,
            TaskApprovalPolicyRequest(makerChecker: true, requiredApprovals: 2)
        )
        XCTAssertTrue(NodeClientAPI.validateCreateRequest(preparation.request).isEmpty)

        let raw = try rawJSON(preparation.request)
        XCTAssertNil(raw["deliveryType"])
        XCTAssertEqual(raw["workspaceMode"] as? String, "git_worktree")
        XCTAssertEqual(raw["developmentSession"] as? String, "feature-x_1.2")
        let policy = try XCTUnwrap(raw["approvalPolicy"] as? [String: Any])
        XCTAssertEqual(policy["makerChecker"] as? Bool, true)
        XCTAssertEqual(policy["requiredApprovals"] as? Int, 2)
        XCTAssertEqual(Set(policy.keys), ["makerChecker", "requiredApprovals"])
    }

    func testMakerCheckerOnWithQuorumOneIncludesPolicyAndOffOmitsIt() throws {
        var on = validDraft()
        on.makerChecker = true
        on.requiredApprovals = 1
        let preparationOn = try TaskCreatePlanner.prepare(on)
        XCTAssertEqual(
            preparationOn.request.approvalPolicy,
            TaskApprovalPolicyRequest(makerChecker: true, requiredApprovals: 1)
        )
        let rawOn = try rawJSON(preparationOn.request)
        let policy = try XCTUnwrap(rawOn["approvalPolicy"] as? [String: Any])
        XCTAssertEqual(policy["makerChecker"] as? Bool, true)
        XCTAssertEqual(policy["requiredApprovals"] as? Int, 1)
        XCTAssertTrue(NodeClientAPI.validateCreateRequest(preparationOn.request).isEmpty)

        var off = validDraft()
        off.makerChecker = false
        off.requiredApprovals = 1
        let preparationOff = try TaskCreatePlanner.prepare(off)
        XCTAssertNil(preparationOff.request.approvalPolicy)
        XCTAssertNil(try rawJSON(preparationOff.request)["approvalPolicy"])
    }

    func testWhitespaceOnlySessionIsOmittedAndNonDefaultAnalysisNeedsNoWorkspace() throws {
        var draft = validDraft()
        draft.developmentSession = "   "
        let preparation = try TaskCreatePlanner.prepare(draft)
        XCTAssertNil(preparation.request.developmentSession)

        var analysis = validDraft()
        analysis.deliveryType = "analysis"
        let analysisPreparation = try TaskCreatePlanner.prepare(analysis)
        XCTAssertEqual(analysisPreparation.request.deliveryType, "analysis")
        XCTAssertNil(analysisPreparation.request.workspaceMode, "auto remains omitted")
    }

    // MARK: - Session regex / enum boundaries

    func testDevelopmentSessionRegexBoundaries() {
        for valid in ["a", "A1", "feature-x_1.2", "0abc", String(repeating: "a", count: 64)] {
            XCTAssertTrue(TaskCreatePlanner.isValidDevelopmentSession(valid), valid)
        }
        for invalid in ["", " ", ".abc", "-abc", "_abc", "a/b", "a b", "abc\n", "é", String(repeating: "a", count: 65)] {
            XCTAssertFalse(TaskCreatePlanner.isValidDevelopmentSession(invalid), invalid.debugDescription)
        }

        var trimmed = validDraft()
        trimmed.developmentSession = "  feature-1  "
        XCTAssertEqual(try TaskCreatePlanner.prepare(trimmed).request.developmentSession, "feature-1")

        var blank = validDraft()
        blank.developmentSession = "   "
        XCTAssertNil(try TaskCreatePlanner.prepare(blank).request.developmentSession)
    }

    func testInvalidExecutionValuesAreRejectedLocally() {
        struct InvalidCase {
            let name: String
            let mutate: (inout TaskCreateDraft) -> Void
            let expected: String
        }
        let cases: [InvalidCase] = [
            InvalidCase(name: "delivery enum", mutate: { $0.deliveryType = "fast" }, expected: TaskCreatePlanner.invalidDeliveryTypeMessage),
            InvalidCase(name: "delivery empty", mutate: { $0.deliveryType = " " }, expected: TaskCreatePlanner.invalidDeliveryTypeMessage),
            InvalidCase(name: "workspace enum", mutate: { $0.workspaceMode = "direct" }, expected: TaskCreatePlanner.invalidWorkspaceModeMessage),
            InvalidCase(name: "workspace empty", mutate: { $0.workspaceMode = "" }, expected: TaskCreatePlanner.invalidWorkspaceModeMessage),
            InvalidCase(name: "session regex", mutate: { $0.developmentSession = "bad/session" }, expected: TaskCreatePlanner.invalidDevelopmentSessionMessage),
            InvalidCase(name: "session leading dot", mutate: { $0.developmentSession = ".hidden" }, expected: TaskCreatePlanner.invalidDevelopmentSessionMessage),
            InvalidCase(name: "session too long", mutate: { $0.developmentSession = String(repeating: "s", count: 65) }, expected: TaskCreatePlanner.invalidDevelopmentSessionMessage),
            InvalidCase(name: "session with analysis", mutate: { $0.deliveryType = "analysis"; $0.developmentSession = "sess-1" }, expected: TaskCreatePlanner.developmentSessionAnalysisMessage),
            InvalidCase(name: "session with isolated_copy", mutate: { $0.workspaceMode = "isolated_copy"; $0.developmentSession = "sess-1" }, expected: TaskCreatePlanner.developmentSessionIsolatedCopyMessage),
            InvalidCase(name: "quorum low", mutate: { $0.makerChecker = true; $0.requiredApprovals = 0 }, expected: TaskCreatePlanner.invalidRequiredApprovalsMessage),
            InvalidCase(name: "quorum high", mutate: { $0.makerChecker = true; $0.requiredApprovals = 6 }, expected: TaskCreatePlanner.invalidRequiredApprovalsMessage),
            InvalidCase(name: "quorum without maker-checker", mutate: { $0.makerChecker = false; $0.requiredApprovals = 2 }, expected: TaskCreatePlanner.requiredApprovalsMakerCheckerMessage),
            InvalidCase(name: "quorum out of range without maker-checker", mutate: { $0.makerChecker = false; $0.requiredApprovals = 9 }, expected: TaskCreatePlanner.invalidRequiredApprovalsMessage),
        ]
        for item in cases {
            var draft = validDraft()
            item.mutate(&draft)
            let issues = TaskCreatePlanner.validate(draft)
            XCTAssertTrue(issues.contains(item.expected), "\(item.name): \(issues)")
            XCTAssertThrowsError(try TaskCreatePlanner.prepare(draft), item.name) { error in
                guard let clientError = error as? ClientError else {
                    return XCTFail("\(item.name): unexpected error \(error)")
                }
                XCTAssertEqual(clientError.kind, .invalidRequest, item.name)
                XCTAssertTrue(clientError.message.contains(item.expected), "\(item.name): \(clientError.message)")
            }
        }

        // Valid boundaries: quorum 1..5 with maker-checker, and a workflow that
        // the node policy (not the client) decides on (analysis + git_worktree
        // without a session) is locally accepted.
        for quorum in 1...5 {
            var draft = validDraft()
            draft.makerChecker = true
            draft.requiredApprovals = quorum
            XCTAssertTrue(TaskCreatePlanner.validate(draft).isEmpty, "quorum \(quorum)")
        }
        var analysisGit = validDraft()
        analysisGit.deliveryType = "analysis"
        analysisGit.workspaceMode = "git_worktree"
        XCTAssertTrue(TaskCreatePlanner.validate(analysisGit).isEmpty)
        var codeSessionWorktree = validDraft()
        codeSessionWorktree.workspaceMode = "git_worktree"
        codeSessionWorktree.developmentSession = "sess-1"
        XCTAssertTrue(TaskCreatePlanner.validate(codeSessionWorktree).isEmpty)
    }

    // MARK: - Request-level validation (NodeClientAPI.validateCreateRequest)

    func testRequestValidationMirrorsServerRulesAndTreatsEmptyAsOmitted() throws {
        let base = try TaskCreatePlanner.prepare(validDraft()).request
        func request(
            delivery: String? = nil,
            workspace: String? = nil,
            session: String? = nil,
            makerChecker: Bool? = nil,
            quorum: Int = 1
        ) -> TaskCreateRequest {
            TaskCreateRequest(
                clientTaskId: base.clientTaskId,
                projectId: base.projectId,
                nodeId: base.nodeId,
                harness: base.harness,
                mode: base.mode,
                capabilityRef: base.capabilityRef,
                sopRef: base.sopRef,
                goal: base.goal,
                deliveryType: delivery,
                workspaceMode: workspace,
                developmentSession: session,
                approvalPolicy: makerChecker.map { TaskApprovalPolicyRequest(makerChecker: $0, requiredApprovals: quorum) }
            )
        }

        XCTAssertTrue(NodeClientAPI.validateCreateRequest(request()).isEmpty)
        XCTAssertTrue(
            NodeClientAPI.validateCreateRequest(request(delivery: "", workspace: "", session: ""))
                .isEmpty,
            "empty optional strings are treated as omitted like the coordinator"
        )
        XCTAssertTrue(NodeClientAPI.validateCreateRequest(request(delivery: "analysis", workspace: "isolated_copy")).isEmpty)
        XCTAssertTrue(NodeClientAPI.validateCreateRequest(request(session: "sess-1", makerChecker: true, quorum: 5)).isEmpty)
        XCTAssertTrue(NodeClientAPI.validateCreateRequest(request(delivery: "code", workspace: "git_worktree", session: "sess-1")).isEmpty)

        XCTAssertTrue(
            NodeClientAPI.validateCreateRequest(request(delivery: "analysis", workspace: "auto", session: "sess-1"))
                .contains(TaskCreatePlanner.developmentSessionAnalysisMessage)
        )
        XCTAssertTrue(
            NodeClientAPI.validateCreateRequest(request(delivery: "analysis", workspace: "git_worktree", session: "sess-1"))
                .contains(TaskCreatePlanner.developmentSessionAnalysisMessage)
        )
        XCTAssertTrue(
            NodeClientAPI.validateCreateRequest(request(delivery: "code", workspace: "isolated_copy", session: "sess-1"))
                .contains(TaskCreatePlanner.developmentSessionIsolatedCopyMessage)
        )
        XCTAssertTrue(
            NodeClientAPI.validateCreateRequest(request(workspace: "isolated_copy", session: "sess-1"))
                .contains(TaskCreatePlanner.developmentSessionIsolatedCopyMessage),
            "omitted delivery defaults to code"
        )
        XCTAssertTrue(
            NodeClientAPI.validateCreateRequest(request(delivery: "analysis", session: "sess-1"))
                .contains(TaskCreatePlanner.developmentSessionAnalysisMessage)
        )
        XCTAssertTrue(
            NodeClientAPI.validateCreateRequest(request(delivery: "code", session: "sess-1", makerChecker: false, quorum: 2))
                .contains(TaskCreatePlanner.requiredApprovalsMakerCheckerMessage)
        )
        XCTAssertTrue(
            NodeClientAPI.validateCreateRequest(request(makerChecker: true, quorum: 6))
                .contains(TaskCreatePlanner.invalidRequiredApprovalsMessage)
        )
        XCTAssertTrue(
            NodeClientAPI.validateCreateRequest(request(makerChecker: true, quorum: 0))
                .contains(TaskCreatePlanner.invalidRequiredApprovalsMessage)
        )
        XCTAssertTrue(
            NodeClientAPI.validateCreateRequest(request(delivery: "fast"))
                .contains(TaskCreatePlanner.invalidDeliveryTypeMessage)
        )
        XCTAssertTrue(
            NodeClientAPI.validateCreateRequest(request(delivery: " code "))
                .contains(TaskCreatePlanner.invalidDeliveryTypeMessage),
            "request enums are not trimmed"
        )
        XCTAssertTrue(
            NodeClientAPI.validateCreateRequest(request(workspace: "direct"))
                .contains(TaskCreatePlanner.invalidWorkspaceModeMessage)
        )
        XCTAssertTrue(
            NodeClientAPI.validateCreateRequest(request(session: " bad "))
                .contains(TaskCreatePlanner.invalidDevelopmentSessionMessage),
            "request session is validated verbatim (no trimming)"
        )
        XCTAssertTrue(
            NodeClientAPI.validateCreateRequest(request(session: String(repeating: "a", count: 65)))
                .contains(TaskCreatePlanner.invalidDevelopmentSessionMessage)
        )
    }

    func testAPICreateTaskRejectsInvalidExecutionRequestBeforeNetwork() async throws {
        let transport = MockTransport(routes: [:])
        let api = NodeClientAPI(
            configuration: makeDevConfiguration(),
            identity: .dev(actor: "actor:U7"),
            transport: transport
        )
        let base = try TaskCreatePlanner.prepare(validDraft()).request
        let bad = TaskCreateRequest(
            clientTaskId: base.clientTaskId,
            projectId: base.projectId,
            nodeId: base.nodeId,
            harness: base.harness,
            mode: base.mode,
            capabilityRef: base.capabilityRef,
            sopRef: base.sopRef,
            goal: base.goal,
            deliveryType: "analysis",
            developmentSession: "sess-1"
        )
        do {
            _ = try await api.createTask(bad, idempotencyKey: "key-1")
            XCTFail("expected invalidRequest")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .invalidRequest)
            XCTAssertTrue(error.message.contains(TaskCreatePlanner.developmentSessionAnalysisMessage))
        } catch {
            XCTFail("unexpected error: \(error)")
        }
        XCTAssertTrue(transport.requests.isEmpty)

        let badPolicy = TaskCreateRequest(
            clientTaskId: base.clientTaskId,
            projectId: base.projectId,
            nodeId: base.nodeId,
            harness: base.harness,
            mode: base.mode,
            capabilityRef: base.capabilityRef,
            sopRef: base.sopRef,
            goal: base.goal,
            approvalPolicy: TaskApprovalPolicyRequest(makerChecker: false, requiredApprovals: 2)
        )
        do {
            _ = try await api.createTask(badPolicy, idempotencyKey: "key-2")
            XCTFail("expected invalidRequest")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .invalidRequest)
            XCTAssertTrue(error.message.contains(TaskCreatePlanner.requiredApprovalsMakerCheckerMessage))
        } catch {
            XCTFail("unexpected error: \(error)")
        }
        XCTAssertTrue(transport.requests.isEmpty)
    }

    func testCreateTaskSendsAdditiveFieldsAndDecodesAcceptedSession() async throws {
        let transport = MockTransport(routes: [
            "POST /api/v1/tasks": jsonResponse(
                status: 201,
                json: #"{"taskId":"task-exec","goalVersion":"1","taskRev":"1","phase":"QUEUED","commandId":"cmd-1","developmentSession":"feature-x_1.2","extra":true}"#
            )
        ])
        var draft = validDraft()
        draft.workspaceMode = "git_worktree"
        draft.developmentSession = "feature-x_1.2"
        draft.makerChecker = true
        draft.requiredApprovals = 3
        let preparation = try TaskCreatePlanner.prepare(draft)
        let api = NodeClientAPI(
            configuration: makeDevConfiguration(),
            identity: .dev(actor: "actor:U7"),
            transport: transport
        )
        let accepted = try await api.createTask(preparation.request, idempotencyKey: preparation.idempotencyKey)
        XCTAssertEqual(accepted.taskId, "task-exec")
        XCTAssertEqual(accepted.developmentSession, "feature-x_1.2")

        let request = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(request.method, "POST")
        XCTAssertEqual(request.path, "/api/v1/tasks")
        let body = try request.decodeBody(TaskCreateRequest.self)
        XCTAssertEqual(body, preparation.request)
        let raw = try XCTUnwrap(JSONSerialization.jsonObject(with: request.body ?? Data()) as? [String: Any])
        XCTAssertNil(raw["deliveryType"])
        XCTAssertEqual(raw["workspaceMode"] as? String, "git_worktree")
        XCTAssertEqual(raw["developmentSession"] as? String, "feature-x_1.2")
        let policy = try XCTUnwrap(raw["approvalPolicy"] as? [String: Any])
        XCTAssertEqual(policy["makerChecker"] as? Bool, true)
        XCTAssertEqual(policy["requiredApprovals"] as? Int, 3)
    }
}
