import Foundation
import XCTest
@testable import NodeClientCore

final class ApprovalPlannerTests: XCTestCase {
    func testCorrectionChoiceOptionsCoverAllFourChoicesInServerOrder() {
        let approval = makeApproval(kind: "CORRECTION", choices: ["REQUEST_REVISION", "CORRECT", "CANCEL", "REPLAN"])
        let options = ApprovalPlanner.options(for: approval)
        XCTAssertEqual(options.map(\.choice), ["REQUEST_REVISION", "CORRECT", "CANCEL", "REPLAN"])
        XCTAssertTrue(options.allSatisfy(\.isSupported))
        XCTAssertEqual(options.first { $0.choice == "CANCEL" }?.isDestructive, true)
        XCTAssertEqual(options.first { $0.choice == "CORRECT" }?.isDestructive, false)
        XCTAssertEqual(options.first { $0.choice == "CORRECT" }?.label, "Approve correction")
        XCTAssertEqual(options.first { $0.choice == "REPLAN" }?.label, "Replan")
        XCTAssertEqual(options.first { $0.choice == "REQUEST_REVISION" }?.label, "Request revision")
        XCTAssertEqual(options.first { $0.choice == "CANCEL" }?.label, "Cancel")
        for option in options {
            XCTAssertFalse(option.detail.isEmpty)
            XCTAssertNotNil(option.confirmationTitle)
            XCTAssertNotNil(option.confirmationMessage)
        }
        XCTAssertTrue(options.first { $0.choice == "CANCEL" }?.confirmationMessage?.contains("STOPPING") ?? false)
        XCTAssertTrue(options.first { $0.choice == "CANCEL" }?.confirmationMessage?.contains("APPLIED") ?? false)
        XCTAssertTrue(options.first { $0.choice == "REPLAN" }?.confirmationMessage?.contains("P3") ?? false)
    }

    func testFinalChoiceOptions() {
        let approval = makeApproval(kind: "FINAL", choices: ["RETURN", "ACCEPT"])
        let options = ApprovalPlanner.options(for: approval)
        XCTAssertEqual(options.map(\.choice), ["RETURN", "ACCEPT"])
        XCTAssertTrue(options.allSatisfy(\.isSupported))
        XCTAssertEqual(options.first { $0.choice == "ACCEPT" }?.isDestructive, false)
        XCTAssertEqual(options.first { $0.choice == "RETURN" }?.isDestructive, true)
        XCTAssertTrue(options.first { $0.choice == "RETURN" }?.confirmationMessage?.contains("RUNNING") ?? false)
    }

    func testUnknownKindAndUnknownOrMismatchedChoicesAreMarkedUnsupported() {
        let unknownKind = makeApproval(kind: "CUSTOM", choices: ["CORRECT"])
        let unknownOptions = ApprovalPlanner.options(for: unknownKind)
        XCTAssertEqual(unknownOptions.count, 1)
        XCTAssertFalse(unknownOptions[0].isSupported)
        XCTAssertTrue(unknownOptions[0].detail.contains("Unsupported approval kind"))

        let correction = makeApproval(kind: "CORRECTION", choices: ["CORRECT", "ACCEPT", "SOMETHING_NEW"])
        let options = ApprovalPlanner.options(for: correction)
        XCTAssertEqual(options.first { $0.choice == "CORRECT" }?.isSupported, true)
        XCTAssertEqual(options.first { $0.choice == "ACCEPT" }?.isSupported, false)
        XCTAssertEqual(options.first { $0.choice == "SOMETHING_NEW" }?.isSupported, false)
    }

    func testBuildRequestUsesSnapshotRevisionsAndTrimsReason() throws {
        let approval = makeApproval(id: "approval-7", approvalRev: "2", taskRev: "5", boundDigest: "sha256:digest-7")
        let request = try ApprovalPlanner.buildRequest(approval: approval, choice: "CORRECT", reason: "  looks good  ")
        XCTAssertEqual(request.choice, "CORRECT")
        XCTAssertEqual(request.expectedTaskRev, "5")
        XCTAssertEqual(request.expectedApprovalRev, "2")
        XCTAssertEqual(request.boundDigest, "sha256:digest-7")
        XCTAssertEqual(request.reason, "looks good")

        let blankReason = try ApprovalPlanner.buildRequest(approval: approval, choice: "CORRECT", reason: "   ")
        XCTAssertNil(blankReason.reason)

        let noReason = try ApprovalPlanner.buildRequest(approval: approval, choice: "CORRECT")
        XCTAssertNil(noReason.reason)
    }

