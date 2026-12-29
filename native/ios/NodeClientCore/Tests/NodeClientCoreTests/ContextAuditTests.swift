import Foundation
import XCTest
@testable import NodeClientCore

final class ContextAuditTests: XCTestCase {
    func testSummariesAreNewestFirstAndExposeOnlySummaryMetadata() {
        let oldest = makeManifestRecord(
            manifestId: "m-1",
            taskId: "task-1",
            runId: "run-1",
            commandId: "cmd-1",
            goalVersion: "1",
            p0Digest: "sha256:p0-one",
            manifestDigest: "sha256:manifest-one",
            createdAt: "2026-12-23T04:00:00Z",
            tokenValue: 128,
            planRef: "S1",
            included: 2,
            omitted: 1,
            summaries: 1
        )
        let newest = makeManifestRecord(
            manifestId: "m-2",
            taskId: "task-1",
            runId: "run-2",
            commandId: nil,
            goalVersion: "2",
            p0Digest: "sha256:p0-two",
            manifestDigest: "sha256:manifest-two",
            createdAt: "2026-12-23T04:05:00Z",
            tokenValue: 256,
            planRef: "S2",
            included: 3,
            omitted: 0,
            summaries: 2
        )
        let page = ContextManifestPage(items: [oldest, newest], nextCursor: "2", hasMore: false)

        let summaries = ContextAudit.summaries(for: page)
        XCTAssertEqual(summaries.map(\.manifestId), ["m-2", "m-1"], "UI/CLI display newest first")
        XCTAssertEqual(summaries.map(\.runId), ["run-2", "run-1"])
        XCTAssertEqual(summaries.map(\.goalVersion), ["2", "1"])

        let first = summaries[0]
        XCTAssertEqual(first.taskId, "task-1")
        XCTAssertNil(first.commandId)
        XCTAssertEqual(first.p0Digest, "sha256:p0-two")
        XCTAssertEqual(first.manifestDigest, "sha256:manifest-two")
        XCTAssertEqual(first.createdAt, "2026-12-23T04:05:00Z")
        XCTAssertEqual(first.planRef, "S2")
        XCTAssertEqual(first.renderer, "context-renderer 1.0.0")
        XCTAssertEqual(first.tokenEstimate, "256 tokens (heuristic)")
        XCTAssertEqual(first.tokenEstimateValue, 256)
        XCTAssertEqual(first.includedEvidenceCount, 3)
        XCTAssertEqual(first.omittedEntriesCount, 0)
        XCTAssertEqual(first.summarySourcesCount, 2)
        XCTAssertEqual(first.countsText, "included 3 · omitted 0 · summary sources 2")

        let second = summaries[1]
        XCTAssertEqual(second.commandId, "cmd-1")
        XCTAssertEqual(second.tokenEstimateValue, 128)
        XCTAssertEqual(second.countsText, "included 2 · omitted 1 · summary sources 1")

        // Summary metadata must not carry raw evidence/summary refs or secret-looking content.
        let rendered = String(describing: summaries)
        XCTAssertFalse(rendered.contains("goal:0"))
        XCTAssertFalse(rendered.contains("history:0"))
        XCTAssertFalse(rendered.contains("summary:0"))
        XCTAssertFalse(rendered.contains("session-cookie"))
        XCTAssertFalse(rendered.contains("Bearer "))
    }

    func testSummaryHandlesMissingTokenEstimateAndRenderer() {
        let record = ContextManifestRecord(
            manifestId: "m-min",
            taskId: "task-1",
            runId: "run-1",
            commandId: nil,
            goalVersion: "1",
            p0Digest: "sha256:p0",
            manifestDigest: "sha256:manifest",
            createdAt: "2026-12-23T04:00:00Z",
            manifest: ContextManifest(
                goalVersion: "1",
                planRef: "S1",
                p0Digest: "sha256:p0",
                includedEvidence: [.object(["kind": .string("GOAL"), "ref": .string("goal:1")])],
                omittedEntries: [],
                summarySources: [],
                renderer: nil,
                tokenEstimate: nil,
                createdAt: nil
            )
        )
        let summary = ContextAudit.summary(for: record)
        XCTAssertNil(summary.tokenEstimate)
        XCTAssertNil(summary.tokenEstimateValue)
        XCTAssertNil(summary.renderer)
        XCTAssertEqual(summary.includedEvidenceCount, 1)
        XCTAssertEqual(summary.goalVersion, "1")
        XCTAssertEqual(summary.manifestId, "m-min")
    }

    func testEmptyPageProducesNoSummaries() {
        XCTAssertEqual(ContextAudit.summaries(for: ContextManifestPage(items: [])), [])
        XCTAssertEqual(ContextAudit.defaultLimit, 100)
    }

    func testFailureMappingHighlightsAllowlistAndAuthorization() {
        let forbidden = ContextAudit.failure(
            for: ClientError(kind: .forbidden, status: 403, code: "FORBIDDEN", message: "task read requires project access")
        )
        XCTAssertEqual(forbidden.title, "Context audit unavailable")
        XCTAssertTrue(forbidden.message.contains("FORBIDDEN"))
        XCTAssertTrue(forbidden.hint?.contains("context-manifests") ?? false)
        XCTAssertTrue(forbidden.hint?.contains("allowlist") ?? false)
        XCTAssertFalse(forbidden.shouldRefresh)

        let notFound = ContextAudit.failure(
            for: ClientError(kind: .notFound, status: 404, code: "NOT_FOUND", message: "task not found")
        )
        XCTAssertTrue(notFound.hint?.contains("context-manifests") ?? false)
        XCTAssertFalse(notFound.shouldRefresh)

        let generic = ContextAudit.failure(
            for: ClientError(kind: .server, status: 500, code: "INTERNAL", message: "boom")
        )
        XCTAssertTrue(generic.message.contains("HTTP 500 INTERNAL"))
        XCTAssertTrue(generic.shouldRefresh)

        let conflict = ContextAudit.failure(
            for: ClientError(kind: .conflict, status: 409, code: "REV_CONFLICT", message: "changed")
        )
        XCTAssertTrue(conflict.shouldRefresh)
    }
}
