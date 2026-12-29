import Foundation

/// Normalizes and bounds `approval.boundFacts.preview` for native display.
///
/// Mirrors the web client's advisory preview behavior (file/diff caps, notices,
/// missing/malformed states) without affecting approval decisions:
/// - decision choices/executability/master gating never consult this parser;
/// - A4 still revalidates `boundDigest` and `observedWorkspaceRev`;
/// - `protected`/`outsideAllow`/redactions are advisory display flags only;
/// - raw cookies/tokens are never present or rendered here.
///
/// Bounds (parity with web): 24 rendered files, 60 diff lines and 12,000
/// characters per file, 48,000 characters of diff across rendered files.
public enum ApprovalPreviewParser {
    public static let maxFiles = 24
    public static let maxDiffLines = 60
    public static let maxDiffChars = 12_000
    public static let maxTotalDiffChars = 48_000
    public static let maxFieldChars = 512
    public static let maxPathChars = 512
    public static let maxSchemaVersionChars = 128
    public static let maxStatusChars = 64
    public static let maxBaselineChars = 256
    public static let maxDigestChars = 512
    public static let maxGeneratedAtChars = 128
    public static let maxRedactionLabels = 16
    public static let maxRedactionLabelChars = 128
    public static let maxWarnings = 16
    public static let expectedSchemaVersion = "1"

    public static let advisoryNote =
        "Advisory only: this workspace preview is UI/audit information, not execution proof or approval. A4 revalidates the workspace and approval boundDigest before applying; preview content may be truncated or redacted by the node. Decision buttons remain gated by approval state and executability."

    public static let missingMessage =
        "No preview available. The approval does not include a workspace preview; decisions and authorization are unchanged."

    public static func malformedMessage(reason: String) -> String {
        "Preview unavailable: malformed preview data (\(reason)) — No preview available. Decision buttons and authorization are unchanged."
    }

    // MARK: - Entry points

    /// Parse the preview state for an approval. FINAL approvals require a
    /// `previewDigest` (advisory notice when missing); A1 CORRECTION
    /// previews may omit it.
    public static func state(for approval: Approval) -> ApprovalPreviewState {
        state(boundFacts: approval.boundFacts, kind: approval.kind)
    }

    public static func state(boundFacts: [String: JSONValue]?, kind: String) -> ApprovalPreviewState {
        guard let boundFacts else { return .missing }
        guard let rawPreview = boundFacts["preview"] else { return .missing }
        if case .null = rawPreview { return .missing }
        return parse(rawPreview, boundFacts: boundFacts, requireDigest: kind == "FINAL")
    }

    // MARK: - Parsing

