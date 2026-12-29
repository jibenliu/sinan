import XCTest
@testable import NodeClientCore

/// Regression tests for removing the implicit Codex default from task creation:
/// the form starts with no harness, a node pick never selects one, Create needs
/// an explicit Codex/Claude choice, and both explicit choices work.
final class CreateHarnessTests: XCTestCase {
    private func node(reportedHarness: String?) -> NodeInfo {
        NodeInfo(
            nodeId: "N3",
            capabilityRef: "K1",
            lastSeen: "2026-12-23T04:00:00Z",
            online: true,
            availableActions: ["write"],
            environment: NodeEnvironmentInfo(harness: reportedHarness)
        )
    }

    func testInitialDraftHasNoHarnessSelected() {
        let fresh = TaskCreateDraft()
        let sample = TaskCreateDraft.sample()
        XCTAssertEqual(fresh.harness, "")
        XCTAssertEqual(sample.harness, "")
        XCTAssertFalse(fresh.isHarnessSelected)
        XCTAssertFalse(sample.isHarnessSelected)
    }

    func testCreateCannotSubmitWithoutExplicitHarness() throws {
        let draft = TaskCreateDraft.sample()
        let issues = TaskCreatePlanner.validate(draft)
        XCTAssertTrue(issues.contains(TaskCreatePlanner.missingHarnessMessage), "issues: \(issues)")

        XCTAssertThrowsError(try TaskCreatePlanner.prepare(draft)) { error in
            guard let clientError = error as? ClientError else {
                return XCTFail("unexpected error: \(error)")
            }
            XCTAssertEqual(clientError.kind, .invalidRequest)
            XCTAssertTrue(clientError.message.contains("Select a harness explicitly"))
        }

        let request = TaskCreateRequest(
            clientTaskId: "id-1",
            projectId: "P9",
            nodeId: "N3",
            harness: "",
            mode: "MANAGED_WRITE",
            capabilityRef: "K1",
            sopRef: "sop",
            goal: GoalText.sample()
        )
        let requestIssues = NodeClientAPI.validateCreateRequest(request)
        XCTAssertTrue(requestIssues.contains(TaskCreatePlanner.missingHarnessMessage), "issues: \(requestIssues)")
    }

    func testSelectingNodeDoesNotAutoFillHarness() {
        var draft = TaskCreateDraft.sample()
        draft.selectNode(node(reportedHarness: "codex"))
        XCTAssertEqual(draft.nodeId, "N3")
        XCTAssertEqual(draft.capabilityRef, "K1")
        XCTAssertEqual(draft.harness, "", "reportedHarness must not be inferred into the form")
        XCTAssertFalse(draft.isHarnessSelected)

        draft.harness = "claude"
        draft.selectNode(node(reportedHarness: "codex"))
        XCTAssertEqual(draft.harness, "claude", "an explicit selection must be preserved on node pick")
    }

    func testExplicitCodexAndClaudeWork() throws {
        for harness in TaskCreateDraft.harnessOptions {
            let draft = TaskCreateDraft.sample(harness: harness)
            XCTAssertTrue(draft.isHarnessSelected)
            XCTAssertTrue(TaskCreatePlanner.validate(draft).isEmpty)
            let prepared = try TaskCreatePlanner.prepare(draft)
            XCTAssertEqual(prepared.request.harness, harness)
            XCTAssertTrue(NodeClientAPI.validateCreateRequest(prepared.request).isEmpty)
        }
    }

    func testUnknownOrWhitespaceHarnessIsRejected() {
        for raw in [" ", "gpt", "CODEX"] {
            let draft = TaskCreateDraft.sample(harness: raw)
            XCTAssertFalse(draft.isHarnessSelected, "raw: \(raw.debugDescription)")
            let issues = TaskCreatePlanner.validate(draft)
            XCTAssertTrue(issues.contains(where: { $0.contains("harness") }), "issues: \(issues)")
            XCTAssertThrowsError(try TaskCreatePlanner.prepare(draft)) { error in
                XCTAssertTrue((error as? ClientError)?.kind == .invalidRequest)
            }
        }
    }
}
