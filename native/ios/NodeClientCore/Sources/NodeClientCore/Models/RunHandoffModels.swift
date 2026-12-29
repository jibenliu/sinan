import Foundation

/// Assertion counts summarized in a run handoff. Mirrors
/// `RunHandoffAssertionSummary` in the API contract (PASS/FAIL/UNKNOWN counts,
/// missing ids only — never actual/expected values).
public struct RunHandoffAssertionSummary: Equatable, Sendable {
    public let total: Int
    public let pass: Int
    public let fail: Int
    public let unknown: Int
    public let missing: Int
    public let missingAssertionIDs: [String]

    public init(
        total: Int,
        pass: Int,
        fail: Int,
        unknown: Int,
        missing: Int,
        missingAssertionIDs: [String] = []
    ) {
        self.total = total
        self.pass = pass
        self.fail = fail
        self.unknown = unknown
        self.missing = missing
        self.missingAssertionIDs = missingAssertionIDs
    }

    public var summaryText: String {
        "total \(total) · PASS \(pass) · FAIL \(fail) · UNKNOWN \(unknown) · missing \(missing)"
    }
}

/// Prior-run approval choice/state summary. Never carries boundFacts, preview
/// or evidence content.
public struct RunHandoffApproval: Equatable, Sendable, Identifiable {
    public let approvalID: String
    public let kind: String
    public let state: String
    public let choice: String
    public let decisionRef: String
    public let approvalRev: String
    public let createdAt: String
    public let updatedAt: String

    public var id: String { approvalID }

    public init(
        approvalID: String,
        kind: String,
        state: String,
        choice: String,
        decisionRef: String,
        approvalRev: String,
        createdAt: String,
        updatedAt: String
    ) {
        self.approvalID = approvalID
        self.kind = kind
        self.state = state
        self.choice = choice
        self.decisionRef = decisionRef
        self.approvalRev = approvalRev
        self.createdAt = createdAt
        self.updatedAt = updatedAt
    }

    public var headline: String {
        "\(kind) · \(state) · choice \(choice) · \(approvalID)"
    }

    public var detailLine: String {
        "decisionRef \(decisionRef) · approvalRev \(approvalRev)"
    }
}

/// Bounded, normalized view of a Q1 `latestHandoff` summary (or the
/// `GET /runs/{runId}/handoff` payload). Only refs, digests, counts and
/// choices are present; raw workspace content, prompts, manifests, assertion
/// values, boundFacts and tokens are never included.
public struct RunHandoffSummary: Equatable, Sendable {
    public let handoffID: String
    public let fromRunID: String
    public let fromEpoch: String
    public let fromGoalVersion: String
    public let toRunID: String
    public let toEpoch: String
    public let toGoalVersion: String
    public let priorWorkspaceRev: String
    public let priorBundleID: String
    public let priorBundleRef: String
    public let priorArtifactRef: String
    public let priorBundleEligible: String
    public let priorBundleDigest: String
    public let assertions: RunHandoffAssertionSummary
    public let priorApprovals: [RunHandoffApproval]
    public let priorApprovalCount: Int
    public let priorManifestCount: Int
    public let priorManifestDigests: [String]
    public let priorManifestsNodeTruncated: Bool
    public let instructionRefsPrior: String
    public let instructionRefsNew: String
    public let unresolvedEffects: [String]
    public let handoffDigest: String
    public let createdAt: String
    public let nodeTruncated: Bool
    public let displayTruncated: Bool
    public let warnings: [String]
    public let missingFieldCount: Int
    public let approvalsCapped: Bool
    public let manifestDigestsCapped: Bool
    public let missingAssertionsCapped: Bool
    public let unresolvedEffectsCapped: Bool

    public init(
        handoffID: String,
        fromRunID: String,
        fromEpoch: String,
        fromGoalVersion: String,
        toRunID: String,
        toEpoch: String,
        toGoalVersion: String,
        priorWorkspaceRev: String,
        priorBundleID: String,
        priorBundleRef: String,
        priorArtifactRef: String,
        priorBundleEligible: String,
        priorBundleDigest: String,
        assertions: RunHandoffAssertionSummary,
        priorApprovals: [RunHandoffApproval],
        priorApprovalCount: Int,
        priorManifestCount: Int,
        priorManifestDigests: [String],
        priorManifestsNodeTruncated: Bool,
        instructionRefsPrior: String,
        instructionRefsNew: String,
        unresolvedEffects: [String],
        handoffDigest: String,
        createdAt: String,
        nodeTruncated: Bool,
        displayTruncated: Bool,
        warnings: [String],
        missingFieldCount: Int,
        approvalsCapped: Bool,
        manifestDigestsCapped: Bool,
        missingAssertionsCapped: Bool,
        unresolvedEffectsCapped: Bool
    ) {
        self.handoffID = handoffID
        self.fromRunID = fromRunID
        self.fromEpoch = fromEpoch
        self.fromGoalVersion = fromGoalVersion
        self.toRunID = toRunID
        self.toEpoch = toEpoch
        self.toGoalVersion = toGoalVersion
        self.priorWorkspaceRev = priorWorkspaceRev
        self.priorBundleID = priorBundleID
        self.priorBundleRef = priorBundleRef
        self.priorArtifactRef = priorArtifactRef
        self.priorBundleEligible = priorBundleEligible
        self.priorBundleDigest = priorBundleDigest
        self.assertions = assertions
        self.priorApprovals = priorApprovals
        self.priorApprovalCount = priorApprovalCount
        self.priorManifestCount = priorManifestCount
        self.priorManifestDigests = priorManifestDigests
        self.priorManifestsNodeTruncated = priorManifestsNodeTruncated
        self.instructionRefsPrior = instructionRefsPrior
        self.instructionRefsNew = instructionRefsNew
        self.unresolvedEffects = unresolvedEffects
        self.handoffDigest = handoffDigest
        self.createdAt = createdAt
        self.nodeTruncated = nodeTruncated
        self.displayTruncated = displayTruncated
        self.warnings = warnings
        self.missingFieldCount = missingFieldCount
        self.approvalsCapped = approvalsCapped
        self.manifestDigestsCapped = manifestDigestsCapped
        self.missingAssertionsCapped = missingAssertionsCapped
        self.unresolvedEffectsCapped = unresolvedEffectsCapped
    }

    public var runTransitionBadge: String {
        "\(fromRunID) → \(toRunID)"
    }

    public var hasBundle: Bool {
        priorBundleID != "—" || priorBundleRef != "—" || priorArtifactRef != "—" || priorBundleDigest != "—"
    }
}

/// Parsed state of Q1 `latestHandoff`.
public enum RunHandoffState: Equatable, Sendable {
    /// `latestHandoff` is absent/null (first run, or new run not claimed yet).
    case missing
    /// The field exists but is not an object; raw content is never echoed.
    case malformed(reason: String)
    /// Best-effort bounded summary (mirrors web normalization).
    case available(RunHandoffSummary)

    public var isAvailable: Bool {
        if case .available = self { return true }
        return false
    }
}
