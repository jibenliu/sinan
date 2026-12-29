import Foundation

/// How the console recognised a Host-managed project in the P1 node directory.
///
/// The coordinator exposes optional top-level `project` registration metadata
/// on `GET /v1/projects/{projectId}/nodes` (migration 025). Older coordinators
/// omit it; for those, a configured node carrying `host` metadata is the
/// fallback signal.
public enum HostManagedReason: String, Equatable, Sendable {
    /// The project has an active Host registration (`project.registered == true`).
    case registered
    /// The project registration was removed (`project.removed == true`); its id
    /// is a retired tombstone.
    case removed
    /// Older-coordinator fallback: the configured node carries `host` metadata.
    case nodeHostMetadata
}

/// Host-managed (or removed Host) project classification for the configured
/// project and node. It carries bounded identity and Host labels only — the
/// coordinator never includes local source paths, fingerprints or profile data.
public struct HostManagedProject: Equatable, Sendable {
    public let projectID: String
    public let kind: String?
    public let hostID: String?
    public let hostLabel: String?
    public let workerNodeID: String?
    public let sourceLabel: String?
    public let reason: HostManagedReason

    public var isRemoved: Bool { reason == .removed }

    public init(
        projectID: String,
        kind: String? = nil,
        hostID: String? = nil,
        hostLabel: String? = nil,
        workerNodeID: String? = nil,
        sourceLabel: String? = nil,
        reason: HostManagedReason
    ) {
        self.projectID = projectID
        self.kind = kind
        self.hostID = hostID
        self.hostLabel = hostLabel
        self.workerNodeID = workerNodeID
        self.sourceLabel = sourceLabel
        self.reason = reason
    }
}

/// Pure detection of Host-managed projects from the optional directory
/// metadata. Detection is intentionally fail-open on unknown/legacy payloads:
/// the console only blocks starts when the coordinator (or an older
/// coordinator's node `host` metadata) positively identifies a Host-managed or
/// removed Host project, so legacy single-project use is unchanged.
public enum HostManagementDetector {
    public static func detect(
        page: NodeDirectoryPage,
        expectedNodeID: String,
        expectedProjectID: String
    ) -> HostManagedProject? {
        let configuredNode = page.nodes.first {
            $0.nodeID == expectedNodeID.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        let nodeHost = configuredNode?.host
        let registration = page.project
        let projectID = nonEmpty(registration?.projectId)
            ?? nonEmpty(expectedProjectID)
            ?? expectedProjectID.trimmingCharacters(in: .whitespacesAndNewlines)

        if let registration, registration.registered || registration.removed {
            return HostManagedProject(
                projectID: projectID,
                kind: nonEmpty(registration.kind) ?? nonEmpty(nodeHost?.kind),
                hostID: nonEmpty(registration.hostId) ?? nonEmpty(nodeHost?.hostId),
                hostLabel: nonEmpty(registration.hostLabel) ?? nonEmpty(nodeHost?.hostLabel),
                workerNodeID: nonEmpty(registration.workerNodeId)
                    ?? (nodeHost != nil ? configuredNode?.nodeID : nil),
                sourceLabel: nonEmpty(nodeHost?.sourceLabel),
                reason: registration.removed ? .removed : .registered
            )
        }

        // Fallback for an older coordinator that does not report top-level
        // `project` metadata: the configured node's `host` object is emitted
        // only for a registered Host binding.
        if let nodeHost {
            return HostManagedProject(
                projectID: projectID,
                kind: nonEmpty(nodeHost.kind) ?? nonEmpty(registration?.kind),
                hostID: nonEmpty(nodeHost.hostId),
                hostLabel: nonEmpty(nodeHost.hostLabel),
                workerNodeID: configuredNode?.nodeID,
                sourceLabel: nonEmpty(nodeHost.sourceLabel),
                reason: .nodeHostMetadata
            )
        }

        return nil
    }

    public static func detect(
        page: NodeDirectoryPage,
        expectation: NodeExpectation
    ) -> HostManagedProject? {
        detect(
            page: page,
            expectedNodeID: expectation.nodeID,
            expectedProjectID: expectation.projectID
        )
    }

    private static func nonEmpty(_ value: String?) -> String? {
        guard let trimmed = value?.trimmingCharacters(in: .whitespacesAndNewlines), !trimmed.isEmpty else {
            return nil
        }
        return trimmed
    }
}

/// Pure rule deciding whether the legacy console may start its runner.
///
/// Start is refused whenever the current status identifies the configured
/// project/node as Host-managed (active Host registration, removed Host
/// project, or a configured node carrying `host` metadata). Unknown or legacy
/// state is allowed so the existing single-project workflow is preserved.
public enum RunnerStartVerdict: Equatable, Sendable {
    case allowed
    case refused(project: HostManagedProject, message: String)

