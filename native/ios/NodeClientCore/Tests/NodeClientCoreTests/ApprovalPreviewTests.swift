import Foundation
import XCTest
@testable import NodeClientCore

final class ApprovalPreviewTests: XCTestCase {
    private func file(
        path: String? = "web/index.html",
        status: String? = "MODIFIED",
        additions: Int? = 12,
        deletions: Int? = 4,
        binary: Bool = false,
        protected: Bool = false,
        outsideAllow: Bool = false,
        truncated: Bool? = nil,
        diff: String? = nil,
        extra: [String: JSONValue] = [:]
    ) -> JSONValue {
        var object: [String: JSONValue] = [:]
        if let path { object["path"] = .string(path) }
        if let status { object["status"] = .string(status) }
        if let additions { object["additions"] = .number(Double(additions)) }
        if let deletions { object["deletions"] = .number(Double(deletions)) }
        object["binary"] = .bool(binary)
        object["protected"] = .bool(protected)
        object["outsideAllow"] = .bool(outsideAllow)
        if let truncated { object["truncated"] = .bool(truncated) }
        if let diff { object["diff"] = .string(diff) }
        for (key, value) in extra { object[key] = value }
        return .object(object)
    }

    private func preview(
        schemaVersion: String = "1",
        workspaceRev: String = "W0",
        baselineDigest: String? = "sha256:baseline-0",
        generatedAt: String = "2026-12-23T05:00:00Z",
        previewDigest: String? = "sha256:preview-a1",
        files: [JSONValue],
        fileCount: Int? = nil,
        truncated: Bool = false,
        redactions: JSONValue? = .number(2)
    ) -> JSONValue {
        var object: [String: JSONValue] = [
            "schemaVersion": .string(schemaVersion),
            "workspaceRev": .string(workspaceRev),
            "generatedAt": .string(generatedAt),
            "files": .array(files),
            "fileCount": .number(Double(fileCount ?? files.count)),
            "truncated": .bool(truncated),
        ]
        if let baselineDigest { object["baselineDigest"] = .string(baselineDigest) }
        if let previewDigest { object["previewDigest"] = .string(previewDigest) }
        if let redactions { object["redactions"] = redactions }
        return .object(object)
    }

    private func approval(
        preview: JSONValue?,
        boundWorkspaceRev: String = "W0",
        kind: String = "CORRECTION",
        executable: Bool = true
    ) -> Approval {
        var facts: [String: JSONValue] = [
            "taskId": .string("task-1"),
            "runId": .string("run-1"),
            "epoch": .string("1"),
            "workspaceRev": .string(boundWorkspaceRev),
            "goalVersion": .string("1"),
        ]
        if let preview { facts["preview"] = preview }
        return makeApproval(
            kind: kind,
            choices: kind == "FINAL" ? ["ACCEPT", "RETURN"] : ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            executable: executable,
            boundFacts: facts
        )
    }

    private func samplePreview() -> JSONValue {
        preview(files: [
            file(path: "web/index.html", status: "MODIFIED", additions: 12, deletions: 4, diff: "@@ -1,2 +1,3 @@\n-<h1>Old</h1>\n+<h1>New</h1>\n+<p>Preview</p>"),
            file(path: "web/notes.md", status: "ADDED", additions: 3, deletions: 0, protected: true, diff: "@@ -0,0 +1,2 @@\n+note one\n+note two"),
            file(path: "secrets/.env", status: "MODIFIED", additions: 1, deletions: 1, outsideAllow: true, diff: "@@ -1 +1 @@\n-TOKEN=old\n+TOKEN=[REDACTED]"),
            file(path: "assets/logo.png", status: "ADDED", additions: 0, deletions: 0, binary: true, diff: "binary-diff-should-not-render"),
        ], fileCount: 4, redactions: .number(2))
    }

    // MARK: - Missing / malformed / available states

    func testApprovalWithoutPreviewIsMissing() {
        let state = ApprovalPreviewParser.state(for: approval(preview: nil))
        XCTAssertEqual(state, .missing)
        XCTAssertFalse(state.isAvailable)

        let explicitNull = approval(preview: .null)
        XCTAssertEqual(ApprovalPreviewParser.state(for: explicitNull), .missing)

        let noFacts = makeApproval(boundFacts: nil)
        XCTAssertEqual(ApprovalPreviewParser.state(for: noFacts), .missing)
        XCTAssertTrue(ApprovalPreviewParser.missingMessage.contains("No preview available"))
        XCTAssertTrue(ApprovalPreviewParser.missingMessage.contains("decisions and authorization are unchanged"))
    }