    func testIdempotencyKeyIsDeterministicPerSnapshotAndChoice() {
        let approval = makeApproval(id: "approval-7", approvalRev: "2", taskRev: "5")
        XCTAssertEqual(
            ApprovalPlanner.idempotencyKey(approval: approval, choice: "CORRECT"),
            "nodeclient-decision:approval-7:CORRECT:2:5"
        )
        XCTAssertNotEqual(
            ApprovalPlanner.idempotencyKey(approval: approval, choice: "CANCEL"),
            ApprovalPlanner.idempotencyKey(approval: approval, choice: "CORRECT")
        )
        let bumped = makeApproval(id: "approval-7", approvalRev: "2", taskRev: "6")
        XCTAssertNotEqual(
            ApprovalPlanner.idempotencyKey(approval: approval, choice: "CORRECT"),
            ApprovalPlanner.idempotencyKey(approval: bumped, choice: "CORRECT")
        )
    }

    func testOutcomeNeverClaimsUnconfirmedCancellation() {
        let approval = makeApproval(id: "a1", kind: "CORRECTION", choices: ["CANCEL"])
        let response = ApprovalDecisionResponse(
            decisionId: "a1:decision:1",
            taskRev: "4",
            taskPhase: "STOPPING",
            approvalId: "a1",
            approvalRev: "2",
            approvalState: "DECIDED",
            choice: "CANCEL",
            commandId: "cmd-2",
            taskId: "task-1"
        )
        let outcome = ApprovalPlanner.outcome(for: response, approval: approval)
        XCTAssertEqual(outcome.tone, .warning)
        XCTAssertEqual(outcome.title, "Cancel requested")
        XCTAssertEqual(outcome.taskPhase, "STOPPING")
        XCTAssertEqual(outcome.commandID, "cmd-2")
        XCTAssertTrue(outcome.message.contains("not cancelled yet"))
        XCTAssertTrue(outcome.message.contains("APPLIED"))
        XCTAssertFalse(outcome.message.contains("Task is CANCELLED"))
        XCTAssertFalse(outcome.title.contains("Cancelled"))
    }

    func testOutcomeForConfirmedCancellationOnlyWhenServerReportsCancelled() {
        let approval = makeApproval(id: "a1", kind: "CORRECTION", choices: ["CANCEL"])
        let response = ApprovalDecisionResponse(
            decisionId: "a1:decision:1",
            taskRev: "4",
            taskPhase: "CANCELLED",
            approvalId: "a1",
            choice: "CANCEL",
            commandId: "cmd-2"
        )
        let outcome = ApprovalPlanner.outcome(for: response, approval: approval)
        XCTAssertEqual(outcome.tone, .success)
        XCTAssertTrue(outcome.title.contains("cancelled"))
    }

