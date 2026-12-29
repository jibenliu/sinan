import Foundation

public struct HealthResponse: Codable, Equatable, Sendable {
    public let status: String

    public init(status: String) {
        self.status = status
    }

    public var isHealthy: Bool {
        status.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() == "ok"
    }
}

public struct NodeEnvironmentInfo: Codable, Equatable, Sendable {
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

/// Node entry from `GET /api/v1/projects/{projectId}/nodes` (`NodeView`).
public struct NodeInfo: Codable, Equatable, Sendable, Identifiable {
    public let nodeId: String
    public let capabilityRef: String
    public let lastSeen: String
    /// P1 `NodeView.online`: true when `lastSeen` is within the coordinator's
    /// node online window; nil on older/unknown payloads. The server remains
    /// authoritative for cross-node takeover (`TARGET_NODE_UNAVAILABLE`).
    public let online: Bool?
    public let availableActions: [String]
    public let environment: NodeEnvironmentInfo?

    public var id: String { nodeId }

    public var reportedHarness: String? {
        guard let harness = environment?.harness?.trimmingCharacters(in: .whitespacesAndNewlines), !harness.isEmpty else {
            return nil
        }
        return harness
    }

    public init(
        nodeId: String,
        capabilityRef: String,
        lastSeen: String,
        online: Bool? = nil,
        availableActions: [String],
        environment: NodeEnvironmentInfo? = nil
    ) {
        self.nodeId = nodeId
        self.capabilityRef = capabilityRef
        self.lastSeen = lastSeen
        self.online = online
        self.availableActions = availableActions
        self.environment = environment
    }

    private enum CodingKeys: String, CodingKey {
        case nodeId
        case capabilityRef
        case lastSeen
        case online
        case availableActions
        case environment
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.nodeId = try container.decode(String.self, forKey: .nodeId)
        self.capabilityRef = (try? container.decodeIfPresent(String.self, forKey: .capabilityRef)) ?? ""
        self.lastSeen = (try? container.decodeIfPresent(String.self, forKey: .lastSeen)) ?? ""
        self.online = (try? container.decodeIfPresent(Bool.self, forKey: .online)) ?? nil
        self.availableActions = (try? container.decodeIfPresent([String].self, forKey: .availableActions)) ?? []
        self.environment = (try? container.decodeIfPresent(NodeEnvironmentInfo.self, forKey: .environment)) ?? nil
    }
}

public struct NodeDirectoryPage: Codable, Equatable, Sendable {
    public let nodes: [NodeInfo]

    public init(nodes: [NodeInfo]) {
        self.nodes = nodes
    }
}
