import Foundation

/// Response of `GET /v1/health` (`{"status":"ok"}`).
public struct CoordinatorHealth: Codable, Equatable, Sendable {
    public let status: String

    public init(status: String) {
        self.status = status
    }

    public var isHealthy: Bool {
        status.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() == "ok"
    }
}

/// `environment` is an open map in the coordinator contract. Only the fields
/// the console displays are decoded; unknown keys and non-string values are
/// ignored so a future coordinator extension cannot break status decoding.
public struct NodeEnvironment: Codable, Equatable, Sendable {
    public let harness: String?
    public let deviceVersion: String?

    public init(harness: String? = nil, deviceVersion: String? = nil) {
        self.harness = harness
        self.deviceVersion = deviceVersion
    }

    private enum CodingKeys: String, CodingKey {
        case harness
        case deviceVersion
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.harness = (try? container.decodeIfPresent(String.self, forKey: .harness)) ?? nil
        self.deviceVersion = (try? container.decodeIfPresent(String.self, forKey: .deviceVersion)) ?? nil
    }

    public func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encodeIfPresent(harness, forKey: .harness)
        try container.encodeIfPresent(deviceVersion, forKey: .deviceVersion)
    }
}

/// Optional additive Host metadata on a directory node (`NodeView.host`).
///
/// The coordinator attaches it for a registered Host binding so the console can
/// show which machine and local project label the worker serves (no local
/// path). Older coordinators omit it; malformed or non-string fields are
/// ignored so node decoding stays tolerant.
public struct NodeHostMetadata: Codable, Equatable, Sendable {
    public let hostId: String?
    public let hostLabel: String?
    public let sourceLabel: String?
    public let kind: String?

    public init(
        hostId: String? = nil,
        hostLabel: String? = nil,
        sourceLabel: String? = nil,
        kind: String? = nil
    ) {
        self.hostId = hostId
        self.hostLabel = hostLabel
        self.sourceLabel = sourceLabel
        self.kind = kind
    }

    private enum CodingKeys: String, CodingKey {
        case hostId
        case hostLabel
        case sourceLabel
        case kind
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.hostId = (try? container.decodeIfPresent(String.self, forKey: .hostId)) ?? nil
        self.hostLabel = (try? container.decodeIfPresent(String.self, forKey: .hostLabel)) ?? nil
        self.sourceLabel = (try? container.decodeIfPresent(String.self, forKey: .sourceLabel)) ?? nil
        self.kind = (try? container.decodeIfPresent(String.self, forKey: .kind)) ?? nil
    }
}

/// Optional additive project registration metadata in
/// `GET /v1/projects/{projectId}/nodes` (`NodeList.project` in the coordinator
/// OpenAPI contract, migration 025).
///
/// - Active Host registration: `registered == true`, `removed == false`, plus
///   `hostId` / `hostLabel` / `workerNodeId`.
/// - Legacy project without Host registration: `registered == false`,
///   `removed == false`, `kind == "unknown"`.
/// - Removed (tombstone) project: `registered == false`, `removed == true`.
///
/// No local paths or source labels are included. The whole object is optional
/// so older coordinators keep decoding; individual fields are decoded
/// tolerantly (missing/wrong-typed booleans become `false`, strings become
/// `nil`).
public struct NodeProjectRegistration: Codable, Equatable, Sendable {
    public let projectId: String?
    public let registered: Bool
    public let removed: Bool
    public let kind: String?
    public let hostId: String?
    public let hostLabel: String?
    public let workerNodeId: String?

    public init(
        projectId: String? = nil,
        registered: Bool = false,
        removed: Bool = false,
        kind: String? = nil,
        hostId: String? = nil,
        hostLabel: String? = nil,
        workerNodeId: String? = nil
    ) {
        self.projectId = projectId
        self.registered = registered
        self.removed = removed
        self.kind = kind
        self.hostId = hostId
        self.hostLabel = hostLabel
        self.workerNodeId = workerNodeId
    }