    func testOutcomesForCorrectReplanRevisionAcceptReturn() {
        let correction = makeApproval(id: "a1", kind: "CORRECTION")
        let correct = ApprovalPlanner.outcome(
            for: ApprovalDecisionResponse(decisionId: "d1", taskRev: "4", taskPhase: "CORRECTING", approvalId: "a1", choice: "CORRECT", commandId: "cmd-2"),
            approval: correction
        )
        XCTAssertEqual(correct.tone, .success)
        XCTAssertEqual(correct.title, "Correction approved")
        XCTAssertTrue(correct.message.contains("CORRECTING"))
        XCTAssertTrue(correct.message.contains("cmd-2"))
        XCTAssertEqual(correct.approvalID, "a1")

        let replan = ApprovalPlanner.outcome(
            for: ApprovalDecisionResponse(decisionId: "d2", taskRev: "4", taskPhase: "WAITING_DECISION", approvalId: "a1", choice: "REPLAN", commandId: "cmd-3"),
            approval: correction
        )
        XCTAssertEqual(replan.tone, .info)
        XCTAssertEqual(replan.title, "Replan recorded")
        XCTAssertTrue(replan.message.contains("WAITING_DECISION"))
        XCTAssertTrue(replan.message.contains("P3"))
        XCTAssertTrue(replan.message.contains("cmd-3"))

        let revision = ApprovalPlanner.outcome(
            for: ApprovalDecisionResponse(decisionId: "d3", taskRev: "4", taskPhase: "WAITING_DECISION", approvalId: "a1", choice: "REQUEST_REVISION"),
            approval: correction
        )
        XCTAssertEqual(revision.tone, .info)
        XCTAssertEqual(revision.title, "Revision requested")
        XCTAssertTrue(revision.message.contains("No command was queued"))
        XCTAssertTrue(revision.message.contains("P3"))
        XCTAssertNil(revision.commandID)

        let final = makeApproval(id: "a2", kind: "FINAL", choices: ["ACCEPT", "RETURN"])
        let accept = ApprovalPlanner.outcome(
            for: ApprovalDecisionResponse(decisionId: "d4", taskRev: "9", taskPhase: "DONE", approvalId: "a2", choice: "ACCEPT"),
            approval: final
        )
        XCTAssertEqual(accept.tone, .success)
        XCTAssertTrue(accept.title.contains("DONE"))
        XCTAssertTrue(accept.message.contains("DONE"))

        let returned = ApprovalPlanner.outcome(
            for: ApprovalDecisionResponse(decisionId: "d5", taskRev: "9", taskPhase: "RUNNING", approvalId: "a2", choice: "RETURN", commandId: "cmd-4"),
            approval: final
        )
        XCTAssertEqual(returned.tone, .warning)
        XCTAssertEqual(returned.title, "Returned for revision")
        XCTAssertTrue(returned.message.contains("RUNNING"))
        XCTAssertTrue(returned.message.contains("cmd-4"))
    }

    func testOutcomeWithoutServerPhaseDoesNotInventState() {
        let approval = makeApproval(id: "a1", kind: "CORRECTION")
        let outcome = ApprovalPlanner.outcome(
            for: ApprovalDecisionResponse(decisionId: "d1", taskRev: "4", approvalId: "a1", choice: "CORRECT"),
            approval: approval
        )
        XCTAssertNil(outcome.taskPhase)
        XCTAssertFalse(outcome.message.contains("CORRECTING"))
        XCTAssertTrue(outcome.message.contains("recorded CORRECT"))

        let unknown = ApprovalPlanner.outcome(
            for: ApprovalDecisionResponse(decisionId: "d2", taskRev: "4", choice: "SOMETHING"),
            approval: approval
        )
        XCTAssertEqual(unknown.tone, .info)
        XCTAssertEqual(unknown.title, "Decision recorded")
        XCTAssertEqual(unknown.approvalID, "a1", "falls back to the loaded approval id when the response omits it")
    }

    func testValidationErrorCodesAndMessages() {
        XCTAssertThrowsError(try ApprovalPlanner.buildRequest(approval: makeApproval(state: "EXPIRED"), choice: "CORRECT")) { error in
            XCTAssertEqual((error as? ClientError)?.code, "APPROVAL_FINAL")
        }
        XCTAssertThrowsError(try ApprovalPlanner.buildRequest(approval: makeApproval(executable: false), choice: "CORRECT")) { error in
            XCTAssertEqual((error as? ClientError)?.code, "APPROVAL_NOT_EXECUTABLE")
        }
        XCTAssertThrowsError(try ApprovalPlanner.buildRequest(approval: makeApproval(choices: ["CANCEL"]), choice: "CORRECT")) { error in
            XCTAssertEqual((error as? ClientError)?.kind, .invalidRequest)
        }
        XCTAssertThrowsError(try ApprovalPlanner.buildRequest(approval: makeApproval(kind: "FINAL", choices: ["CORRECT"]), choice: "CORRECT")) { error in
            XCTAssertEqual((error as? ClientError)?.kind, .invalidRequest)
        }
        XCTAssertThrowsError(try ApprovalPlanner.buildRequest(approval: makeApproval(boundDigest: " "), choice: "CORRECT")) { error in
            XCTAssertEqual((error as? ClientError)?.kind, .invalidRequest)
        }
    }
}
