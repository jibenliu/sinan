import Foundation

public enum ProbeFailure: Equatable, Sendable {
    case timedOut
    case cancelled
    case unreachable(message: String)
    case transport(code: Int, message: String)
    case httpStatus(Int, code: String?, message: String?)
    case invalidResponse(message: String)

    public var isCancelled: Bool {
        if case .cancelled = self { return true }
        return false
    }

    public var message: String {
        switch self {
        case .timedOut:
            return "Request timed out."
        case .cancelled:
            return "Request cancelled."
        case .unreachable(let message):
            return message
        case .transport(let code, let message):
            return "Network error (\(code)): \(message)"
        case .httpStatus(let status, let code, let message):
            var text = "HTTP \(status)"
            if let code, !code.isEmpty {
                text += " \(code)"
            }
            if let message, !message.isEmpty {
                text += ": \(message)"
            }
            return Self.truncated(text)
        case .invalidResponse(let message):
            return message
        }
    }

    private static func truncated(_ text: String, limit: Int = 240) -> String {
        guard text.count > limit else { return text }
        return String(text.prefix(limit)) + "…"
    }
}

public enum ProbeResult<Value: Equatable & Sendable>: Equatable, Sendable {
    case success(Value, latencyMilliseconds: Double)
    case failure(ProbeFailure)

    public var value: Value? {
        if case .success(let value, _) = self { return value }
        return nil
    }

    public var failure: ProbeFailure? {
        if case .failure(let failure) = self { return failure }
        return nil
    }

    public var latencyMilliseconds: Double? {
        if case .success(_, let latency) = self { return latency }
        return nil
    }
}

/// Everything the evaluator needs to know about the expected managed node.
public struct NodeExpectation: Equatable, Sendable {
    public let nodeID: String
    public let projectID: String
    public let capabilityRef: String
    public let harness: Harness
    public let staleAfter: TimeInterval

    public init(
        nodeID: String,
        projectID: String,
        capabilityRef: String,
        harness: Harness,
        staleAfter: TimeInterval = NodeConsoleConfiguration.Defaults.staleAfterSeconds
    ) {
        self.nodeID = nodeID
        self.projectID = projectID
        self.capabilityRef = capabilityRef
        self.harness = harness
        self.staleAfter = staleAfter
    }
}

public enum HealthState: Equatable, Sendable {
    case unknown
    case healthy(status: String, latencyMilliseconds: Double)
    case unhealthy(status: String, latencyMilliseconds: Double)
    case unreachable(ProbeFailure)

    public var isHealthy: Bool {
        if case .healthy = self { return true }
        return false
    }
}

public enum DirectoryState: Equatable, Sendable {
    case unknown
    case loaded(nodes: [DirectoryNode], latencyMilliseconds: Double)
    case unavailable(ProbeFailure)

    public var nodes: [DirectoryNode] {
        if case .loaded(let nodes, _) = self { return nodes }
        return []
    }

    public var isLoaded: Bool {
        if case .loaded = self { return true }
        return false
    }
}

public struct NodeRegistration: Equatable, Sendable {
    public enum State: String, Equatable, Sendable {
        case unknown
        case registered
        case notRegistered
        case unavailable
    }

    public let state: State
    public let node: DirectoryNode?
    public let lastSeen: Date?
    public let ageSeconds: TimeInterval?
    /// Compatibility problems found on a registered node (harness/capability
    /// mismatch, stale heartbeat, missing write capability, bad timestamp).
    public let issues: [String]

    /// Registered with no compatibility issues.
    public var isSatisfied: Bool {
        state == .registered && issues.isEmpty
    }

    public var isRegistered: Bool {
        state == .registered
    }

    public init(
        state: State,
        node: DirectoryNode? = nil,
        lastSeen: Date? = nil,
        ageSeconds: TimeInterval? = nil,
        issues: [String] = []
    ) {
        self.state = state
        self.node = node
        self.lastSeen = lastSeen
        self.ageSeconds = ageSeconds
        self.issues = issues
    }

    public var summary: String {
        switch state {
        case .unknown:
            return "Unknown"
        case .notRegistered:
            return "Not registered"
        case .unavailable:
            return "Unavailable"
        case .registered:
            return issues.isEmpty ? "Registered" : "Registered (issues)"
        }
    }
}

public enum TaskReadiness: Equatable, Sendable {
    case unknown
    case ready
    case notReady(reasons: [String])

    public var isReady: Bool {
        if case .ready = self { return true }
        return false
    }

    public var reasons: [String] {
        if case .notReady(let reasons) = self { return reasons }
        return []
    }
}

