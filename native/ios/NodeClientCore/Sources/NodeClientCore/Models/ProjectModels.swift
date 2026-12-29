import Foundation

/// Project source kind reported by `GET /api/v1/projects`. Unknown values map
/// to `.unknown` so older/newer coordinator payloads stay decodable.
public enum ProjectKind: String, CaseIterable, Sendable {
    case git
    case folder
    case unknown

    public var displayName: String {
        switch self {
        case .git: return "Git repository"
        case .folder: return "Folder"
        case .unknown: return "Unknown"
        }
    }
}

/// One accessible project from `GET /api/v1/projects` (PR1 `Project`).
///
/// The coordinator filters the list by the caller's identity/claims and never
/// returns Host-local paths: `sourceLabel` is a bounded leaf label only.
/// Decoding is tolerant: `projectId` is required; every other field is
/// optional or falls back to a safe default, and unknown fields are ignored.
/// Legacy unregistered node projects arrive with `registered: false`,
/// `kind: "unknown"` and null worker/date fields.
public struct ProjectSummary: Codable, Equatable, Sendable, Identifiable {
    public let projectId: String
    /// Trimmed display name; falls back to `projectId` when missing or empty.
    public let displayName: String
    /// Raw kind (`git`, `folder` or `unknown`); see `kindValue`.
    public let kind: String
    public let registered: Bool
    public let sourceLabel: String
    public let hostId: String
    public let hostLabel: String
    public let workerNodeId: String?
    public let workerOnline: Bool?
    public let gitRemoteIdentity: String?
    /// Bounded Host-reported profile metadata (no paths). Kept as a raw
    /// `JSONValue` object so unknown/future profile keys are tolerated.
    public let profileSummary: JSONValue?
    public let nodeCount: Int
    public let onlineNodeCount: Int
    public let createdAt: String?
    public let updatedAt: String?

    public var id: String { projectId }
    public var kindValue: ProjectKind { ProjectKind(rawValue: kind) ?? .unknown }

