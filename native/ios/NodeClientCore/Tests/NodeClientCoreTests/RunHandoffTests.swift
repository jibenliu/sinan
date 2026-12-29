import XCTest
@testable import NodeClientCore

final class RunHandoffTests: XCTestCase {
    // MARK: - Fixtures

    private func assertionsJSON(
        total: Int = 9,
        pass: Int = 9,
        fail: Int = 0,
        unknown: Int = 0,
        missing: Int = 0,
        missingIDs: [JSONValue] = []
    ) -> JSONValue {
        .object([
            "total": .number(Double(total)),
            "PASS": .number(Double(pass)),
            "FAIL": .number(Double(fail)),
            "UNKNOWN": .number(Double(unknown)),
            "pass": .number(Double(pass)),
            "fail": .number(Double(fail)),
            "unknown": .number(Double(unknown)),
            "byStatus": .object([
                "PASS": .number(Double(pass)),
                "FAIL": .number(Double(fail)),
                "UNKNOWN": .number(Double(unknown)),
            ]),
            "missing": .number(Double(missing)),
            "missingAssertionIds": .array(missingIDs),
        ])
    }

    private func handoffFields() -> [String: JSONValue] {
        let approvalOne: JSONValue = .object([
            "approvalId": .string("approval-1"),
            "kind": .string("FINAL"),
            "state": .string("DECIDED"),
            "choice": .string("RETURN"),
            "decisionRef": .string("D1"),
            "approvalRev": .string("2"),
            "createdAt": .string("2026-12-23T06:00:00Z"),
            "updatedAt": .string("2026-12-23T06:05:00Z"),
        ])
        let approvalTwo: JSONValue = .object([
            "approvalId": .string("approval-2"),
            "kind": .string("CORRECTION"),
            "state": .string("DECIDED"),
            "choice": .string("REPLAN"),
            "decisionRef": .string("D2"),
            "approvalRev": .string("3"),
            "createdAt": .string("2026-12-23T06:10:00Z"),
            "updatedAt": .string("2026-12-23T06:15:00Z"),
        ])
        let digests: [JSONValue] = [.string("sha256:m1"), .string("sha256:m2")]
        return [
            "handoffId": .string("handoff-1"),
            "taskId": .string("task-1"),
            "fromRunId": .string("run-1"),
            "fromEpoch": .string("1"),
            "fromGoalVersion": .string("1"),
            "toRunId": .string("run-2"),
            "toEpoch": .string("2"),
            "toGoalVersion": .string("2"),
            "priorWorkspaceRev": .string("W1"),
            "priorBundleId": .string("bundle-1"),
            "priorBundleRef": .string("B1"),
            "priorArtifactRef": .string("artifact:W1"),
            "priorBundleEligible": .bool(true),
            "priorBundleDigest": .string("sha256:prior-bundle"),
            "assertions": assertionsJSON(),
            "assertionSummary": assertionsJSON(),
            "priorApprovals": .array([approvalOne, approvalTwo]),
            "priorApprovalCount": .number(2),
            "priorManifests": .object([
                "count": .number(2),
                "digests": .array(digests),
                "truncated": .bool(false),
            ]),
            "priorManifestCount": .number(2),
            "priorManifestDigests": .array(digests),
            "instructionRefs": .object([
                "prior": .string("user-message:prior-run"),
                "new": .string("user-message:new-run"),
            ]),
            "unresolvedEffects": .array([.string("call:X1")]),
            "handoffDigest": .string("sha256:handoff-digest"),
            "createdAt": .string("2026-12-23T07:00:00Z"),
            "truncated": .bool(false),
        ]
    }

    private func handoff() -> JSONValue {
        .object(handoffFields())
    }

    private func task(handoff raw: JSONValue?, currentRunID: String? = "run-2") -> TaskDetail {
        TaskDetail(
            taskId: "task-1",
            projectId: "P9",
            creator: "actor:U7",
            clientTaskId: "ios-task-1",
            goalVersion: "2",
            phase: "PREPARING",
            rev: "6",
            currentRunId: currentRunID,
            currentRunEpoch: "2",
            latestControlCommand: nil,
            latestHandoff: raw,
            goal: nil,
            approvals: []
        )
    }

    // MARK: - Missing / malformed