    public var isAllowed: Bool {
        if case .allowed = self { return true }
        return false
    }

    public var refusalMessage: String? {
        if case .refused(_, let message) = self { return message }
        return nil
    }

    public var project: HostManagedProject? {
        if case .refused(let project, _) = self { return project }
        return nil
    }
}

public struct RunnerStartPolicy: Sendable {
    public init() {}

    public func evaluate(status: ConsoleStatus) -> RunnerStartVerdict {
        guard let project = status.hostManagedProject else { return .allowed }
        return .refused(
            project: project,
            message: HostManagementPolicy.refusalMessage(for: project)
        )
    }

    public func evaluate(page: NodeDirectoryPage, expectation: NodeExpectation) -> RunnerStartVerdict {
        guard let project = HostManagementDetector.detect(page: page, expectation: expectation) else {
            return .allowed
        }
        return .refused(
            project: project,
            message: HostManagementPolicy.refusalMessage(for: project)
        )
    }
}

/// User-facing wording shared by the SwiftUI console and `NodeConsoleCheck`.
public enum HostManagementPolicy {
    /// One-sentence statement of why Node Console refuses Host-managed projects.
    public static let legacySupervisorNote = "Node Console is a legacy single-runner supervisor: it does not manage Host projects, project profiles, workspace modes, delivery profiles or output directories, and it will not start a runner for Host-managed or removed Host projects."

    /// Prominent banner title shown when runner starts are blocked.
    public static func bannerTitle(for project: HostManagedProject) -> String {
        switch project.reason {
        case .registered:
            return "Host-managed project — legacy runner blocked"
        case .removed:
            return "Removed Host project — legacy runner blocked"
        case .nodeHostMetadata:
            return "Host-bound node — legacy runner blocked"
        }
    }

    /// Full explanation surfaced in the console and used as the CLI refusal
    /// error. Names the project and Host when available and points the user at
    /// the Host worker + Web console / `python -m node.host`.
    public static func refusalMessage(for project: HostManagedProject) -> String {
        switch project.reason {
        case .registered:
            var subject = hostDescription(project).map {
                "Project \(project.projectID) is managed by \($0)"
            } ?? "Project \(project.projectID) is managed by a Host"
            if let worker = nonEmpty(project.workerNodeID) {
                subject += ", worker node \(worker)"
            }
            return "\(subject). \(legacySupervisorNote) Keep the Host worker running and manage this project in the Web console, or use the Host CLI (`uv run python -m node.host run` / `project add`)."
        case .removed:
            var subject = "Project \(project.projectID) is a removed Host project (tombstone"
            if let kind = nonEmpty(project.kind) {
                subject += "; last known kind: \(kind)"
            }
            subject += ")"
            return "\(subject). \(legacySupervisorNote) Register and manage projects through the Web console and the Host CLI (`uv run python -m node.host project add`)."
        case .nodeHostMetadata:
            let node = nonEmpty(project.workerNodeID)
            let subjectPrefix = node.map { "Node \($0)" } ?? "The configured node"
            var subject = hostDescription(project).map {
                "\(subjectPrefix) is bound to \($0) for project \(project.projectID)"
            } ?? "\(subjectPrefix) is bound to a Host for project \(project.projectID)"
            if let source = nonEmpty(project.sourceLabel) {
                subject += " (project label \"\(source)\")"
            }
            return "\(subject). \(legacySupervisorNote) Keep the Host worker running and manage this project in the Web console, or use the Host CLI (`uv run python -m node.host run`)."
        }
    }

