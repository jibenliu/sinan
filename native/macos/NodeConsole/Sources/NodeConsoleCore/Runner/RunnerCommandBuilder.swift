import Foundation

public enum RunnerCommandBuilderError: Error, Equatable, LocalizedError, Sendable {
    case missingAssertionPacks
    case emptyField(String)

    public var errorDescription: String? {
        switch self {
        case .missingAssertionPacks:
            return "At least one assertion pack is required to start the node runner."
        case .emptyField(let field):
            return "\(field) must not be empty."
        }
    }
}

/// Builds the exact `uv run python -m node.runner ...` command for a resolved
/// configuration.
///
/// The argument list mirrors the managed-write defaults used by the local demo
/// launcher (`scripts/run_demo.py`):
/// - Codex: `--codex-sandbox workspace-write --codex-approval-policy never`
/// - Claude: `--claude-permission-mode acceptEdits`
///
/// The token is never placed in argv. The child environment always drops any
/// ambient `AC_NODE_TOKEN` first and only re-adds the resolved token when one
/// is configured, so choosing "None" or "Secure field" cannot accidentally
/// inherit an environment token.
public struct RunnerCommandBuilder: Sendable {
    public let uvExecutable: URL
    public let baseEnvironment: [String: String]
    public let homeDirectory: String

    public init(
        uvExecutable: URL,
        baseEnvironment: [String: String] = ProcessInfo.processInfo.environment,
        homeDirectory: String? = nil
    ) {
        self.uvExecutable = uvExecutable
        self.baseEnvironment = baseEnvironment
        self.homeDirectory = homeDirectory ?? baseEnvironment["HOME"] ?? NSHomeDirectory()
    }

    public func build(configuration: ResolvedRunnerConfiguration, token: NodeToken?) throws -> RunnerCommand {
        let nodeID = configuration.nodeID.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !nodeID.isEmpty else { throw RunnerCommandBuilderError.emptyField("Node id") }
        let projectID = configuration.projectID.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !projectID.isEmpty else { throw RunnerCommandBuilderError.emptyField("Project id") }
        let capabilityRef = configuration.capabilityRef.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !capabilityRef.isEmpty else { throw RunnerCommandBuilderError.emptyField("Capability ref") }
        guard !configuration.assertionPacks.isEmpty else { throw RunnerCommandBuilderError.missingAssertionPacks }

        var arguments: [String] = [
            "run",
            "python",
            "-m",
            "node.runner",
            "--coordinator",
            configuration.coordinator.absoluteString,
            "--node-id",
            nodeID,
            "--project-id",
            projectID,
            "--capability-ref",
            capabilityRef,
            "--source",
            configuration.sourceRepository.path,
            "--workspace-root",
            configuration.workspaceRoot.path,
            "--store",
            configuration.nodeStoreLocation,
            "--harness",
            configuration.harness.rawValue,
        ]
        for pack in configuration.assertionPacks {
            arguments.append("--assertion-pack")
            arguments.append(pack.path)
        }
        arguments.append("--poll-seconds")
        arguments.append(String(configuration.pollSeconds))

        switch configuration.harness {
        case .codex:
            arguments.append(contentsOf: [
                "--codex-sandbox",
                "workspace-write",
                "--codex-approval-policy",
                "never",
            ])
        case .claude:
            arguments.append(contentsOf: [
                "--claude-permission-mode",
                "acceptEdits",
            ])
        }

        return RunnerCommand(
            executableURL: uvExecutable,
            arguments: arguments,
            workingDirectory: configuration.repositoryRoot,
            environment: environment(token: token),
            token: token
        )
    }

    /// Child environment for the runner.
    ///
    /// Inherits the console environment so `HOME`, `TMPDIR`, locale and cloud
    /// credentials for the harness CLIs keep working, but:
    /// - removes `AC_NODE_TOKEN` and only sets it from the resolved token;
    /// - sets `PYTHONUNBUFFERED=1` so stdout/stderr stream into the log view;
    /// - enriches `PATH` with common tool locations for Finder launches.
    public func environment(token: NodeToken?) -> [String: String] {
        var environment = baseEnvironment
        environment.removeValue(forKey: "AC_NODE_TOKEN")
        if let token {
            token.withRawValue { value in
                environment["AC_NODE_TOKEN"] = value
            }
        }
        environment["PYTHONUNBUFFERED"] = "1"
        environment["PATH"] = ExecutableResolver.enrichedPATH(baseEnvironment["PATH"], homeDirectory: homeDirectory)
        if environment["HOME"] == nil {
            environment["HOME"] = homeDirectory
        }
        return environment
    }
}