    func testMissingHandoffForNilAndNull() {
        if case .missing = RunHandoffParser.state(for: task(handoff: nil)) {} else {
            XCTFail("nil latestHandoff must be missing")
        }
        if case .missing = RunHandoffParser.state(for: task(handoff: .null)) {} else {
            XCTFail("null latestHandoff must be missing")
        }
        if case .missing = RunHandoffParser.state(for: .null) {} else {
            XCTFail("null raw handoff must be missing")
        }
        XCTAssertFalse(RunHandoffState.missing.isAvailable)
    }

    func testMalformedHandoffIsNotAnObjectAndNeverEchoesRawData() {
        let raw = JSONValue.string("<img src=x onerror=alert(1)>")
        if case .malformed(let reason) = RunHandoffParser.state(for: task(handoff: raw)) {
            XCTAssertEqual(reason, "handoff summary is not an object")
            XCTAssertFalse(reason.contains("img"))
        } else {
            XCTFail("non-object latestHandoff must be malformed")
        }
        if case .malformed = RunHandoffParser.state(for: task(handoff: .array([.string("x")]))) {} else {
            XCTFail("array latestHandoff must be malformed")
        }
        XCTAssertTrue(RunHandoffParser.malformedMessage.contains("malformed handoff data"))
        XCTAssertTrue(RunHandoffParser.malformedMessage.contains("No handoff fields are shown"))
        XCTAssertTrue(RunHandoffParser.malformedMessage.contains("task controls are unaffected"))
    }

    // MARK: - Full normalization

    func testFullHandoffNormalizesSummaryBundleApprovalsManifestsAndEffects() throws {
        guard case .available(let h) = RunHandoffParser.state(for: task(handoff: handoff())) else {
            return XCTFail("expected available handoff")
        }
        XCTAssertEqual(h.handoffID, "handoff-1")
        XCTAssertEqual(h.fromRunID, "run-1")
        XCTAssertEqual(h.fromEpoch, "1")
        XCTAssertEqual(h.fromGoalVersion, "1")
        XCTAssertEqual(h.toRunID, "run-2")
        XCTAssertEqual(h.toEpoch, "2")
        XCTAssertEqual(h.toGoalVersion, "2")
        XCTAssertEqual(h.runTransitionBadge, "run-1 → run-2")
        XCTAssertEqual(h.priorWorkspaceRev, "W1")
        XCTAssertEqual(h.priorBundleID, "bundle-1")
        XCTAssertEqual(h.priorBundleRef, "B1")
        XCTAssertEqual(h.priorArtifactRef, "artifact:W1")
        XCTAssertEqual(h.priorBundleEligible, "true")
        XCTAssertEqual(h.priorBundleDigest, "sha256:prior-bundle")
        XCTAssertTrue(h.hasBundle)
        XCTAssertEqual(h.priorApprovalCount, 2)
        XCTAssertEqual(h.priorManifestCount, 2)
        XCTAssertEqual(h.priorManifestDigests, ["sha256:m1", "sha256:m2"])
        XCTAssertFalse(h.priorManifestsNodeTruncated)
        XCTAssertFalse(h.nodeTruncated)
        XCTAssertFalse(h.displayTruncated)
        XCTAssertTrue(h.warnings.isEmpty, "unexpected warnings: \(h.warnings)")
        XCTAssertEqual(h.missingFieldCount, 0)
        XCTAssertEqual(h.handoffDigest, "sha256:handoff-digest")
        XCTAssertEqual(h.createdAt, "2026-12-23T07:00:00Z")
        XCTAssertEqual(h.assertions.total, 9)
        XCTAssertEqual(h.assertions.pass, 9)
        XCTAssertEqual(h.assertions.fail, 0)
        XCTAssertEqual(h.assertions.unknown, 0)
        XCTAssertEqual(h.assertions.missing, 0)
        XCTAssertEqual(h.assertions.summaryText, "total 9 · PASS 9 · FAIL 0 · UNKNOWN 0 · missing 0")
        XCTAssertEqual(h.priorApprovals.count, 2)
        XCTAssertEqual(h.priorApprovals[0].approvalID, "approval-1")
        XCTAssertEqual(h.priorApprovals[0].headline, "FINAL · DECIDED · choice RETURN · approval-1")
        XCTAssertEqual(h.priorApprovals[0].detailLine, "decisionRef D1 · approvalRev 2")
        XCTAssertEqual(h.priorApprovals[1].kind, "CORRECTION")
        XCTAssertEqual(h.priorApprovals[1].choice, "REPLAN")
        XCTAssertEqual(h.instructionRefsPrior, "user-message:prior-run")
        XCTAssertEqual(h.instructionRefsNew, "user-message:new-run")
        XCTAssertEqual(h.unresolvedEffects, ["call:X1"])
    }