/// Snapshot displayed by the console header and node directory.
public struct ConsoleStatus: Equatable, Sendable {
    public let checkedAt: Date?
    public let health: HealthState
    public let directory: DirectoryState
    public let registration: NodeRegistration
    public let taskReadiness: TaskReadiness
    public let expectation: NodeExpectation?
    /// Optional project registration metadata reported by the coordinator's
    /// project node directory (nil for older coordinators).
    public let projectRegistration: NodeProjectRegistration?
    /// Set when the configured project/node is Host-managed (active Host
    /// registration, removed Host project, or configured-node `host` metadata
    /// fallback on an older coordinator). Never set for legacy projects or
    /// when the directory could not be evaluated.
    public let hostManagedProject: HostManagedProject?

    public var nodes: [DirectoryNode] { directory.nodes }
    public var registeredNode: DirectoryNode? { registration.node }
    public var isHostManaged: Bool { hostManagedProject != nil }
    public var hostManagedMessage: String? {
        hostManagedProject.map(HostManagementPolicy.refusalMessage(for:))
    }

    public init(
        checkedAt: Date?,
        health: HealthState,
        directory: DirectoryState,
        registration: NodeRegistration,
        taskReadiness: TaskReadiness,
        expectation: NodeExpectation?,
        projectRegistration: NodeProjectRegistration? = nil,
        hostManagedProject: HostManagedProject? = nil
    ) {
        self.checkedAt = checkedAt
        self.health = health
        self.directory = directory
        self.registration = registration
        self.taskReadiness = taskReadiness
        self.expectation = expectation
        self.projectRegistration = projectRegistration
        self.hostManagedProject = hostManagedProject
    }

    public static func initial(expectation: NodeExpectation?) -> ConsoleStatus {
        ConsoleStatus(
            checkedAt: nil,
            health: .unknown,
            directory: .unknown,
            registration: NodeRegistration(state: .unknown),
            taskReadiness: .unknown,
            expectation: expectation,
            projectRegistration: nil,
            hostManagedProject: nil
        )
    }
}

/// Pure evaluation of health + node directory + local runner state into the
/// console's three headline signals (health, node registration, task-ready).
///
/// Task-ready means:
/// 1. `GET /v1/health` returned `status: ok`;
/// 2. the configured node is listed in `GET /v1/projects/{projectId}/nodes`;
/// 3. its harness, capability ref and `lastSeen` heartbeat are compatible;
/// 4. it advertises write capability; and
/// 5. the runner process is currently running in this console.
public struct CoordinatorStatusEvaluator: Sendable {
    public init() {}

