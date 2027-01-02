import Foundation
import XCTest
@testable import NodeClientCore

final class OutputApplyTests: XCTestCase {
    private func apply(
        status: String = "FAILED",
        reason: String = "APPLY_CONFLICT",
        paths: [String] = ["web/index.html", "web/app.js"],
        count: Int? = nil
    ) -> [String: Any] {
        [
            "taskId": "T1", "projectId": "P9", "runId": "R1", "nodeId": "N3",
            "recordedAt": "2026-12-31T01:02:03Z", "attempt": 0,
            "status": status, "reasonCode": reason,
            "conflictCount": count ?? paths.count, "conflictPaths": paths,
        ]
    }

    private func retry(_ status: String, commandID: String = "cmd-retry-1") -> [String: Any] {
        [
            "commandId": commandID, "kind": "RETRY_OUTPUT_APPLY", "status": status,
            "runId": "R1", "epoch": "1", "expectedPhase": "DONE",
            "instruction": NSNull(), "targetNodeId": "N3",
            "claimedBy": NSNull(), "nativeReceipt": NSNull(),
            "createdAt": "2026-12-31T01:02:03Z", "updatedAt": "2026-12-31T01:02:03Z",
        ]
    }

    private func task(
        apply: [String: Any]?,
        retry: [String: Any]? = nil,
        phase: String = "DONE"
    ) throws -> TaskDetail {
        var fields: [String: Any] = [
            "taskId": "T1", "projectId": "P9", "phase": phase, "rev": "3",
            "goalVersion": "1", "currentRunId": "R1", "currentRunEpoch": "1",
            "currentRunNodeId": "N3",
        ]
        fields["outputApply"] = apply
        fields["latestOutputApplyRetry"] = retry
        return try JSONDecoder().decode(
            TaskDetail.self,
            from: JSONSerialization.data(withJSONObject: fields)
        )
    }

    func testConflictShowsBoundedPathsAndRetry() throws {
        let guidance = try XCTUnwrap(OutputApplyPresentation.guidance(for: task(apply: apply())))
        XCTAssertEqual(guidance.title, "Project apply conflict")
        XCTAssertTrue(guidance.retryAvailable)
        XCTAssertTrue(guidance.message.contains("web/index.html"))
        XCTAssertTrue(guidance.message.contains("web/app.js"))
        XCTAssertTrue(guidance.message.contains("preserved"))
        var many = apply(paths: (1...20).map { "dir/file-\($0).txt" }, count: 25)
        many["conflictPaths"] = (1...20).map { "dir/file-\($0).txt" }
        let more = try XCTUnwrap(OutputApplyPresentation.guidance(for: task(apply: many)))
        XCTAssertTrue(more.message.contains("5 more conflict"))
    }

    func testRetryInFlightAndRejectedStates() throws {
        let pending = try XCTUnwrap(OutputApplyPresentation.guidance(
            for: task(apply: apply(), retry: retry("PENDING"))
        ))
        XCTAssertFalse(pending.retryAvailable)
        XCTAssertTrue(pending.message.contains("cmd-retry-1"))
        XCTAssertTrue(pending.message.contains("PENDING"))
        let rejected = try XCTUnwrap(OutputApplyPresentation.guidance(
            for: task(apply: apply(), retry: retry("REJECTED"))
        ))
        XCTAssertTrue(rejected.retryAvailable)
        XCTAssertTrue(rejected.message.contains("last retry was rejected"))
    }

    func testAppliedAndMalformedShapesAreDistinct() throws {
        let applied = try XCTUnwrap(OutputApplyPresentation.guidance(
            for: task(apply: apply(status: "APPLIED", reason: "APPLIED", paths: []))
        ))
        XCTAssertEqual(applied.title, "Accepted files applied")
        XCTAssertFalse(applied.retryAvailable)
        let skipped = try XCTUnwrap(OutputApplyPresentation.guidance(
            for: task(apply: apply(status: "SKIPPED", reason: "NO_CHANGES", paths: []))
        ))
        XCTAssertEqual(skipped.title, "No project changes to apply")
        XCTAssertNil(OutputApplyPresentation.guidance(for: try task(apply: nil)))
        XCTAssertNil(OutputApplyPresentation.guidance(
            for: try task(apply: apply(paths: [], count: 2))
        ))
        XCTAssertNil(OutputApplyPresentation.guidance(
            for: try task(apply: apply(), phase: "RUNNING")
        ))
    }

    func testRetryPlannerUsesCurrentSnapshotAndPreviousAttempt() throws {
        let first = try OutputApplyRetryPlanner.prepare(task: task(apply: apply()))
        XCTAssertEqual(first.request.kind, "RETRY_OUTPUT_APPLY")
        XCTAssertEqual(first.request.expectedTaskRev, "3")
        XCTAssertEqual(first.request.runId, "R1")
        XCTAssertEqual(first.request.epoch, "1")
        XCTAssertEqual(first.idempotencyKey, "nodeclient-output-apply-retry:T1:R1:initial")
        let retried = try task(apply: apply(), retry: retry("REJECTED"))
        XCTAssertEqual(
            try OutputApplyRetryPlanner.prepare(task: retried).idempotencyKey,
            "nodeclient-output-apply-retry:T1:R1:cmd-retry-1"
        )
        XCTAssertThrowsError(try OutputApplyRetryPlanner.prepare(
            task: task(apply: apply(), retry: retry("PENDING"))
        ))
        XCTAssertThrowsError(try OutputApplyRetryPlanner.prepare(
            task: task(apply: apply(status: "APPLIED", reason: "APPLIED", paths: []))
        ))
    }

    func testCommandValidationAllowsOnlyTheRetryKindWithTheRetryShape() {
        let request = TaskControlRequest(
            expectedTaskRev: "3", runId: "R1", epoch: "1",
            kind: "RETRY_OUTPUT_APPLY", reason: "native client: retry project apply"
        )
        XCTAssertTrue(NodeClientAPI.validateTaskControlRequest(request).isEmpty)
        let withInstruction = TaskControlRequest(
            expectedTaskRev: "3", runId: "R1", epoch: "1",
            kind: "RETRY_OUTPUT_APPLY", reason: "native client: retry project apply",
            instruction: "write files"
        )
        XCTAssertFalse(NodeClientAPI.validateTaskControlRequest(withInstruction).isEmpty)
        let unknown = TaskControlRequest(
            expectedTaskRev: "3", runId: "R1", epoch: "1",
            kind: "UNKNOWN_KIND", reason: "native client"
        )
        XCTAssertTrue(NodeClientAPI.validateTaskControlRequest(unknown).contains {
            $0.contains("RETRY_OUTPUT_APPLY")
        })
    }
}