    func testToRunIDMismatchAddsAdvisoryWarning() {
        guard case .available(let h) = RunHandoffParser.state(for: task(handoff: handoff(), currentRunID: "run-3")) else {
            return XCTFail("expected available handoff")
        }
        XCTAssertTrue(h.warnings.contains(where: { $0.contains("Handoff toRunId run-2 differs from currentRunId run-3") }))
        XCTAssertTrue(h.warnings.contains(where: { $0.contains("advisory prior-run context only") }))
        XCTAssertFalse(h.displayTruncated)
    }

    func testEmptyListsAndNullBundleEligibleUsePlaceholders() {
        var fields = handoffFields()
        fields["priorApprovals"] = .array([])
        fields["priorApprovalCount"] = .number(0)
        fields["priorManifests"] = .object(["count": .number(0), "digests": .array([]), "truncated": .bool(false)])
        fields["priorManifestCount"] = .number(0)
        fields["priorManifestDigests"] = .array([])
        fields["unresolvedEffects"] = .array([])
        fields["priorBundleEligible"] = .null
        fields["priorBundleId"] = .null
        fields["priorBundleRef"] = .null
        fields["priorArtifactRef"] = .null
        fields["priorBundleDigest"] = .null
        fields["priorWorkspaceRev"] = .null
        guard case .available(let h) = RunHandoffParser.state(for: task(handoff: .object(fields))) else {
            return XCTFail("expected available handoff")
        }
        XCTAssertEqual(h.priorApprovals, [])
        XCTAssertEqual(h.priorApprovalCount, 0)
        XCTAssertEqual(h.priorManifestCount, 0)
        XCTAssertEqual(h.priorManifestDigests, [])
        XCTAssertEqual(h.unresolvedEffects, [])
        XCTAssertEqual(h.priorBundleEligible, "—")
        XCTAssertEqual(h.priorWorkspaceRev, "—")
        XCTAssertEqual(h.priorBundleID, "—")
        XCTAssertFalse(h.hasBundle)
        XCTAssertFalse(h.displayTruncated)
        XCTAssertTrue(h.warnings.isEmpty, "unexpected warnings: \(h.warnings)")
    }

    // MARK: - Caps and truncation