    public func evaluate(
        health: ProbeResult<CoordinatorHealth>,
        directory: ProbeResult<NodeDirectoryPage>,
        expectation: NodeExpectation,
        runnerRunning: Bool,
        checkedAt: Date
    ) -> ConsoleStatus {
        var reasons: [String] = []

        let healthState: HealthState
        switch health {
        case .success(let payload, let latency):
            if payload.isHealthy {
                healthState = .healthy(status: payload.status, latencyMilliseconds: latency)
            } else {
                healthState = .unhealthy(status: payload.status, latencyMilliseconds: latency)
                reasons.append("Coordinator health reported '\(payload.status)' instead of 'ok'.")
            }
        case .failure(let failure):
            healthState = .unreachable(failure)
            reasons.append("Coordinator health check failed: \(failure.message)")
        }

        let directoryState: DirectoryState
        let registration: NodeRegistration
        let projectRegistration: NodeProjectRegistration?
        let hostManagedProject: HostManagedProject?
        switch directory {
        case .success(let page, let latency):
            directoryState = .loaded(nodes: page.nodes, latencyMilliseconds: latency)
            projectRegistration = page.project
            let detectedHostManaged = HostManagementDetector.detect(
                page: page,
                expectation: expectation
            )
            hostManagedProject = detectedHostManaged
            if let node = page.nodes.first(where: { $0.nodeID == expectation.nodeID }) {
                var issues: [String] = []
                let harness = node.reportedHarness
                if let harness {
                    if harness.lowercased() != expectation.harness.rawValue {
                        issues.append("Harness mismatch: coordinator reports '\(harness)', console is configured for '\(expectation.harness.rawValue)'.")
                    }
                } else {
                    issues.append("Node \(expectation.nodeID) did not report a harness in the project directory.")
                }
                let capability = node.capabilityRef.trimmingCharacters(in: .whitespacesAndNewlines)
                if capability != expectation.capabilityRef {
                    issues.append("Capability mismatch: coordinator reports '\(capability)', console is configured for '\(expectation.capabilityRef)'.")
                }
                let lastSeen = TimestampParser.parse(node.lastSeen)
                var age: TimeInterval?
                if let lastSeen {
                    let seconds = checkedAt.timeIntervalSince(lastSeen)
                    age = seconds
                    if seconds > expectation.staleAfter {
                        issues.append("Node \(expectation.nodeID) last heartbeat was \(Int(seconds))s ago (stale after \(Int(expectation.staleAfter))s).")
                    }
                } else {
                    issues.append("Node \(expectation.nodeID) lastSeen is not a valid ISO-8601 timestamp: '\(node.lastSeen)'.")
                }
                let actions = node.availableActions.map { $0.lowercased() }
                if !actions.contains("write") {
                    issues.append("Node \(expectation.nodeID) does not advertise write capability (actions: \(node.availableActions.joined(separator: ", "))).")
                }
                registration = NodeRegistration(
                    state: .registered,
                    node: node,
                    lastSeen: lastSeen,
                    ageSeconds: age,
                    issues: issues
                )
                reasons.append(contentsOf: issues)
            } else {
                registration = NodeRegistration(state: .notRegistered)
                if let detectedHostManaged {
                    if detectedHostManaged.isRemoved {
                        reasons.append("Project \(expectation.projectID) was removed from its Host; node \(expectation.nodeID) is not registered.")
                    } else {
                        reasons.append("Node \(expectation.nodeID) is not listed in Host-managed project \(expectation.projectID); its Host worker is offline or not registered yet.")
                    }
                } else {
                    reasons.append("Node \(expectation.nodeID) is not registered in project \(expectation.projectID) yet (the runner self-registers on its next heartbeat).")
                }
            }
        case .failure(let failure):
            directoryState = .unavailable(failure)
            registration = NodeRegistration(state: .unavailable)
            projectRegistration = nil
            hostManagedProject = nil
            reasons.append("Project node directory request failed: \(failure.message)")
        }

        if let hostManagedProject {
            reasons.append(HostManagementPolicy.shortReason(for: hostManagedProject))
        }

        if !runnerRunning {
            reasons.append("The node runner is not running in this console.")
        }

        return ConsoleStatus(
            checkedAt: checkedAt,
            health: healthState,
            directory: directoryState,
            registration: registration,
            taskReadiness: reasons.isEmpty ? .ready : .notReady(reasons: reasons),
            expectation: expectation,
            projectRegistration: projectRegistration,
            hostManagedProject: hostManagedProject
        )
    }
}

/// Minimal probe inputs derived from the editable configuration. Probing is
/// still possible when unrelated settings (for example the source path) are
/// invalid, so the header can show coordinator/node status while the user
/// fixes the runner inputs.
public struct CoordinatorProbePlan: Equatable, Sendable {
    public let coordinator: HTTPBaseURL
    public let expectation: NodeExpectation

    public init(coordinator: HTTPBaseURL, expectation: NodeExpectation) {
        self.coordinator = coordinator
        self.expectation = expectation
    }

    public static func make(
        configuration: NodeConsoleConfiguration,
        staleAfter: TimeInterval = NodeConsoleConfiguration.Defaults.staleAfterSeconds
    ) -> CoordinatorProbePlan? {
        guard let coordinator = try? HTTPBaseURL.parse(configuration.coordinatorURL) else {
            return nil
        }
        let nodeID = configuration.nodeID.trimmingCharacters(in: .whitespacesAndNewlines)
        let projectID = configuration.projectID.trimmingCharacters(in: .whitespacesAndNewlines)
        let capabilityRef = configuration.capabilityRef.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !nodeID.isEmpty, !projectID.isEmpty, !capabilityRef.isEmpty else {
            return nil
        }
        guard !PathUtilities.containsControlCharacters(nodeID),
              !PathUtilities.containsControlCharacters(projectID),
              !PathUtilities.containsControlCharacters(capabilityRef),
              let harness = configuration.harness
        else {
            return nil
        }
        return CoordinatorProbePlan(
            coordinator: coordinator,
            expectation: NodeExpectation(
                nodeID: nodeID,
                projectID: projectID,
                capabilityRef: capabilityRef,
                harness: harness,
                staleAfter: staleAfter
            )
        )
    }

    /// Returns `nil` until the user explicitly selects a harness, so the
    /// header cannot display or evaluate an implicit/default harness.
    public static func expectation(for configuration: NodeConsoleConfiguration) -> NodeExpectation? {
        guard let harness = configuration.harness else { return nil }
        return NodeExpectation(
            nodeID: configuration.nodeID.trimmingCharacters(in: .whitespacesAndNewlines),
            projectID: configuration.projectID.trimmingCharacters(in: .whitespacesAndNewlines),
            capabilityRef: configuration.capabilityRef.trimmingCharacters(in: .whitespacesAndNewlines),
            harness: harness
        )
    }
}