    public init(
        projectId: String,
        displayName: String? = nil,
        kind: String = ProjectKind.unknown.rawValue,
        registered: Bool = false,
        sourceLabel: String = "",
        hostId: String = "",
        hostLabel: String = "",
        workerNodeId: String? = nil,
        workerOnline: Bool? = nil,
        gitRemoteIdentity: String? = nil,
        profileSummary: JSONValue? = nil,
        nodeCount: Int = 0,
        onlineNodeCount: Int = 0,
        createdAt: String? = nil,
        updatedAt: String? = nil
    ) {
        let normalizedProjectId = projectId.trimmingCharacters(in: .whitespacesAndNewlines)
        self.projectId = normalizedProjectId
        let trimmedName = (displayName ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        self.displayName = trimmedName.isEmpty ? normalizedProjectId : trimmedName
        let normalizedKind = kind.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        self.kind = ProjectKind(rawValue: normalizedKind)?.rawValue ?? ProjectKind.unknown.rawValue
        self.registered = registered
        self.sourceLabel = sourceLabel.trimmingCharacters(in: .whitespacesAndNewlines)
        self.hostId = hostId.trimmingCharacters(in: .whitespacesAndNewlines)
        self.hostLabel = hostLabel.trimmingCharacters(in: .whitespacesAndNewlines)
        self.workerNodeId = Self.optionalTrimmed(workerNodeId)
        self.workerOnline = workerOnline
        self.gitRemoteIdentity = Self.optionalTrimmed(gitRemoteIdentity)
        if let profileSummary, case .object = profileSummary {
            self.profileSummary = profileSummary
        } else {
            self.profileSummary = nil
        }
        self.nodeCount = max(0, nodeCount)
        self.onlineNodeCount = max(0, onlineNodeCount)
        self.createdAt = Self.optionalTrimmed(createdAt)
        self.updatedAt = Self.optionalTrimmed(updatedAt)
    }

    private enum CodingKeys: String, CodingKey {
        case projectId
        case displayName
        case kind
        case registered
        case sourceLabel
        case hostId
        case hostLabel
        case workerNodeId
        case workerOnline
        case gitRemoteIdentity
        case profileSummary
        case nodeCount
        case onlineNodeCount
        case createdAt
        case updatedAt
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        let rawProjectId = ((try? container.decodeIfPresent(String.self, forKey: .projectId)) ?? nil ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard !rawProjectId.isEmpty else {
            throw DecodingError.dataCorruptedError(
                forKey: .projectId,
                in: container,
                debugDescription: "projectId must be a non-empty string"
            )
        }
        self.projectId = rawProjectId
        let rawName = ((try? container.decodeIfPresent(String.self, forKey: .displayName)) ?? nil ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        self.displayName = rawName.isEmpty ? rawProjectId : rawName
        let rawKind = ((try? container.decodeIfPresent(String.self, forKey: .kind)) ?? nil ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()
        self.kind = ProjectKind(rawValue: rawKind)?.rawValue ?? ProjectKind.unknown.rawValue
        self.registered = (try? container.decodeIfPresent(Bool.self, forKey: .registered)) ?? nil ?? false
        self.sourceLabel = Self.trimmed((try? container.decodeIfPresent(String.self, forKey: .sourceLabel)) ?? nil)
        self.hostId = Self.trimmed((try? container.decodeIfPresent(String.self, forKey: .hostId)) ?? nil)
        self.hostLabel = Self.trimmed((try? container.decodeIfPresent(String.self, forKey: .hostLabel)) ?? nil)
        self.workerNodeId = Self.optionalTrimmed((try? container.decodeIfPresent(String.self, forKey: .workerNodeId)) ?? nil)
        self.workerOnline = (try? container.decodeIfPresent(Bool.self, forKey: .workerOnline)) ?? nil
        self.gitRemoteIdentity = Self.optionalTrimmed((try? container.decodeIfPresent(String.self, forKey: .gitRemoteIdentity)) ?? nil)
        let rawProfile = (try? container.decodeIfPresent(JSONValue.self, forKey: .profileSummary)) ?? nil
        if let rawProfile, case .object = rawProfile {
            self.profileSummary = rawProfile
        } else {
            self.profileSummary = nil
        }
        let rawNodeCount = (try? container.decodeIfPresent(Int.self, forKey: .nodeCount)) ?? nil
        let rawOnlineNodeCount = (try? container.decodeIfPresent(Int.self, forKey: .onlineNodeCount)) ?? nil
        self.nodeCount = max(0, rawNodeCount ?? 0)
        self.onlineNodeCount = max(0, rawOnlineNodeCount ?? 0)
        self.createdAt = Self.optionalTrimmed((try? container.decodeIfPresent(String.self, forKey: .createdAt)) ?? nil)
        self.updatedAt = Self.optionalTrimmed((try? container.decodeIfPresent(String.self, forKey: .updatedAt)) ?? nil)
    }

    private static func trimmed(_ raw: String?) -> String {
        (raw ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private static func optionalTrimmed(_ raw: String?) -> String? {
        let value = trimmed(raw)
        return value.isEmpty ? nil : value
    }
}

/// Response envelope for `GET /api/v1/projects`: `{"projects":[...]}`.
///
/// The top-level `projects` array is required, but individual entries are
/// decoded lossily (non-object entries or entries without a usable
/// `projectId` are skipped) and duplicate `projectId`s are collapsed.
public struct ProjectListResponse: Codable, Equatable, Sendable {
    public let projects: [ProjectSummary]

    public init(projects: [ProjectSummary]) {
        self.projects = projects
    }

    private enum CodingKeys: String, CodingKey {
        case projects
    }

    private struct LossyProject: Decodable {
        let value: ProjectSummary?

        init(from decoder: Decoder) throws {
            self.value = try? ProjectSummary(from: decoder)
        }
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        let entries = try container.decode([LossyProject].self, forKey: .projects)
        var seen = Set<String>()
        var result: [ProjectSummary] = []
        result.reserveCapacity(entries.count)
        for entry in entries {
            guard let project = entry.value, seen.insert(project.projectId).inserted else { continue }
            result.append(project)
        }
        self.projects = result
    }
}