    func testCapsListsRefsAndFlagsDisplayTruncation() {
        var fields = handoffFields()
        let approvals: [JSONValue] = (0..<17).map { index in
            .object([
                "approvalId": .string("approval-\(index)"),
                "kind": .string("CORRECTION"),
                "state": .string("DECIDED"),
                "choice": .string("CORRECT"),
                "decisionRef": .string("D\(index)"),
                "approvalRev": .string("2"),
                "createdAt": .string("2026-12-23T06:00:00Z"),
                "updatedAt": .string("2026-12-23T06:05:00Z"),
            ])
        }
        fields["priorApprovals"] = .array(approvals)
        fields["priorApprovalCount"] = .number(17)
        let digests: [JSONValue] = (0..<33).map { .string("sha256:digest-\($0)") }
        fields["priorManifests"] = .object(["count": .number(33), "digests": .array(digests), "truncated": .bool(false)])
        fields["priorManifestDigests"] = .array(digests)
        fields["priorManifestCount"] = .number(33)
        fields["assertions"] = assertionsJSON(total: 30, pass: 20, fail: 0, unknown: 0, missing: 17, missingIDs: (0..<17).map { .string("assert-\($0)") })
        fields["unresolvedEffects"] = .array((0..<33).map { .string("call:E\($0)") })
        fields["handoffId"] = .string(String(repeating: "h", count: 200))
        fields["priorWorkspaceRev"] = .string(String(repeating: "w", count: 200))
        fields["truncated"] = .bool(true)

        guard case .available(let h) = RunHandoffParser.state(for: task(handoff: .object(fields))) else {
            return XCTFail("expected available handoff")
        }
        XCTAssertEqual(h.priorApprovals.count, RunHandoffParser.maxApprovals)
        XCTAssertEqual(h.priorApprovalCount, 17)
        XCTAssertEqual(h.priorManifestDigests.count, RunHandoffParser.maxManifestDigests)
        XCTAssertEqual(h.priorManifestCount, 33)
        XCTAssertEqual(h.assertions.missing, 17)
        XCTAssertEqual(h.assertions.missingAssertionIDs.count, RunHandoffParser.maxMissingAssertions)
        XCTAssertEqual(h.unresolvedEffects.count, RunHandoffParser.maxUnresolvedEffects)
        XCTAssertTrue(h.displayTruncated)
        XCTAssertTrue(h.nodeTruncated)
        XCTAssertTrue(h.approvalsCapped)
        XCTAssertTrue(h.manifestDigestsCapped)
        XCTAssertTrue(h.missingAssertionsCapped)
        XCTAssertTrue(h.unresolvedEffectsCapped)
        XCTAssertTrue(h.handoffID.hasSuffix("…"))
        XCTAssertEqual(h.handoffID.unicodeScalars.count, RunHandoffParser.maxIDChars)
        XCTAssertTrue(h.priorWorkspaceRev.hasSuffix("…"))
        XCTAssertEqual(h.priorWorkspaceRev.unicodeScalars.count, RunHandoffParser.maxIDChars)
        XCTAssertTrue(h.warnings.contains(where: { $0.contains("Showing 16 of 17 prior approvals") }))
        XCTAssertTrue(h.warnings.contains(where: { $0.contains("Showing 32 of 33 prior manifest digests") }))
        XCTAssertTrue(h.warnings.contains(where: { $0.contains("Approval list bounded to 16") }))
        XCTAssertTrue(h.warnings.contains(where: { $0.contains("Manifest digest list bounded to 32") }))
        XCTAssertTrue(h.warnings.contains(where: { $0.contains("missing assertion ids") }))
        XCTAssertTrue(h.warnings.contains(where: { $0.contains("unresolved effects") }))
        XCTAssertTrue(h.warnings.contains(where: { $0.contains("Long handoff text fields were truncated") }))
        XCTAssertTrue(h.warnings.contains(where: { $0.contains("marked truncated") }))
    }

    func testManifestNodeTruncationAndCountMismatchWarnings() {
        var fields = handoffFields()
        fields["priorManifests"] = .object([
            "count": .number(5),
            "digests": .array([.string("sha256:m1")]),
            "truncated": .bool(true),
        ])
        fields["priorManifestCount"] = .number(5)
        fields["priorManifestDigests"] = .array([.string("sha256:m1")])
        guard case .available(let h) = RunHandoffParser.state(for: task(handoff: .object(fields))) else {
            return XCTFail("expected available handoff")
        }
        XCTAssertEqual(h.priorManifestCount, 5)
        XCTAssertEqual(h.priorManifestDigests, ["sha256:m1"])
        XCTAssertTrue(h.priorManifestsNodeTruncated)
        XCTAssertTrue(h.displayTruncated)
        XCTAssertTrue(h.warnings.contains(where: { $0.contains("Showing 1 of 5 prior manifest digests") }))
        XCTAssertTrue(h.warnings.contains(where: { $0.contains("prior manifest list was marked truncated") }))
    }

    // MARK: - Best-effort malformed / missing fields