    private static func parse(
        _ rawValue: JSONValue,
        boundFacts: [String: JSONValue],
        requireDigest: Bool
    ) -> ApprovalPreviewState {
        guard case .object(let raw) = rawValue else {
            return .malformed(reason: "preview is not an object")
        }
        guard let filesValue = raw["files"] else {
            return .malformed(reason: "preview.files is missing or not an array")
        }
        guard case .array(let rawFiles) = filesValue else {
            return .malformed(reason: "preview.files is missing or not an array")
        }

        var warnings: [String] = []

        let schemaVersion = text(raw["schemaVersion"], max: maxSchemaVersionChars)
        let workspaceRev = text(raw["workspaceRev"], max: maxFieldChars)
        let baselineDigest = optionalText(raw["baselineDigest"], max: maxBaselineChars)
        let generatedAt = text(raw["generatedAt"], max: maxGeneratedAtChars)
        let previewDigest = optionalText(raw["previewDigest"], max: maxDigestChars)
        let nodeTruncated = bool(raw["truncated"])
        let rawFileCount = integer(raw["fileCount"])
        let fileCount: Int
        if let rawFileCount {
            fileCount = rawFileCount
        } else {
            fileCount = rawFiles.count
            warnings.append("Preview fileCount is missing or invalid; using the number of file entries.")
        }
        let redactionInfo = redactions(raw["redactions"])

        if !schemaVersion.isEmpty, schemaVersion != expectedSchemaVersion {
            warnings.append("Unsupported preview schemaVersion \"\(schemaVersion)\"; rendering best-effort.")
        }
        if workspaceRev.isEmpty {
            warnings.append("Preview workspaceRev is missing or not a string.")
        }
        if previewDigest == nil, requireDigest {
            warnings.append("Preview previewDigest is missing or not a string.")
        }
        if generatedAt.isEmpty {
            warnings.append("Preview generatedAt is missing or not a string.")
        }
        if let rawFileCount, rawFileCount != rawFiles.count {
            warnings.append("Preview fileCount \(rawFileCount) differs from \(rawFiles.count) file entries.")
        }

        let filesCapped = rawFiles.count > maxFiles
        var files: [WorkspacePreviewFile] = []
        files.reserveCapacity(min(rawFiles.count, maxFiles))
        var totalsAdditions = 0
        var totalsDeletions = 0
        var malformedFiles = 0
        var fieldIssues = 0
        var diffCappedFiles = 0
        var diffBudgetOmittedFiles = 0
        var totalDiffChars = 0

        for entry in rawFiles.prefix(maxFiles) {
            guard case .object(let rawEntry) = entry else {
                malformedFiles += 1
                continue
            }
            var issues = 0

            var path = "(missing path)"
            if let candidate = rawEntry["path"]?.stringValue, !candidate.isEmpty {
                let safe = SafeDisplayText.sanitize(candidate, maxCharacters: maxPathChars)
                path = safe.text
            } else {
                issues += 1
            }

            var status = "UNKNOWN"
            if let candidate = rawEntry["status"]?.stringValue {
                let trimmed = candidate.trimmingCharacters(in: .whitespacesAndNewlines)
                if !trimmed.isEmpty {
                    status = SafeDisplayText.sanitize(trimmed, maxCharacters: maxStatusChars).text
                } else {
                    issues += 1
                }
            } else {
                issues += 1
            }

            var additions = 0
            if let value = integer(rawEntry["additions"]) {
                additions = value
            } else {
                issues += 1
            }
            var deletions = 0
            if let value = integer(rawEntry["deletions"]) {
                deletions = value
            } else {
                issues += 1
            }

            let binary = bool(rawEntry["binary"])
            let protectedFlag = bool(rawEntry["protected"])
            let outsideAllow = bool(rawEntry["outsideAllow"])
            let fileTruncated = bool(rawEntry["truncated"])

            var rawDiff = ""
            if let diffValue = rawEntry["diff"] {
                if case .string(let value) = diffValue {
                    rawDiff = value
                } else if case .null = diffValue {
                    rawDiff = ""
                } else {
                    issues += 1
                }
            }
            let boundedDiff = boundDiff(rawDiff)
            var diffText = boundedDiff.text
            var diffTruncated = boundedDiff.truncated
            var diffOmittedForBudget = false

            if diffTruncated {
                diffCappedFiles += 1
            }
            if !diffText.isEmpty {
                let diffChars = SafeDisplayText.scalarCount(diffText)
                if totalDiffChars + diffChars > maxTotalDiffChars {
                    diffText = ""
                    diffTruncated = true
                    diffOmittedForBudget = true
                    diffBudgetOmittedFiles += 1
                } else {
                    totalDiffChars += diffChars
                }
            }

            if issues > 0 { fieldIssues += issues }
            totalsAdditions += additions
            totalsDeletions += deletions
            files.append(
                WorkspacePreviewFile(
                    path: path,
                    status: status,
                    additions: additions,
                    deletions: deletions,
                    binary: binary,
                    protected: protectedFlag,
                    outsideAllow: outsideAllow,
                    nodeTruncated: fileTruncated,
                    diffText: diffText,
                    diffTruncated: diffTruncated,
                    diffOmittedForBudget: diffOmittedForBudget,
                    fieldIssues: issues
                )
            )
        }

        if malformedFiles > 0 {
            warnings.append(
                "\(malformedFiles) malformed file entr\(malformedFiles == 1 ? "y was" : "ies were") omitted."
            )
        }
        if fieldIssues > 0 {
            warnings.append("\(fieldIssues) malformed file field(s) were rendered best-effort.")
        }
        if filesCapped {
            warnings.append("File list bounded to the first \(maxFiles) of \(rawFiles.count) entries.")
        }
        if diffCappedFiles > 0 {
            warnings.append(
                "Diff excerpt truncated for display in \(diffCappedFiles) file(s) (limit \(maxDiffLines) lines / \(maxDiffChars) characters)."
            )
        }
        if diffBudgetOmittedFiles > 0 {
            warnings.append(
                "Diff display budget reached (\(maxTotalDiffChars) characters); \(diffBudgetOmittedFiles) diff excerpt(s) omitted."
            )
        }
        if nodeTruncated {
            warnings.append("Preview is marked truncated; file list or diff excerpts may be incomplete.")
        }

        let boundWorkspaceRev = boundFacts["workspaceRev"]?.stringValue ?? ""
        if !workspaceRev.isEmpty, !boundWorkspaceRev.isEmpty, workspaceRev != boundWorkspaceRev {
            warnings.append(
                "Preview workspaceRev \(workspaceRev) differs from approval boundFacts.workspaceRev \(boundWorkspaceRev); A4 revalidation remains authoritative."
            )
        }
        if redactionInfo.count > 0 {
            warnings.append(
                "\(redactionInfo.count) credential-like value(s) were redacted in diff excerpts by the node."
            )
        }
        let protectedCount = files.filter(\.protected).count
        let outsideCount = files.filter(\.outsideAllow).count
        if protectedCount > 0 || outsideCount > 0 {
            warnings.append(
                "Preview flags: \(protectedCount) protected file(s), \(outsideCount) outsideAllow file(s). These flags are advisory and do not grant permissions."
            )
        }
        if warnings.count > maxWarnings {
            warnings = Array(warnings.prefix(maxWarnings))
        }

        let displayTruncated = nodeTruncated
            || filesCapped
            || diffCappedFiles > 0
            || diffBudgetOmittedFiles > 0

        let preview = WorkspacePreview(
            schemaVersion: schemaVersion,
            workspaceRev: workspaceRev,
            baselineDigest: baselineDigest,
            generatedAt: generatedAt,
            previewDigest: previewDigest,
            files: files,
            fileCount: fileCount,
            nodeTruncated: nodeTruncated,
            displayTruncated: displayTruncated,
            additions: totalsAdditions,
            deletions: totalsDeletions,
            redactions: redactionInfo.count,
            redactionLabels: redactionInfo.labels,
            providedFileEntries: rawFiles.count,
            filesCapped: filesCapped,
            diffCappedFiles: diffCappedFiles,
            diffBudgetOmittedFiles: diffBudgetOmittedFiles,
            malformedFiles: malformedFiles,
            fieldIssues: fieldIssues,
            protectedFileCount: protectedCount,
            outsideAllowFileCount: outsideCount,
            warnings: warnings
        )
        return .available(preview)
    }