    private enum CodingKeys: String, CodingKey {
        case projectId
        case registered
        case removed
        case kind
        case hostId
        case hostLabel
        case workerNodeId
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.projectId = (try? container.decodeIfPresent(String.self, forKey: .projectId)) ?? nil
        self.registered = (try? container.decodeIfPresent(Bool.self, forKey: .registered)) ?? false
        self.removed = (try? container.decodeIfPresent(Bool.self, forKey: .removed)) ?? false
        self.kind = (try? container.decodeIfPresent(String.self, forKey: .kind)) ?? nil
        self.hostId = (try? container.decodeIfPresent(String.self, forKey: .hostId)) ?? nil
        self.hostLabel = (try? container.decodeIfPresent(String.self, forKey: .hostLabel)) ?? nil
        self.workerNodeId = (try? container.decodeIfPresent(String.self, forKey: .workerNodeId)) ?? nil
    }
}

/// One node in `GET /v1/projects/{projectId}/nodes` (`NodeView` in the
/// coordinator OpenAPI contract).
public struct DirectoryNode: Codable, Equatable, Sendable, Identifiable {
    public let nodeID: String
    public let capabilityRef: String
    public let lastSeen: String
    public let availableActions: [String]
    public let environment: NodeEnvironment?
    /// Optional additive Host binding metadata (`NodeView.host`).
    public let host: NodeHostMetadata?

    public var id: String { nodeID }

    public var reportedHarness: String? {
        guard let harness = environment?.harness?.trimmingCharacters(in: .whitespacesAndNewlines), !harness.isEmpty else {
            return nil
        }
        return harness
    }

    public init(
        nodeID: String,
        capabilityRef: String,
        lastSeen: String,
        availableActions: [String],
        environment: NodeEnvironment? = nil,
        host: NodeHostMetadata? = nil
    ) {
        self.nodeID = nodeID
        self.capabilityRef = capabilityRef
        self.lastSeen = lastSeen
        self.availableActions = availableActions
        self.environment = environment
        self.host = host
    }

    private enum CodingKeys: String, CodingKey {
        case nodeID = "nodeId"
        case capabilityRef
        case lastSeen
        case availableActions
        case environment
        case host
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.nodeID = try container.decode(String.self, forKey: .nodeID)
        self.capabilityRef = try container.decode(String.self, forKey: .capabilityRef)
        self.lastSeen = try container.decode(String.self, forKey: .lastSeen)
        self.availableActions = try container.decode([String].self, forKey: .availableActions)
        self.environment = (try? container.decodeIfPresent(NodeEnvironment.self, forKey: .environment)) ?? nil
        self.host = (try? container.decodeIfPresent(NodeHostMetadata.self, forKey: .host)) ?? nil
    }
}

public struct NodeDirectoryPage: Codable, Equatable, Sendable {
    public let nodes: [DirectoryNode]
    /// Optional additive project registration metadata (`NodeList.project`).
    public let project: NodeProjectRegistration?

    public init(nodes: [DirectoryNode], project: NodeProjectRegistration? = nil) {
        self.nodes = nodes
        self.project = project
    }

    private enum CodingKeys: String, CodingKey {
        case nodes
        case project
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.nodes = try container.decode([DirectoryNode].self, forKey: .nodes)
        // Additive metadata: absent on older coordinators, and a malformed
        // object must not break the required `nodes` list.
        self.project = (try? container.decodeIfPresent(NodeProjectRegistration.self, forKey: .project)) ?? nil
    }
}

/// Error body emitted by the coordinator: `{"code": "...", "message": "..."}`.
public struct CoordinatorErrorPayload: Decodable, Equatable, Sendable {
    public let code: String?
    public let message: String?

    public init(code: String?, message: String?) {
        self.code = code
        self.message = message
    }

    private enum CodingKeys: String, CodingKey {
        case code
        case message
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.code = (try? container.decodeIfPresent(String.self, forKey: .code)) ?? nil
        self.message = (try? container.decodeIfPresent(String.self, forKey: .message)) ?? nil
    }
}

/// ISO-8601 parsing for the coordinator's `lastSeen` timestamps, accepting
/// both whole-second (`2026-12-23T05:00:00Z`) and fractional forms.
public enum TimestampParser {
    public static func parse(_ raw: String) -> Date? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        let plainFormatter = ISO8601DateFormatter()
        plainFormatter.formatOptions = [.withInternetDateTime]
        if let date = plainFormatter.date(from: trimmed) {
            return date
        }
        let fractionalFormatter = ISO8601DateFormatter()
        fractionalFormatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return fractionalFormatter.date(from: trimmed)
    }
}