    func testMissingAndMalformedFieldsAreBestEffortWithWarnings() {
        var fields: [String: JSONValue] = [:]
        fields["handoffId"] = .string("handoff-1")
        fields["fromRunId"] = .string("run-1")
        fields["toRunId"] = .string("run-2")
        fields["priorApprovals"] = .array([
            .string("not-an-object"),
            .object([
                "approvalId": .string("approval-9"),
                "kind": .string("FINAL"),
                "state": .string("PENDING"),
                "approvalRev": .number(2),
                "choice": .null,
                "decisionRef": .null,
            ]),
        ])
        fields["priorApprovalCount"] = .number(4)
        fields["priorManifests"] = .string("oops")
        fields["priorManifestDigests"] = .array([.string("sha256:m1")])
        fields["priorManifestCount"] = .string("bad")
        fields["assertionSummary"] = assertionsJSON(total: 2, pass: 1, fail: 1, unknown: 0, missing: 0)
        fields["step"] = .string("ignored")
        fields["instructionRefs"] = .string("bad")
        fields["unresolvedEffects"] = .string("not-array")
        fields["priorBundleEligible"] = .string("yes")
        fields["truncated"] = .string("true")

        guard case .available(let h) = RunHandoffParser.state(for: task(handoff: .object(fields))) else {
            return XCTFail("expected best-effort available handoff")
        }
        XCTAssertEqual(h.handoffID, "handoff-1")
        XCTAssertEqual(h.fromEpoch, "—")
        XCTAssertEqual(h.toEpoch, "—")
        XCTAssertEqual(h.fromGoalVersion, "—")
        XCTAssertEqual(h.toRunID, "run-2")
        XCTAssertEqual(h.handoffDigest, "—")
        XCTAssertEqual(h.createdAt, "—")
        XCTAssertEqual(h.priorApprovalCount, 4)
        XCTAssertEqual(h.priorApprovals.count, 1)
        XCTAssertEqual(h.priorApprovals[0].approvalID, "approval-9")
        XCTAssertEqual(h.priorApprovals[0].choice, "—")
        XCTAssertEqual(h.priorApprovals[0].decisionRef, "—")
        XCTAssertEqual(h.priorApprovals[0].approvalRev, "2")
        XCTAssertEqual(h.priorManifestDigests, ["sha256:m1"])
        XCTAssertEqual(h.priorManifestCount, 1)
        XCTAssertFalse(h.priorManifestsNodeTruncated)
        XCTAssertEqual(h.assertions.total, 2)
        XCTAssertEqual(h.assertions.pass, 1)
        XCTAssertEqual(h.assertions.fail, 1)
        XCTAssertEqual(h.priorBundleEligible, "—")
        XCTAssertFalse(h.nodeTruncated, "non-boolean truncated is not treated as node truncation")
        XCTAssertTrue(h.displayTruncated, "approval count > shown marks display truncation")
        XCTAssertTrue(h.warnings.contains(where: { $0.contains("malformed prior approval entry was omitted") }))
        XCTAssertTrue(h.warnings.contains(where: { $0.contains("priorManifests was not an object") }))
        XCTAssertTrue(h.warnings.contains(where: { $0.contains("instructionRefs was not an object") }))
        XCTAssertTrue(h.warnings.contains(where: { $0.contains("unresolvedEffects was not an array") }))
        XCTAssertTrue(h.warnings.contains(where: { $0.contains("handoff field(s) were missing or malformed") }))
        XCTAssertTrue(h.warnings.contains(where: { $0.contains("Showing 1 of 4 prior approvals") }))
        XCTAssertGreaterThan(h.missingFieldCount, 0)
    }

    func testMalformedPriorApprovalsNonArrayDisplaysNoApprovals() {
        var fields = handoffFields()
        fields["priorApprovals"] = .object(["nope": .bool(true)])
        fields["priorApprovalCount"] = .number(2)
        guard case .available(let h) = RunHandoffParser.state(for: task(handoff: .object(fields))) else {
            return XCTFail("expected available handoff")
        }
        XCTAssertEqual(h.priorApprovals, [])
        XCTAssertEqual(h.priorApprovalCount, 2)
        XCTAssertTrue(h.warnings.contains(where: { $0.contains("priorApprovals was not an array") }))
        XCTAssertTrue(h.warnings.contains(where: { $0.contains("Showing 0 of 2 prior approvals") }))
    }

    // MARK: - Sanitization / literal text

