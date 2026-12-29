import Foundation
import XCTest
@testable import NodeClientCore

final class OutputReceiptTests: XCTestCase {
    private let baseline = "sha256:" + String(repeating: "a", count: 64)

    private func receipt(_ status: String, _ reason: String) -> [String: Any] {
        ["taskId": "T1", "projectId": "P9", "runId": "R1", "nodeId": "N3",
         "recordedAt": "2026-12-30T13:00:00Z", "status": status, "reasonCode": reason]
    }

    private var exported: [String: Any] {
        var r = receipt("EXPORTED", "EXPORTED")
        r["baselineDigest"] = baseline
        r["manifestDigest"] = "sha256:" + String(repeating: "b", count: 64)
        r["markerDigest"] = "sha256:" + String(repeating: "c", count: 64)
        r["fileCount"] = 2
        r["deletedCount"] = 1
        r["directoryName"] = "T1"
        return r
    }

    private func guidance(_ r: [String: Any]?, phase: String = "DONE") throws -> TaskGuidance? {
        var fields: [String: Any] = [
            "taskId": "T1", "projectId": "P9", "phase": phase, "rev": "1",
            "goalVersion": "1", "currentRunId": "R1", "currentRunNodeId": "N3"
        ]
        fields["outputReceipt"] = r
        let task = try JSONDecoder().decode(TaskDetail.self, from: JSONSerialization.data(withJSONObject: fields))
        return TaskPresentation.outputGuidance(for: task)
    }

    func testExportAndNoChangesAreDistinctFromMerge() throws {
        let guidance = try XCTUnwrap(self.guidance(exported))
        XCTAssertEqual(guidance.title, "Worker exported changes")
        XCTAssertTrue(guidance.message.contains("Merge status is separate"))
        var applied = exported
        applied["appliedToSource"] = true
        XCTAssertTrue(try XCTUnwrap(self.guidance(applied)?.message)
            .contains("applied to the project directory"))
        var none = receipt("SKIPPED", "NO_CHANGES")
        none["manifestDigest"] = baseline
        none["baselineDigest"] = baseline
        none["fileCount"] = 0
        none["deletedCount"] = 0
        XCTAssertEqual(try self.guidance(none)?.title, "No changes to export")
        none["deletedCount"] = 2
        XCTAssertEqual(try self.guidance(none)?.title, "Export unconfirmed")
    }

    func testSkippedAndFailedReasons() throws {
        for reason in ["NOT_CONFIGURED", "WORKSPACE_MISSING", "QUARANTINED"] {
            XCTAssertEqual(try guidance(receipt("SKIPPED", reason))?.title, "Export skipped")
        }
        for reason in [
            "PERMISSION_DENIED", "SNAPSHOT_MISMATCH", "OUTPUT_INVALID", "EXPORT_FAILED",
            "APPLY_CONFLICT", "APPLY_FAILED",
        ] {
            XCTAssertEqual(try guidance(receipt("FAILED", reason))?.title, "Export failed")
        }
    }

    func testUnverifiedReportIsNeverSuccess() throws {
        XCTAssertNil(try guidance(exported, phase: "RUNNING"))
        XCTAssertEqual(try guidance(nil)?.title, "Export unconfirmed")
        let invalid: [String: Any] = [
            "taskId": "T2", "projectId": "P8", "nodeId": "N1", "runId": "R2",
            "fileCount": "x", "deletedCount": -1, "markerDigest": "bad", "manifestDigest": baseline,
            "directoryName": "../T1", "reasonCode": "UNKNOWN", "recordedAt": "invalid"
        ]
        for (key, value) in invalid {
            var r = exported
            r[key] = value
            XCTAssertEqual(try guidance(r)?.title, "Export unconfirmed", key)
        }
    }
}