    func testMalformedWholePreviewIsReportedWithoutEchoingRawContent() {
        for raw in [
            JSONValue.string("not-an-object"),
            JSONValue.array([.string("x")]),
            JSONValue.number(1),
        ] {
            let state = ApprovalPreviewParser.state(for: approval(preview: raw))
            XCTAssertEqual(state, .malformed(reason: "preview is not an object"))
        }

        let missingFiles = ApprovalPreviewParser.state(for: approval(preview: .object(["workspaceRev": .string("W0")])))
        XCTAssertEqual(missingFiles, .malformed(reason: "preview.files is missing or not an array"))

        let filesNotArray = ApprovalPreviewParser.state(
            for: approval(preview: .object(["workspaceRev": .string("W0"), "files": .string("nope")]))
        )
        XCTAssertEqual(filesNotArray, .malformed(reason: "preview.files is missing or not an array"))

        let message = ApprovalPreviewParser.malformedMessage(reason: "preview is not an object")
        XCTAssertTrue(message.contains("Preview unavailable: malformed preview data (preview is not an object)"))
        XCTAssertTrue(message.contains("No preview available"))
        XCTAssertTrue(message.contains("Decision buttons and authorization are unchanged"))
    }

    func testFullPreviewNormalizesSummaryFilesFlagsAndWarnings() throws {
        let raw = samplePreview()
        let parsedApproval = approval(preview: raw)
        let state = ApprovalPreviewParser.state(for: parsedApproval)
        guard case .available(let preview) = state else {
            return XCTFail("expected available preview, got \(state)")
        }

        XCTAssertEqual(preview.schemaVersion, "1")
        XCTAssertEqual(preview.workspaceRev, "W0")
        XCTAssertEqual(preview.baselineDigest, "sha256:baseline-0")
        XCTAssertEqual(preview.generatedAt, "2026-12-23T05:00:00Z")
        XCTAssertEqual(preview.previewDigest, "sha256:preview-a1")
        XCTAssertEqual(preview.fileCount, 4)
        XCTAssertEqual(preview.fileCountText, "4")
        XCTAssertEqual(preview.files.count, 4)
        XCTAssertEqual(preview.additions, 16)
        XCTAssertEqual(preview.deletions, 5)
        XCTAssertFalse(preview.nodeTruncated)
        XCTAssertFalse(preview.displayTruncated)
        XCTAssertEqual(preview.redactions, 2)
        XCTAssertEqual(preview.redactionLabels, [])
        XCTAssertEqual(preview.redactionsText, "2")
        XCTAssertEqual(preview.protectedFileCount, 1)
        XCTAssertEqual(preview.outsideAllowFileCount, 1)
        XCTAssertTrue(preview.hasWarningFiles)

        let first = preview.files[0]
        XCTAssertEqual(first.path, "web/index.html")
        XCTAssertEqual(first.status, "MODIFIED")
        XCTAssertEqual(first.additions, 12)
        XCTAssertEqual(first.deletions, 4)
        XCTAssertFalse(first.binary)
        XCTAssertFalse(first.protected)
        XCTAssertFalse(first.outsideAllow)
        XCTAssertFalse(first.displayTruncated)
        XCTAssertTrue(first.hasDisplayableDiff)
        XCTAssertEqual(first.diffText.split(separator: "\n", omittingEmptySubsequences: false).count, 4)
        XCTAssertTrue(first.diffText.contains("+<h1>New</h1>"))
        XCTAssertFalse(first.diffOmittedForBudget)

        let protectedFile = preview.files[1]
        XCTAssertTrue(protectedFile.protected)
        XCTAssertFalse(protectedFile.outsideAllow)
        let outsideFile = preview.files[2]
        XCTAssertFalse(outsideFile.protected)
        XCTAssertTrue(outsideFile.outsideAllow)
        let binaryFile = preview.files[3]
        XCTAssertTrue(binaryFile.binary)
        XCTAssertFalse(binaryFile.hasDisplayableDiff, "binary diff must never be rendered")
        XCTAssertTrue(binaryFile.diffText.contains("binary-diff-should-not-render"), "parser keeps bounded text; the UI/CLI must skip it for binary")

        let warnings = preview.warnings.joined(separator: " | ")
        XCTAssertTrue(warnings.contains("Preview flags: 1 protected file(s), 1 outsideAllow file(s). These flags are advisory and do not grant permissions."))
        XCTAssertTrue(warnings.contains("2 credential-like value(s) were redacted in diff excerpts by the node."))

        // The preview is advisory only and never changes approval gating.
        XCTAssertTrue(parsedApproval.isExecutable)
        XCTAssertEqual(ApprovalPlanner.options(for: parsedApproval).map(\.choice), ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"])
        let withoutPreview = approval(preview: nil)
        XCTAssertEqual(ApprovalPlanner.options(for: withoutPreview).map(\.choice), ApprovalPlanner.options(for: parsedApproval).map(\.choice))
        let requestWith = try ApprovalPlanner.buildRequest(approval: parsedApproval, choice: "CORRECT")
        let requestWithout = try ApprovalPlanner.buildRequest(approval: withoutPreview, choice: "CORRECT")
        XCTAssertEqual(requestWith, requestWithout)
        XCTAssertEqual(requestWith.expectedTaskRev, parsedApproval.taskRev)
        XCTAssertEqual(requestWith.boundDigest, parsedApproval.boundDigest)
        XCTAssertEqual(ApprovalPlanner.idempotencyKey(approval: parsedApproval, choice: "CORRECT"), ApprovalPlanner.idempotencyKey(approval: withoutPreview, choice: "CORRECT"))
    }

    func testFinalPreviewWarnsWhenDigestMissingButCorrectionDoesNot() {
        let raw = preview(previewDigest: nil, files: [file()])
        guard case .available(let correction) = ApprovalPreviewParser.state(for: approval(preview: raw, kind: "CORRECTION")) else {
            return XCTFail("expected correction preview")
        }
        XCTAssertFalse(correction.warnings.contains { $0.contains("previewDigest is missing") })

        guard case .available(let final) = ApprovalPreviewParser.state(for: approval(preview: raw, kind: "FINAL")) else {
            return XCTFail("expected final preview")
        }
        XCTAssertTrue(final.warnings.contains { $0.contains("Preview previewDigest is missing or not a string.") })
    }

    func testWorkspaceRevMismatchIsAdvisoryWarning() {
        let raw = preview(workspaceRev: "W9", files: [file()])
        guard case .available(let parsed) = ApprovalPreviewParser.state(for: approval(preview: raw, boundWorkspaceRev: "W0")) else {
            return XCTFail("expected preview")
        }
        XCTAssertTrue(parsed.warnings.contains {
            $0.contains("Preview workspaceRev W9 differs from approval boundFacts.workspaceRev W0; A4 revalidation remains authoritative.")
        })
        // Still renderable; no gate changes.
        XCTAssertTrue(approval(preview: raw, boundWorkspaceRev: "W0").isExecutable)
    }

    // MARK: - Best-effort malformed entries / field issues

    func testMalformedEntriesAndFieldsAreOmittedOrBestEffortWithWarnings() {
        let raw = preview(
            files: [
                .null,
                file(path: "ok.txt", status: "ADDED", additions: 1, deletions: 0, diff: "+ok"),
                file(path: "missing-fields.txt", status: "MODIFIED", additions: nil, deletions: nil, diff: nil),
            ],
            fileCount: 4,
            truncated: false
        )
        guard case .available(let parsed) = ApprovalPreviewParser.state(for: approval(preview: raw)) else {
            return XCTFail("expected available preview")
        }
        XCTAssertEqual(parsed.malformedFiles, 1)
        XCTAssertEqual(parsed.fieldIssues, 2)
        XCTAssertEqual(parsed.files.map(\.path), ["ok.txt", "missing-fields.txt"])
        XCTAssertEqual(parsed.files[1].status, "MODIFIED")
        XCTAssertEqual(parsed.files[1].additions, 0)
        XCTAssertEqual(parsed.files[1].deletions, 0)
        XCTAssertEqual(parsed.fileCount, 4)
        XCTAssertEqual(parsed.fileCountText, "4 (showing 2)")
        let warnings = parsed.warnings.joined(separator: " | ")
        XCTAssertTrue(warnings.contains("1 malformed file entry was omitted."))
        XCTAssertTrue(warnings.contains("2 malformed file field(s) were rendered best-effort."))
        XCTAssertTrue(warnings.contains("Preview fileCount 4 differs from 3 file entries."))
        XCTAssertTrue(parsed.files[1].path.hasSuffix("missing-fields.txt"))
    }

    func testInvalidFileCountFallsBackToEntryCountWithWarning() {
        var raw = preview(files: [file()], redactions: nil)
        if case .object(var object) = raw {
            object.removeValue(forKey: "fileCount")
            raw = .object(object)
        }
        guard case .available(let parsed) = ApprovalPreviewParser.state(for: approval(preview: raw)) else {
            return XCTFail("expected available preview")
        }
        XCTAssertEqual(parsed.fileCount, 1)
        XCTAssertTrue(parsed.warnings.contains("Preview fileCount is missing or invalid; using the number of file entries."))
        XCTAssertEqual(parsed.redactions, 0)
        XCTAssertEqual(parsed.redactionsText, "0")
    }

    // MARK: - Bounds / escaping

    func testHugePreviewIsBoundedAndXSSStaysLiteralText() {
        let xss = "<img src=x onerror=\"window.pwned=1\">"
        let script = "<script>window.pwned=2</script>"
        var files: [JSONValue] = []
        let hugeDiff = ([("+" + xss)] + (1...199).map { "+line-\($0)" }).joined(separator: "\n")
        files.append(
            file(
                path: "\(script).txt",
                status: "ADDED",
                additions: 1,
                deletions: 0,
                protected: true,
                outsideAllow: true,
                truncated: true,
                diff: hugeDiff
            )
        )
        files.append(
            file(
                path: "binary-\(script).bin",
                status: "MODIFIED",
                additions: 0,
                deletions: 0,
                binary: true,
                diff: "binary-secret-\(xss)"
            )
        )
        for index in 2..<30 {
            let diff = (0..<120).map { "+payload-\(index)-\($0)-\(String(repeating: "y", count: 200))" }.joined(separator: "\n")
            files.append(
                file(
                    path: "src/file-\(index).js",
                    status: index % 2 == 0 ? "MODIFIED" : "ADDED",
                    additions: index,
                    deletions: 1,
                    diff: diff
                )
            )
        }
        let raw = preview(
            schemaVersion: "1",
            workspaceRev: "\(xss)W0",
            baselineDigest: script,
            generatedAt: xss,
            previewDigest: "\(script)sha256:x",
            files: files,
            fileCount: 30,
            truncated: true,
            redactions: .array([.string("sk-test-123"), .string("ghp_test456"), .string("eyJ_test789")])
        )
        guard case .available(let parsed) = ApprovalPreviewParser.state(for: approval(preview: raw, boundWorkspaceRev: "\(xss)W0")) else {
            return XCTFail("expected available preview")
        }

        XCTAssertEqual(parsed.files.count, ApprovalPreviewParser.maxFiles)
        XCTAssertTrue(parsed.filesCapped)
        XCTAssertEqual(parsed.fileCountText, "30 (showing 24)")
        XCTAssertTrue(parsed.nodeTruncated)
        XCTAssertTrue(parsed.displayTruncated)
        XCTAssertEqual(parsed.redactions, 3)
        XCTAssertEqual(parsed.redactionLabels, ["sk-test-123", "ghp_test456", "eyJ_test789"])
        XCTAssertEqual(parsed.protectedFileCount, 1)
        XCTAssertEqual(parsed.outsideAllowFileCount, 1)
        XCTAssertGreaterThan(parsed.diffCappedFiles, 0)
        XCTAssertGreaterThan(parsed.diffBudgetOmittedFiles, 0)
        XCTAssertLessThanOrEqual(parsed.warnings.count, ApprovalPreviewParser.maxWarnings)

        let warnings = parsed.warnings.joined(separator: " | ")
        XCTAssertTrue(warnings.contains("File list bounded to the first 24 of 30 entries."))
        XCTAssertTrue(warnings.contains("Preview is marked truncated"))
        XCTAssertTrue(warnings.contains("3 credential-like value(s) were redacted in diff excerpts by the node."))
        XCTAssertTrue(warnings.contains("Preview flags: 1 protected file(s), 1 outsideAllow file(s)."))
        XCTAssertTrue(warnings.contains("Diff excerpt truncated for display in"))
        XCTAssertTrue(warnings.contains("Diff display budget reached (48000 characters);"))

        let first = parsed.files[0]
        XCTAssertTrue(first.protected)
        XCTAssertTrue(first.outsideAllow)
        XCTAssertTrue(first.nodeTruncated)
        XCTAssertTrue(first.diffTruncated)
        XCTAssertEqual(first.path, "\(script).txt")
        XCTAssertEqual(first.diffText.split(separator: "\n", omittingEmptySubsequences: false).count, ApprovalPreviewParser.maxDiffLines)
        XCTAssertLessThanOrEqual(SafeDisplayText.scalarCount(first.diffText), ApprovalPreviewParser.maxDiffChars)
        XCTAssertTrue(first.diffText.contains("<img src=x onerror="))
        XCTAssertFalse(first.diffText.contains("+line-199"))

        let binary = parsed.files[1]
        XCTAssertTrue(binary.binary)
        XCTAssertFalse(binary.hasDisplayableDiff)
        XCTAssertEqual(binary.path, "binary-\(script).bin")

        let renderedDiffChars = parsed.files.map(\.diffText).reduce(0) { $0 + SafeDisplayText.scalarCount($1) }
        XCTAssertLessThanOrEqual(renderedDiffChars, ApprovalPreviewParser.maxTotalDiffChars)
        XCTAssertTrue(parsed.files.contains { $0.diffOmittedForBudget })

        // Literal markup stays literal data; SwiftUI Text renders plain strings
        // and never interprets it as markup. No HTML elements are constructed.
        let summaryText = [
            parsed.workspaceRev,
            parsed.baselineDigest ?? "",
            parsed.generatedAt,
            parsed.previewDigest ?? "",
        ].joined(separator: " ")
        XCTAssertTrue(summaryText.contains(script))
        XCTAssertTrue(summaryText.contains(xss))
    }

    func testExtremeFieldValuesAndControlCharactersAreSanitized() {
        let longPath = "src/" + String(repeating: "a", count: 700) + ".swift"
        let raw = preview(
            schemaVersion: String(repeating: "9", count: 200),
            workspaceRev: "W0\u{0000}\r\nnext",
            baselineDigest: String(repeating: "b", count: 400),
            generatedAt: "2026-12-23T05:00:00Z\u{0007}",
            previewDigest: String(repeating: "d", count: 700),
            files: [
                file(
                    path: longPath,
                    status: "MODIFIED\t",
                    additions: 1,
                    deletions: 1,
                    diff: "@@ -1 +1 @@\r\n-old\u{0000}line\r\n+new\tline"
                )
            ],
            fileCount: 1,
            redactions: .array([.string("label\u{0000}\(String(repeating: "z", count: 300))")])
        )
        guard case .available(let parsed) = ApprovalPreviewParser.state(for: approval(preview: raw)) else {
            return XCTFail("expected available preview")
        }
        XCTAssertLessThanOrEqual(SafeDisplayText.scalarCount(parsed.schemaVersion), ApprovalPreviewParser.maxSchemaVersionChars)
        XCTAssertTrue(parsed.schemaVersion.contains("…"))
        XCTAssertFalse(parsed.workspaceRev.unicodeScalars.contains(where: { $0.value == 0 || $0.value == 0x0A || $0.value == 0x0D }))
        XCTAssertLessThanOrEqual(SafeDisplayText.scalarCount(parsed.baselineDigest ?? ""), ApprovalPreviewParser.maxBaselineChars)
        XCTAssertLessThanOrEqual(SafeDisplayText.scalarCount(parsed.previewDigest ?? ""), ApprovalPreviewParser.maxDigestChars)
        XCTAssertFalse(parsed.generatedAt.contains("\u{0007}"))
        // Long path is truncated with an ellipsis.
        XCTAssertEqual(SafeDisplayText.scalarCount(parsed.files[0].path), ApprovalPreviewParser.maxPathChars)
        XCTAssertTrue(parsed.files[0].path.hasSuffix("…"))
        // CRLF normalizes to LF; NUL becomes a visible replacement character.
        XCTAssertFalse(parsed.files[0].diffText.contains("\r"))
        XCTAssertTrue(parsed.files[0].diffText.contains("\n"))
        XCTAssertTrue(parsed.files[0].diffText.contains("\u{FFFD}"))
        XCTAssertFalse(parsed.files[0].diffText.unicodeScalars.contains(where: { $0.value == 0 }))
        // Redaction labels are bounded/sanitized.
        XCTAssertEqual(parsed.redactionLabels.count, 1)
        XCTAssertLessThanOrEqual(SafeDisplayText.scalarCount(parsed.redactionLabels[0]), ApprovalPreviewParser.maxRedactionLabelChars)
        XCTAssertFalse(parsed.redactionLabels[0].unicodeScalars.contains(where: { $0.value == 0 }))
        XCTAssertTrue(parsed.warnings.contains { $0.contains("Unsupported preview schemaVersion") })
    }

    func testBoundDiffLimitsAndNormalization() {
        let empty = ApprovalPreviewParser.boundDiff("")
        XCTAssertEqual(empty.text, "")
        XCTAssertFalse(empty.truncated)

        let crlf = ApprovalPreviewParser.boundDiff("a\r\nb\rc")
        XCTAssertEqual(crlf.text, "a\nb\nc")
        XCTAssertFalse(crlf.truncated)

        let lines = (1...100).map { "+line-\($0)" }.joined(separator: "\n")
        let boundedLines = ApprovalPreviewParser.boundDiff(lines)
        XCTAssertEqual(boundedLines.text.split(separator: "\n", omittingEmptySubsequences: false).count, ApprovalPreviewParser.maxDiffLines)
        XCTAssertTrue(boundedLines.truncated)
        XCTAssertFalse(boundedLines.text.contains("+line-100"))

        let longLine = String(repeating: "x", count: ApprovalPreviewParser.maxDiffChars + 500)
        let boundedChars = ApprovalPreviewParser.boundDiff(longLine)
        XCTAssertLessThanOrEqual(SafeDisplayText.scalarCount(boundedChars.text), ApprovalPreviewParser.maxDiffChars)
        XCTAssertTrue(boundedChars.truncated)

        let nul = ApprovalPreviewParser.boundDiff("+ok\u{0000}value")
        XCTAssertFalse(nul.text.unicodeScalars.contains(where: { $0.value == 0 }))
        XCTAssertTrue(nul.text.contains("\u{FFFD}"))
    }

    func testAdvisoryAndStateTextsAreExplicit() {
        let note = ApprovalPreviewParser.advisoryNote
        XCTAssertTrue(note.contains("Advisory only"))
        XCTAssertTrue(note.contains("not execution proof or approval"))
        XCTAssertTrue(note.contains("A4 revalidates the workspace and approval boundDigest"))
        XCTAssertTrue(note.contains("Decision buttons remain gated by approval state and executability"))
        XCTAssertTrue(ApprovalPreviewParser.missingMessage.contains("decisions and authorization are unchanged"))
        XCTAssertTrue(ApprovalPreviewParser.malformedMessage(reason: "x").contains("Decision buttons and authorization are unchanged"))
    }

    func testApprovalDecodingFromWireIncludesPreviewInBoundFacts() throws {
        let json = """
        {
          "approvalId": "approval-preview",
          "taskId": "task-1",
          "runId": "run-1",
          "kind": "CORRECTION",
          "state": "PENDING",
          "approvalRev": "1",
          "taskRev": "5",
          "boundDigest": "sha256:bound",
          "expiresAt": "2026-12-23T10:00:00Z",
          "choices": ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
          "remainingSeconds": 300,
          "executable": true,
          "boundFacts": {
            "taskId": "task-1",
            "runId": "run-1",
            "epoch": "1",
            "workspaceRev": "W0",
            "preview": {
              "schemaVersion": "1",
              "workspaceRev": "W0",
              "generatedAt": "2026-12-23T05:00:00Z",
              "previewDigest": "sha256:preview-1",
              "files": [
                {"path":"web/index.html","status":"MODIFIED","additions":2,"deletions":1,"binary":false,"protected":false,"outsideAllow":false,"diff":"@@ -1 +1,2 @@\\n-old\\n+new"}
              ],
              "fileCount": 1,
              "truncated": false,
              "redactions": 1
            }
          }
        }
        """
        let decoded = try JSONDecoder().decode(Approval.self, from: Data(json.utf8))
        guard case .available(let preview) = ApprovalPreviewParser.state(for: decoded) else {
            return XCTFail("expected preview from decoded approval")
        }
        XCTAssertEqual(preview.workspaceRev, "W0")
        XCTAssertEqual(preview.previewDigest, "sha256:preview-1")
        XCTAssertEqual(preview.files.count, 1)
        XCTAssertEqual(preview.files[0].path, "web/index.html")
        XCTAssertEqual(preview.additions, 2)
        XCTAssertEqual(preview.deletions, 1)
        XCTAssertEqual(preview.redactions, 1)
    }
}