    func testHandoffSanitizesControlCharactersAndKeepsMarkupLiteral() {
        var fields = handoffFields()
        fields["priorWorkspaceRev"] = .string("W1\u{0000}\r\n<script>alert(1)</script>")
        fields["priorArtifactRef"] = .string("artifact:\tW1")
        fields["unresolvedEffects"] = .array([.string("call:<img src=x onerror=alert(1)>\u{0007}")])
        fields["instructionRefs"] = .object([
            "prior": .string("user:\nline1\n<script>run</script>"),
            "new": .string("user:new"),
        ])
        guard case .available(let h) = RunHandoffParser.state(for: task(handoff: .object(fields))) else {
            return XCTFail("expected available handoff")
        }
        XCTAssertFalse(h.priorWorkspaceRev.unicodeScalars.contains(where: { $0.value == 0 || $0.value == 0x0A || $0.value == 0x0D || $0.value == 0x07 }))
        XCTAssertTrue(h.priorWorkspaceRev.contains("<script>alert(1)</script>"), "literal markup is preserved as plain text")
        XCTAssertTrue(h.priorWorkspaceRev.contains("\u{FFFD}"), "NUL is replaced with U+FFFD")
        XCTAssertFalse(h.priorArtifactRef.contains("\t"))
        XCTAssertFalse(h.unresolvedEffects[0].unicodeScalars.contains(where: { $0.value == 7 }))
        XCTAssertTrue(h.unresolvedEffects[0].contains("<img src=x onerror=alert(1)>"))
        XCTAssertFalse(h.instructionRefsPrior.contains("\n"))
        XCTAssertTrue(h.instructionRefsPrior.contains("<script>run</script>"))
        XCTAssertEqual(h.instructionRefsNew, "user:new")
        XCTAssertFalse(h.displayTruncated)
    }

    func testRequiredFieldBoundsAndTruncationWarning() {
        var fields = handoffFields()
        fields["handoffId"] = .string(String(repeating: "a", count: 130))
        fields["fromRunId"] = .string(String(repeating: "b", count: 130))
        fields["toEpoch"] = .string(String(repeating: "c", count: 40))
        fields["createdAt"] = .string(String(repeating: "d", count: 80))
        fields["handoffDigest"] = .string(String(repeating: "e", count: 140))
        fields["fromEpoch"] = .array([]) // malformed non-scalar for required string field
        fields["toRunId"] = .array([])
        guard case .available(let h) = RunHandoffParser.state(for: task(handoff: .object(fields), currentRunID: nil)) else {
            return XCTFail("expected available handoff")
        }
        XCTAssertEqual(h.handoffID.unicodeScalars.count, 128)
        XCTAssertTrue(h.handoffID.hasSuffix("…"))
        XCTAssertEqual(h.fromRunID.unicodeScalars.count, 128)
        XCTAssertEqual(h.toEpoch.unicodeScalars.count, 32)
        XCTAssertEqual(h.createdAt.unicodeScalars.count, 64)
        XCTAssertEqual(h.handoffDigest.unicodeScalars.count, 128)
        XCTAssertEqual(h.fromEpoch, "—")
        XCTAssertEqual(h.toRunID, "—")
        XCTAssertTrue(h.displayTruncated)
        XCTAssertTrue(h.warnings.contains(where: { $0.contains("Long handoff text fields were truncated") }))
        XCTAssertTrue(h.warnings.contains(where: { $0.contains("handoff field(s) were missing or malformed") }))
    }

    // MARK: - Advisory note / raw exclusion

    func testAdvisoryNoteCoversA4P0AndNodeValidation() {
        let note = RunHandoffParser.advisoryNote
        XCTAssertTrue(note.contains("Advisory prior-run context only"))
        XCTAssertTrue(note.contains("never grants write permission, expands allow policy or overrides P0, hard guard or deny rules"))
        XCTAssertTrue(note.contains("P0 and the current goal remain authoritative"))
        XCTAssertTrue(note.contains("approval and A4 still govern execution"))
        XCTAssertTrue(note.contains("node validates the current run"))
        XCTAssertTrue(note.contains("not an authorization or A4 override"))
    }