    /// Concise reason appended to the header's Task-ready reasons list.
    public static func shortReason(for project: HostManagedProject) -> String {
        switch project.reason {
        case .registered:
            var detail = "Project \(project.projectID) is Host-managed"
            if let host = hostDescription(project) {
                detail += " by \(host)"
            }
            if let worker = nonEmpty(project.workerNodeID) {
                detail += ", worker node \(worker)"
            }
            return "\(detail). Node Console is a legacy single-runner supervisor and will not start a runner for it. Use the Host worker with the Web console or the Host CLI (`python -m node.host`)."
        case .removed:
            return "Project \(project.projectID) is a removed Host project (tombstone). Node Console is a legacy single-runner supervisor and will not start a runner for it. Use the Web console and the Host CLI (`python -m node.host`)."
        case .nodeHostMetadata:
            let node = nonEmpty(project.workerNodeID)
            let subjectPrefix = node.map { "Node \($0) in project \(project.projectID)" }
                ?? "The configured node in project \(project.projectID)"
            var detail = "\(subjectPrefix) is bound to a Host"
            if let host = hostDescription(project) {
                detail = "\(subjectPrefix) is bound to \(host)"
            }
            return "\(detail). Node Console is a legacy single-runner supervisor and will not start a runner for it. Use the Host worker with the Web console or the Host CLI (`python -m node.host`)."
        }
    }

    /// One-line summary of how the Host-managed state was detected.
    public static func describe(_ project: HostManagedProject) -> String {
        switch project.reason {
        case .registered:
            var detail = "active Host registration"
            if let host = hostDescription(project) {
                detail += " (\(host)"
                if let worker = nonEmpty(project.workerNodeID) {
                    detail += ", worker node \(worker)"
                }
                detail += ")"
            } else if let worker = nonEmpty(project.workerNodeID) {
                detail += " (worker node \(worker))"
            }
            return detail
        case .removed:
            if let kind = nonEmpty(project.kind) {
                return "removed Host project (tombstone, last known kind: \(kind))"
            }
            return "removed Host project (tombstone)"
        case .nodeHostMetadata:
            var detail = "configured node carries Host metadata"
            if let host = hostDescription(project) {
                detail += " (\(host)"
                let extras = [nonEmpty(project.sourceLabel).map { "project label \"\($0)\"" }, nonEmpty(project.kind).map { "kind \($0)" }].compactMap { $0 }
                if !extras.isEmpty {
                    detail += ", " + extras.joined(separator: ", ")
                }
                detail += ")"
            }
            return detail
        }
    }

    /// Human-readable summary of the raw `project` registration metadata for
    /// `NodeConsoleCheck --probe` / `--run-once`.
    public static func registrationSummary(_ registration: NodeProjectRegistration?) -> String {
        guard let registration else {
            return "not reported by the coordinator (legacy project or older coordinator)"
        }
        var parts: [String] = [
            "registered=\(registration.registered ? "true" : "false")",
            "removed=\(registration.removed ? "true" : "false")",
        ]
        if let kind = nonEmpty(registration.kind) {
            parts.append("kind=\(kind)")
        }
        if let hostLabel = nonEmpty(registration.hostLabel) {
            parts.append("hostLabel=\"\(hostLabel)\"")
        }
        if let hostId = nonEmpty(registration.hostId) {
            parts.append("hostId=\(hostId)")
        }
        if let worker = nonEmpty(registration.workerNodeId) {
            parts.append("workerNodeId=\(worker)")
        }
        let details = parts.joined(separator: ", ")
        if registration.registered {
            return "HOST-MANAGED — \(details)"
        }
        if registration.removed {
            return "HOST-MANAGED (removed) — \(details)"
        }
        return "legacy/unregistered — \(details)"
    }

    private static func hostDescription(_ project: HostManagedProject) -> String? {
        let label = nonEmpty(project.hostLabel)
        let id = nonEmpty(project.hostID)
        switch (label, id) {
        case let (label?, id?) where label != id:
            return "Host \"\(label)\" (id: \(id))"
        case let (label?, _):
            return "Host \"\(label)\""
        case let (nil, id?):
            return "Host \(id)"
        default:
            return nil
        }
    }

    private static func nonEmpty(_ value: String?) -> String? {
        guard let trimmed = value?.trimmingCharacters(in: .whitespacesAndNewlines), !trimmed.isEmpty else {
            return nil
        }
        return trimmed
    }
}