    // MARK: - Field helpers

    private static func text(_ value: JSONValue?, max: Int) -> String {
        guard let value, case .string(let raw) = value else { return "" }
        return SafeDisplayText.sanitize(raw, maxCharacters: max).text
    }

    private static func optionalText(_ value: JSONValue?, max: Int) -> String? {
        guard let value, case .string(let raw) = value else { return nil }
        let safe = SafeDisplayText.sanitize(raw, maxCharacters: max).text
        return safe.isEmpty ? nil : safe
    }

    private static func bool(_ value: JSONValue?) -> Bool {
        if case .bool(let flag)? = value { return flag }
        return false
    }

    private static func integer(_ value: JSONValue?) -> Int? {
        guard let value else { return nil }
        switch value {
        case .number(let number):
            guard number.isFinite, number >= 0, number.rounded() == number, number <= Double(Int.max) else {
                return nil
            }
            return Int(number)
        case .string(let raw):
            let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty, trimmed.unicodeScalars.allSatisfy({ $0.value >= 48 && $0.value <= 57 }),
                  let parsed = Int(trimmed)
            else { return nil }
            return parsed
        default:
            return nil
        }
    }

    private static func redactions(_ value: JSONValue?) -> (count: Int, labels: [String]) {
        guard let value else { return (0, []) }
        switch value {
        case .number(let number):
            guard number.isFinite, number >= 0, number <= Double(Int.max) else { return (0, []) }
            return (Int(number.rounded(.down)), [])
        case .string(let raw):
            let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            if let parsed = Double(trimmed), parsed.isFinite, parsed >= 0, parsed <= Double(Int.max) {
                return (Int(parsed.rounded(.down)), [])
            }
            return (0, [])
        case .array(let items):
            var labels: [String] = []
            for item in items.prefix(maxRedactionLabels) {
                guard let label = item.stringValue else { continue }
                let safe = SafeDisplayText.sanitize(label, maxCharacters: maxRedactionLabelChars).text
                if !safe.isEmpty { labels.append(safe) }
            }
            return (items.count, labels)
        case .object(let object):
            if let count = integer(object["count"]) { return (count, []) }
            if case .array(let patterns)? = object["patterns"] { return (patterns.count, []) }
            return (object.keys.count, [])
        default:
            return (0, [])
        }
    }

    // MARK: - Diff bounding

    /// Bound one diff excerpt: control-character-safe, at most 60 lines and
    /// 12,000 Unicode scalars. Line endings are normalized to LF.
    public static func boundDiff(_ source: String) -> (text: String, truncated: Bool) {
        guard !source.isEmpty else { return ("", false) }
        let sanitized = SafeDisplayText.sanitize(
            source,
            maxCharacters: Int.max,
            allowNewlines: true,
            appendEllipsis: false
        ).text
        var working = sanitized
        var truncated = false
        let hardLimit = maxDiffChars * 2
        if SafeDisplayText.scalarCount(working) > hardLimit {
            working = SafeDisplayText.prefix(working, maxScalars: hardLimit)
            truncated = true
        }
        let lines = working.split(separator: "\n", omittingEmptySubsequences: false).map(String.init)
        if lines.count > maxDiffLines {
            truncated = true
        }
        var shown = lines.prefix(maxDiffLines).joined(separator: "\n")
        if SafeDisplayText.scalarCount(shown) > maxDiffChars {
            shown = SafeDisplayText.prefix(shown, maxScalars: maxDiffChars)
            truncated = true
        }
        return (shown, truncated)
    }
}