    func testUnknownRawFieldsAreNotExposedInSummary() {
        var fields = handoffFields()
        fields["workspaceContents"] = .string("SECRET-WORKSPACE")
        fields["prompt"] = .string("SECRET-PROMPT")
        fields["rawManifest"] = .object(["includedEvidence": .string("SECRET-EVIDENCE")])
        fields["boundFacts"] = .object(["token": .string("SECRET-TOKEN")])
        guard case .available(let h) = RunHandoffParser.state(for: task(handoff: .object(fields))) else {
            return XCTFail("expected available handoff")
        }
        let rendered = [
            h.handoffID, h.fromRunID, h.toRunID, h.priorWorkspaceRev, h.priorBundleID,
            h.priorBundleRef, h.priorArtifactRef, h.priorBundleDigest, h.handoffDigest, h.createdAt,
            h.instructionRefsPrior, h.instructionRefsNew,
        ].joined(separator: "|") + h.priorManifestDigests.joined(separator: "|") + h.unresolvedEffects.joined(separator: "|")
        XCTAssertFalse(rendered.contains("SECRET-WORKSPACE"))
        XCTAssertFalse(rendered.contains("SECRET-PROMPT"))
        XCTAssertFalse(rendered.contains("SECRET-EVIDENCE"))
        XCTAssertFalse(rendered.contains("SECRET-TOKEN"))
    }

    func testRunTransitionHelper() {
        let transition = RunHandoffParser.runTransition(from: handoff())
        XCTAssertEqual(transition?.fromRunID, "run-1")
        XCTAssertEqual(transition?.toRunID, "run-2")
        XCTAssertNil(RunHandoffParser.runTransition(from: nil))
        XCTAssertNil(RunHandoffParser.runTransition(from: .string("bad")))
        XCTAssertNil(RunHandoffParser.runTransition(from: .object(["fromRunId": .string("run-1")])))
    }

    // MARK: - Q1 decoding

    func testTaskDetailDecodesLatestHandoffAndTakeoverRawStates() throws {
        let decoder = JSONDecoder()
        let withHandoff = Data("""
        {
          "taskId": "task-1",
          "projectId": "P9",
          "goalVersion": "2",
          "phase": "PREPARING",
          "rev": "6",
          "currentRunId": "run-2",
          "currentRunEpoch": "2",
          "currentRunNodeId": "N3",
          "latestHandoff": {"handoffId": "handoff-1", "fromRunId": "run-1", "toRunId": "run-2"},
          "latestTakeover": {"takeoverId": "takeover-1", "state": "CLAIMED", "fromRunId": "run-1", "targetNodeId": "N3"}
        }
        """.utf8)
        let detail = try decoder.decode(TaskDetail.self, from: withHandoff)
        guard case .available(let h) = RunHandoffParser.state(for: detail) else {
            return XCTFail("expected available handoff")
        }
        XCTAssertEqual(h.handoffID, "handoff-1")
        XCTAssertEqual(detail.currentRunNodeId, "N3")
        XCTAssertEqual(RunHandoffParser.runTransition(from: detail.latestHandoff)?.toRunID, "run-2")
        guard case .available(let takeover) = TakeoverPlanner.latestState(for: detail) else {
            return XCTFail("expected available latestTakeover")
        }
        XCTAssertEqual(takeover.takeoverID, "takeover-1")
        XCTAssertEqual(takeover.stateLabel, "CLAIMED")

        let nullHandoff = Data("""
        {"taskId":"task-1","projectId":"P9","goalVersion":"1","phase":"RUNNING","rev":"4","currentRunId":"run-1","latestHandoff":null,"latestTakeover":null}
        """.utf8)
        let nullDetail = try decoder.decode(TaskDetail.self, from: nullHandoff)
        if case .missing = RunHandoffParser.state(for: nullDetail) {} else {
            XCTFail("null latestHandoff must be missing")
        }
        XCTAssertNil(nullDetail.latestTakeover)

        let malformedHandoff = Data("""
        {"taskId":"task-1","projectId":"P9","goalVersion":"1","phase":"RUNNING","rev":"4","latestHandoff":"broken"}
        """.utf8)
        let malformedDetail = try decoder.decode(TaskDetail.self, from: malformedHandoff)
        if case .malformed = RunHandoffParser.state(for: malformedDetail) {} else {
            XCTFail("string latestHandoff must be malformed")
        }
        let malformedTakeover = Data("""
        {"taskId":"task-1","projectId":"P9","goalVersion":"1","phase":"RUNNING","rev":"4","latestTakeover":["broken"]}
        """.utf8)
        let malformedTakeoverDetail = try decoder.decode(TaskDetail.self, from: malformedTakeover)
        if case .malformed = TakeoverPlanner.latestState(for: malformedTakeoverDetail) {} else {
            XCTFail("array latestTakeover must be malformed")
        }
    }
}
