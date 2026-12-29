import Foundation

/// Validates `NodeConsoleConfiguration` and resolves every path and executable
/// needed to build the `uv run python -m node.runner` command.
///
/// Resolution collects all issues instead of failing fast so the console can
/// show every fix needed in one pass. A resolved configuration is only
/// produced when there are no issues.
public struct ConfigurationResolver: Sendable {
    public let environment: [String: String]
    public let currentDirectory: URL
    public let repositoryLocator: RepositoryLocator
    public let executableResolver: ExecutableResolver
    public let homeDirectory: String

    public init(
        environment: [String: String] = ProcessInfo.processInfo.environment,
        currentDirectory: URL? = nil,
        executableURL: URL? = nil
    ) {
        self.environment = environment
        let resolvedCurrent = currentDirectory
            ?? URL(fileURLWithPath: FileManager.default.currentDirectoryPath, isDirectory: true)
        self.currentDirectory = resolvedCurrent
        self.repositoryLocator = RepositoryLocator(
            environment: environment,
            currentDirectory: resolvedCurrent,
            executableURL: executableURL
        )
        self.executableResolver = ExecutableResolver(environment: environment)
        self.homeDirectory = environment["HOME"] ?? NSHomeDirectory()
    }

    public func resolve(_ raw: NodeConsoleConfiguration) -> ConfigurationResolution {
        var issues: [ConfigurationIssue] = []
        func add(_ field: ConfigurationField, _ message: String) {
            issues.append(ConfigurationIssue(field: field, message: message))
        }

        let coordinator: HTTPBaseURL?
        do {
            coordinator = try HTTPBaseURL.parse(raw.coordinatorURL)
        } catch {
            coordinator = nil
            let message = (error as? HTTPBaseURLError)?.errorDescription ?? "URL is invalid."
            add(.coordinatorURL, "Coordinator URL is invalid: \(message)")
        }

        let webClient: HTTPBaseURL?
        do {
            webClient = try HTTPBaseURL.parse(raw.webClientURL)
        } catch {
            webClient = nil
            let message = (error as? HTTPBaseURLError)?.errorDescription ?? "URL is invalid."
            add(.webClientURL, "Web client URL is invalid: \(message)")
        }

        let repositoryRoot: URL?
        let rawRepositoryRoot = raw.repositoryRoot.trimmingCharacters(in: .whitespacesAndNewlines)
        if !rawRepositoryRoot.isEmpty {
            let candidate = PathUtilities.resolve(rawRepositoryRoot, relativeTo: currentDirectory, homeDirectory: homeDirectory)
            if !PathUtilities.isDirectory(candidate) {
                add(.repositoryRoot, "Repository root does not exist: \(candidate.path)")
                repositoryRoot = nil
            } else if !RepositoryLocator.isRepositoryRoot(candidate) {
                add(.repositoryRoot, "Repository root must be the \(NodeConsoleDisplay.checkoutLabel) (pyproject.toml and node/runner/__init__.py were not found): \(candidate.path)")
                repositoryRoot = nil
            } else {
                repositoryRoot = candidate
            }
        } else if let located = repositoryLocator.locate() {
            repositoryRoot = located
        } else {
            add(.repositoryRoot, "Repository root could not be located automatically. Set it to the \(NodeConsoleDisplay.checkoutLabel).")
            repositoryRoot = nil
        }
        let resolvedHarness = raw.harness
        if resolvedHarness == nil {
            add(.harness, "Select a harness (Codex or Claude). No default harness is applied; the console will not choose one implicitly.")
        }

        let pathBase = repositoryRoot ?? currentDirectory

        let nodeID = resolveIdentifier(
            raw.nodeID,
            field: .nodeID,
            label: "Node id",
            add: add
        )
        let projectID = resolveIdentifier(
            raw.projectID,
            field: .projectID,
            label: "Project id",
            add: add
        )
        let capabilityRef = resolveIdentifier(
            raw.capabilityRef,
            field: .capabilityRef,
            label: "Capability ref",
            add: add
        )

        let sourceRepository: URL?
        let rawSource = raw.sourceRepository.trimmingCharacters(in: .whitespacesAndNewlines)
        if rawSource.isEmpty {
            add(.sourceRepository, "Source repository path must not be empty.")
            sourceRepository = nil
        } else {
            let candidate = PathUtilities.resolve(rawSource, relativeTo: pathBase, homeDirectory: homeDirectory)
            if !PathUtilities.isDirectory(candidate) {
                add(.sourceRepository, "Source repository does not exist or is not a directory: \(candidate.path)")
                sourceRepository = nil
            } else {
                sourceRepository = candidate
            }
        }

        var packs: [URL] = []
        var packPathsSeen = Set<String>()
        var hadPackEntry = false
        var emptyPackIssueReported = false
        for rawPack in raw.assertionPacks {
            let trimmed = rawPack.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed.isEmpty {
                if !emptyPackIssueReported {
                    add(.assertionPacks, "Assertion pack paths must not be empty.")
                    emptyPackIssueReported = true
                }
                continue
            }
            hadPackEntry = true
            let candidate = PathUtilities.resolve(trimmed, relativeTo: pathBase, homeDirectory: homeDirectory)
            if !PathUtilities.isRegularFile(candidate) {
                add(.assertionPacks, "Assertion pack does not exist or is not a file: \(candidate.path)")
                continue
            }
            if packPathsSeen.insert(candidate.path).inserted {
                packs.append(candidate)
            }
        }
        if !hadPackEntry {
            add(.assertionPacks, "At least one assertion pack is required.")
        }
        let resolvedPacks: [URL]? = packs.isEmpty ? nil : packs

        let workspaceRoot: URL?
        let rawWorkspace = raw.workspaceRoot.trimmingCharacters(in: .whitespacesAndNewlines)
        if rawWorkspace.isEmpty {
            add(.workspaceRoot, "Workspace root path must not be empty.")
            workspaceRoot = nil
        } else {
            let candidate = PathUtilities.resolve(rawWorkspace, relativeTo: pathBase, homeDirectory: homeDirectory)
            if PathUtilities.isRegularFile(candidate) {
                add(.workspaceRoot, "Workspace root must be a directory, not a file: \(candidate.path)")
                workspaceRoot = nil
            } else {
                workspaceRoot = candidate
            }
        }

        let nodeStoreLocation: String?
        let rawStore = raw.nodeStorePath.trimmingCharacters(in: .whitespacesAndNewlines)
        if rawStore.isEmpty {
            add(.nodeStore, "Node store path must not be empty (use :memory: for ephemeral state).")
            nodeStoreLocation = nil
        } else if rawStore == ":memory:" {
            nodeStoreLocation = ":memory:"
        } else {
            let candidate = PathUtilities.resolve(rawStore, relativeTo: pathBase, homeDirectory: homeDirectory)
            if PathUtilities.isDirectory(candidate) {
                add(.nodeStore, "Node store path must be a file, not a directory: \(candidate.path)")
                nodeStoreLocation = nil
            } else {
                nodeStoreLocation = candidate.path
            }
        }

        if !(0...20).contains(raw.pollSeconds) {
            add(.pollSeconds, "Poll interval must be between 0 and 20 seconds.")
        }

        let uvExecutable: URL?
        let rawUV = raw.uvExecutable.trimmingCharacters(in: .whitespacesAndNewlines)
        if !rawUV.isEmpty {
            let candidate = PathUtilities.resolve(rawUV, relativeTo: pathBase, homeDirectory: homeDirectory)
            if let resolved = executableResolver.resolveUV(explicit: candidate.path) {
                uvExecutable = resolved
            } else {
                add(.uvExecutable, "uv executable is not an executable file: \(candidate.path)")
                uvExecutable = nil
            }
        } else if let located = executableResolver.resolveUV(explicit: nil) {
            uvExecutable = located
        } else {
            add(.uvExecutable, "Could not find `uv`. Install uv or set the uv executable path (searched PATH and common install locations).")
            uvExecutable = nil
        }

        guard issues.isEmpty,
              let coordinator,
              let webClient,
              let repositoryRoot,
              let nodeID,
              let projectID,
              let capabilityRef,
              let sourceRepository,
              let resolvedPacks,
              let harness = resolvedHarness,
              let workspaceRoot,
              let nodeStoreLocation,
              let uvExecutable,
              (0...20).contains(raw.pollSeconds)
        else {
            return ConfigurationResolution(issues: issues, configuration: nil)
        }

        let configuration = ResolvedRunnerConfiguration(
            coordinator: coordinator,
            webClient: webClient,
            repositoryRoot: repositoryRoot,
            nodeID: nodeID,
            projectID: projectID,
            capabilityRef: capabilityRef,
            sourceRepository: sourceRepository,
            assertionPacks: resolvedPacks,
            harness: harness,
            workspaceRoot: workspaceRoot,
            nodeStoreLocation: nodeStoreLocation,
            pollSeconds: raw.pollSeconds,
            uvExecutable: uvExecutable
        )
        return ConfigurationResolution(issues: [], configuration: configuration)
    }

    private func resolveIdentifier(
        _ raw: String,
        field: ConfigurationField,
        label: String,
        add: (ConfigurationField, String) -> Void
    ) -> String? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            add(field, "\(label) must not be empty.")
            return nil
        }
        if PathUtilities.containsControlCharacters(trimmed) {
            add(field, "\(label) must not contain control characters.")
            return nil
        }
        return trimmed
    }
}
