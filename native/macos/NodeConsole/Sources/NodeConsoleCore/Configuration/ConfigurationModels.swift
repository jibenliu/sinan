import Foundation

/// The node harness the console launches through `python -m node.runner`.
public enum Harness: String, CaseIterable, Codable, Sendable, Identifiable {
    case codex
    case claude

    public var id: String { rawValue }

    public var displayName: String {
        switch self {
        case .codex: return "Codex"
        case .claude: return "Claude"
        }
    }
}

/// Where the console looks for the node protocol token (`X-Node-Token`).
///
/// The token value itself is never part of the persisted configuration. The
/// source selection is not secret and is persisted so a token stored in the
/// Keychain or exported as `AC_NODE_TOKEN` can be picked up again after
/// relaunch.
public enum TokenSource: String, CaseIterable, Codable, Sendable, Identifiable {
    case automatic
    case environment
    case keychain
    case session
    case none

    public var id: String { rawValue }

    public var displayName: String {
        switch self {
        case .automatic: return "Automatic"
        case .environment: return "Environment (AC_NODE_TOKEN)"
        case .keychain: return "Keychain"
        case .session: return "Secure field (session)"
        case .none: return "None (dev mode)"
        }
    }
}

/// User-editable console configuration.
///
/// Paths may be absolute, `~`-relative or relative to the repository root.
/// The node token is intentionally absent from this type: it must never be
/// serialized into settings, project files or logs.
public struct NodeConsoleConfiguration: Codable, Equatable, Sendable {
    public var coordinatorURL: String
    public var webClientURL: String
    public var repositoryRoot: String
    public var nodeID: String
    public var projectID: String
    public var capabilityRef: String
    public var sourceRepository: String
    public var assertionPacks: [String]
    /// Explicitly selected harness. `nil` means no harness has been chosen yet;
    /// the console never substitutes Codex (or any other harness) implicitly.
    public var harness: Harness?
    public var workspaceRoot: String
    public var nodeStorePath: String
    public var pollSeconds: Int
    public var tokenSource: TokenSource
    /// Optional explicit `uv` executable. Empty means auto-resolve.
    public var uvExecutable: String

    public init(
        coordinatorURL: String = Defaults.coordinatorURL,
        webClientURL: String = Defaults.webClientURL,
        repositoryRoot: String = "",
        nodeID: String = Defaults.nodeID,
        projectID: String = Defaults.projectID,
        capabilityRef: String = Defaults.capabilityRef,
        sourceRepository: String = Defaults.sourceRepository,
        assertionPacks: [String] = [Defaults.assertionPack],
        harness: Harness? = nil,
        workspaceRoot: String = Defaults.workspaceRoot,
        nodeStorePath: String = Defaults.nodeStorePath,
        pollSeconds: Int = Defaults.pollSeconds,
        tokenSource: TokenSource = .automatic,
        uvExecutable: String = ""
    ) {
        self.coordinatorURL = coordinatorURL
        self.webClientURL = webClientURL
        self.repositoryRoot = repositoryRoot
        self.nodeID = nodeID
        self.projectID = projectID
        self.capabilityRef = capabilityRef
        self.sourceRepository = sourceRepository
        self.assertionPacks = assertionPacks
        self.harness = harness
        self.workspaceRoot = workspaceRoot
        self.nodeStorePath = nodeStorePath
        self.pollSeconds = pollSeconds
        self.tokenSource = tokenSource
        self.uvExecutable = uvExecutable
    }

    /// Defaults match the local demo stack (`scripts/run_demo.py`) so the
    /// console works out of the box against a local coordinator/web client.
    /// The runner harness is intentionally **not** defaulted: it must be
    /// selected explicitly (Codex or Claude) before validation/start succeeds.
    public enum Defaults {
        public static let coordinatorURL = "http://127.0.0.1:8080"
        public static let webClientURL = "http://127.0.0.1:8081"
        public static let nodeID = "N3"
        public static let projectID = "P9"
        public static let capabilityRef = "K1"
        public static let sourceRepository = "examples/demo/repo"
        public static let assertionPack = "examples/demo/ac01.json"
        public static let workspaceRoot = ".agentconsistency/workspaces"
        public static let nodeStorePath = ".agentconsistency/node.sqlite3"
        public static let pollSeconds = 2
        public static let staleAfterSeconds: TimeInterval = 45
    }

    public static let `default` = NodeConsoleConfiguration()
}

/// The fields of `NodeConsoleConfiguration` that validation can attribute an
/// issue to. Used by the UI to highlight the relevant section.
public enum ConfigurationField: String, CaseIterable, Sendable {
    case coordinatorURL
    case webClientURL
    case repositoryRoot
    case nodeID
    case projectID
    case capabilityRef
    case sourceRepository
    case assertionPacks
    case harness
    case workspaceRoot
    case nodeStore
    case pollSeconds
    case uvExecutable
    case token
}

public struct ConfigurationIssue: Equatable, Sendable, Identifiable {
    public let field: ConfigurationField
    public let message: String

    public var id: String { "\(field.rawValue):\(message)" }

    public init(field: ConfigurationField, message: String) {
        self.field = field
        self.message = message
    }
}

/// A fully validated configuration with resolved absolute paths and inputs.
public struct ResolvedRunnerConfiguration: Equatable, Sendable {
    public let coordinator: HTTPBaseURL
    public let webClient: HTTPBaseURL
    public let repositoryRoot: URL
    public let nodeID: String
    public let projectID: String
    public let capabilityRef: String
    public let sourceRepository: URL
    public let assertionPacks: [URL]
    public let harness: Harness
    public let workspaceRoot: URL
    /// Absolute store path, or the literal `:memory:` accepted by the runner.
    public let nodeStoreLocation: String
    public let pollSeconds: Int
    public let uvExecutable: URL

    public init(
        coordinator: HTTPBaseURL,
        webClient: HTTPBaseURL,
        repositoryRoot: URL,
        nodeID: String,
        projectID: String,
        capabilityRef: String,
        sourceRepository: URL,
        assertionPacks: [URL],
        harness: Harness,
        workspaceRoot: URL,
        nodeStoreLocation: String,
        pollSeconds: Int,
        uvExecutable: URL
    ) {
        self.coordinator = coordinator
        self.webClient = webClient
        self.repositoryRoot = repositoryRoot
        self.nodeID = nodeID
        self.projectID = projectID
        self.capabilityRef = capabilityRef
        self.sourceRepository = sourceRepository
        self.assertionPacks = assertionPacks
        self.harness = harness
        self.workspaceRoot = workspaceRoot
        self.nodeStoreLocation = nodeStoreLocation
        self.pollSeconds = pollSeconds
        self.uvExecutable = uvExecutable
    }
}

public struct ConfigurationResolution: Equatable, Sendable {
    public let issues: [ConfigurationIssue]
    public let configuration: ResolvedRunnerConfiguration?

    public var isValid: Bool { issues.isEmpty && configuration != nil }

    public init(issues: [ConfigurationIssue], configuration: ResolvedRunnerConfiguration?) {
        self.issues = issues
        self.configuration = configuration
    }
}
