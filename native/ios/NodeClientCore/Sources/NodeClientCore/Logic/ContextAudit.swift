import Foundation

/// Summary of one Q6 ContextManifest audit record. Only summary metadata is
/// exposed to the UI/CLI: goal version, run/command references, P0 and manifest
/// digests, token estimate, renderer, counts and timestamps. Raw manifest
/// evidence contents and any credentials/tokens are never copied into this
/// model.
public struct ContextManifestSummary: Equatable, Sendable, Identifiable {
    public let manifestId: String
    public let taskId: String
    public let runId: String
    public let commandId: String?
    public let goalVersion: String
    public let p0Digest: String
    public let manifestDigest: String
    public let createdAt: String
    public let planRef: String
    public let renderer: String?
    public let tokenEstimate: String?
    public let tokenEstimateValue: Int?
    public let includedEvidenceCount: Int
    public let omittedEntriesCount: Int
    public let summarySourcesCount: Int

    public var id: String { manifestId }

    public init(
        manifestId: String,
        taskId: String,
        runId: String,
        commandId: String?,
        goalVersion: String,
        p0Digest: String,
        manifestDigest: String,
        createdAt: String,
        planRef: String,
        renderer: String?,
        tokenEstimate: String?,
        tokenEstimateValue: Int?,
        includedEvidenceCount: Int,
        omittedEntriesCount: Int,
        summarySourcesCount: Int
    ) {
        self.manifestId = manifestId
        self.taskId = taskId
        self.runId = runId
        self.commandId = commandId
        self.goalVersion = goalVersion
        self.p0Digest = p0Digest
        self.manifestDigest = manifestDigest
        self.createdAt = createdAt
        self.planRef = planRef
        self.renderer = renderer
        self.tokenEstimate = tokenEstimate
        self.tokenEstimateValue = tokenEstimateValue
        self.includedEvidenceCount = includedEvidenceCount
        self.omittedEntriesCount = omittedEntriesCount
        self.summarySourcesCount = summarySourcesCount
    }

    public var countsText: String {
        "included \(includedEvidenceCount) · omitted \(omittedEntriesCount) · summary sources \(summarySourcesCount)"
    }
}

/// Pure Q6 audit presentation and failure mapping.
public enum ContextAudit {
    public static let defaultLimit = 100

    /// Summaries in display order: newest first (the API returns insertion
    /// order, oldest first). Order is otherwise stable.
    public static func summaries(for page: ContextManifestPage) -> [ContextManifestSummary] {
        summaries(for: page.items)
    }

    public static func summaries(for records: [ContextManifestRecord]) -> [ContextManifestSummary] {
        records.reversed().map { summary(for: $0) }
    }

    public static func summary(for record: ContextManifestRecord) -> ContextManifestSummary {
        let manifest = record.manifest
        let tokenText: String?
        let tokenValue: Int?
        if let estimate = manifest.tokenEstimate {
            tokenValue = estimate.value
            let method = MutationSupport.trimmed(estimate.method)
            tokenText = method.isEmpty
                ? "\(estimate.value) tokens"
                : "\(estimate.value) tokens (\(method))"
        } else {
            tokenValue = nil
            tokenText = nil
        }
        let rendererText: String?
        if let renderer = manifest.renderer {
            let name = MutationSupport.trimmed(renderer.name)
            let version = MutationSupport.trimmed(renderer.version)
            if name.isEmpty && version.isEmpty {
                rendererText = nil
            } else if version.isEmpty {
                rendererText = name
            } else if name.isEmpty {
                rendererText = version
            } else {
                rendererText = "\(name) \(version)"
            }
        } else {
            rendererText = nil
        }
        return ContextManifestSummary(
            manifestId: record.manifestId,
            taskId: record.taskId,
            runId: record.runId,
            commandId: record.commandId,
            goalVersion: record.goalVersion,
            p0Digest: record.p0Digest,
            manifestDigest: record.manifestDigest,
            createdAt: record.createdAt,
            planRef: manifest.planRef,
            renderer: rendererText,
            tokenEstimate: tokenText,
            tokenEstimateValue: tokenValue,
            includedEvidenceCount: manifest.includedEvidence.count,
            omittedEntriesCount: manifest.omittedEntries.count,
            summarySourcesCount: manifest.summarySources.count
        )
    }

    /// Map Q6 failures. A `403` usually means the reader is not the task
    /// creator/claimant, or (in a trusted deployment) that the edge/web
    /// allowlist does not expose `context-manifests` yet; a `404` can also mean
    /// the route is not exposed by the web proxy. Neither exposes raw manifest
    /// contents or credentials.
    public static func failure(for error: ClientError) -> MutationFailure {
        let code = error.code ?? ""
        switch code {
        case "FORBIDDEN":
            return MutationFailure(
                title: "Context audit unavailable",
                message: "Not authorized to read context-manifest audit records (FORBIDDEN): \(error.message)",
                hint: "Q6 requires the task creator, a matching project claim, or the assigned node. In trusted deployments the web/edge allowlist must also expose GET /api/v1/tasks/{taskId}/context-manifests.",
                code: code,
                shouldRefresh: false
            )
        case "NOT_FOUND":
            return MutationFailure(
                title: "Context audit unavailable",
                message: error.userFacingMessage,
                hint: "The task may have been removed, or the web/edge proxy does not expose GET /api/v1/tasks/{taskId}/context-manifests (dev mode proxies all /api/* routes).",
                code: code,
                shouldRefresh: false
            )
        default:
            return MutationFailure(
                title: "Context audit unavailable",
                message: error.userFacingMessage,
                hint: error.recoverySuggestion,
                code: error.code,
                shouldRefresh: error.isRetryable || error.isStaleConflict
            )
        }
    }
}
