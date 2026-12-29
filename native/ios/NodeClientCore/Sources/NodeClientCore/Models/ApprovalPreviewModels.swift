import Foundation

/// One file row from an approval's advisory `boundFacts.preview` (A1/A2).
/// All strings are already bounded/sanitized by `ApprovalPreviewParser`.
public struct WorkspacePreviewFile: Equatable, Sendable {
    public let path: String
    public let status: String
    public let additions: Int
    public let deletions: Int
    public let binary: Bool
    public let protected: Bool
    public let outsideAllow: Bool
    public let nodeTruncated: Bool
    /// Bounded diff excerpt. Empty when the node sent none, when the display
    /// budget omitted it, or when it was not a string.
    public let diffText: String
    public let diffTruncated: Bool
    public let diffOmittedForBudget: Bool
    public let fieldIssues: Int

    public init(
        path: String,
        status: String,
        additions: Int,
        deletions: Int,
        binary: Bool,
        protected: Bool,
        outsideAllow: Bool,
        nodeTruncated: Bool,
        diffText: String,
        diffTruncated: Bool,
        diffOmittedForBudget: Bool,
        fieldIssues: Int
    ) {
        self.path = path
        self.status = status
        self.additions = additions
        self.deletions = deletions
        self.binary = binary
        self.protected = protected
        self.outsideAllow = outsideAllow
        self.nodeTruncated = nodeTruncated
        self.diffText = diffText
        self.diffTruncated = diffTruncated
        self.diffOmittedForBudget = diffOmittedForBudget
        self.fieldIssues = fieldIssues
    }

    public var displayTruncated: Bool { nodeTruncated || diffTruncated }
    /// Binary files never render a diff excerpt, even if one was supplied.
    public var hasDisplayableDiff: Bool {
        !binary && !diffText.isEmpty && !diffOmittedForBudget
    }
}

/// Normalized, display-bounded workspace preview parsed from
/// `approval.boundFacts.preview`. Advisory UI/audit data only: it never grants
/// permissions, changes approval executability, or substitutes for A4's
/// `boundDigest` + `observedWorkspaceRev` revalidation.
public struct WorkspacePreview: Equatable, Sendable {
    public let schemaVersion: String
    public let workspaceRev: String
    public let baselineDigest: String?
    public let generatedAt: String
    public let previewDigest: String?
    public let files: [WorkspacePreviewFile]
    public let fileCount: Int
    public let nodeTruncated: Bool
    public let displayTruncated: Bool
    public let additions: Int
    public let deletions: Int
    public let redactions: Int
    public let redactionLabels: [String]
    public let providedFileEntries: Int
    public let filesCapped: Bool
    public let diffCappedFiles: Int
    public let diffBudgetOmittedFiles: Int
    public let malformedFiles: Int
    public let fieldIssues: Int
    public let protectedFileCount: Int
    public let outsideAllowFileCount: Int
    public let warnings: [String]

    public init(
        schemaVersion: String,
        workspaceRev: String,
        baselineDigest: String?,
        generatedAt: String,
        previewDigest: String?,
        files: [WorkspacePreviewFile],
        fileCount: Int,
        nodeTruncated: Bool,
        displayTruncated: Bool,
        additions: Int,
        deletions: Int,
        redactions: Int,
        redactionLabels: [String],
        providedFileEntries: Int,
        filesCapped: Bool,
        diffCappedFiles: Int,
        diffBudgetOmittedFiles: Int,
        malformedFiles: Int,
        fieldIssues: Int,
        protectedFileCount: Int,
        outsideAllowFileCount: Int,
        warnings: [String]
    ) {
        self.schemaVersion = schemaVersion
        self.workspaceRev = workspaceRev
        self.baselineDigest = baselineDigest
        self.generatedAt = generatedAt
        self.previewDigest = previewDigest
        self.files = files
        self.fileCount = fileCount
        self.nodeTruncated = nodeTruncated
        self.displayTruncated = displayTruncated
        self.additions = additions
        self.deletions = deletions
        self.redactions = redactions
        self.redactionLabels = redactionLabels
        self.providedFileEntries = providedFileEntries
        self.filesCapped = filesCapped
        self.diffCappedFiles = diffCappedFiles
        self.diffBudgetOmittedFiles = diffBudgetOmittedFiles
        self.malformedFiles = malformedFiles
        self.fieldIssues = fieldIssues
        self.protectedFileCount = protectedFileCount
        self.outsideAllowFileCount = outsideAllowFileCount
        self.warnings = warnings
    }

    public var hasWarningFiles: Bool {
        protectedFileCount + outsideAllowFileCount > 0
    }

    /// `fileCount` with a `(showing N)` suffix when the displayed list is
    /// bounded or differs from the reported total.
    public var fileCountText: String {
        if files.count == fileCount { return "\(fileCount)" }
        return "\(fileCount) (showing \(files.count))"
    }

    public var redactionsText: String {
        if redactionLabels.isEmpty { return "\(redactions)" }
        let labels = redactionLabels.joined(separator: ", ")
        return "\(redactions) (\(labels))"
    }
}

/// Parsed state of `approval.boundFacts.preview`.
public enum ApprovalPreviewState: Equatable, Sendable {
    /// No preview key (or `null`) in `boundFacts`.
    case missing
    /// The preview exists but cannot be rendered as a file preview (not an
    /// object or `files` is missing/not an array). `reason` is a safe short
    /// description; raw preview content is never echoed.
    case malformed(reason: String)
    /// Best-effort normalized preview with bounded files/diffs and notices.
    case available(WorkspacePreview)

    public var isAvailable: Bool {
        if case .available = self { return true }
        return false
    }
}
