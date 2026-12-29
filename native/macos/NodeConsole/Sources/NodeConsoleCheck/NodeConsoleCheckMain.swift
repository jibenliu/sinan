import Foundation
import NodeConsoleCore

/// Headless diagnostics for the NodeConsole core.
///
/// Useful when a SwiftUI window cannot be launched (CI, SSH, remote shells):
/// validates the resolved configuration, prints the redacted runner command,
/// probes the coordinator health + project node directory, and can launch the
/// real `uv run python -m node.runner ... --once` via the same process
/// controller the app uses. It never prints the node token.
///
/// Node Console is a legacy single-project runner supervisor. `--run-once`
/// probes the project node directory first and refuses to spawn a runner for a
/// Host-managed or removed Host project (exit code 3); `--probe` reports the
/// project registration and Host-managed status.
@main
struct NodeConsoleCheck {
    static let version = "0.1.0"

    struct Options {
        var configuration = NodeConsoleConfiguration.default
        var assertionPacksProvided = false
        var probe = false
        var runOnce = false
        var help = false
        var version = false
    }

    static func main() async {
        let options: Options
        do {
            options = try parse(Array(CommandLine.arguments.dropFirst()))
        } catch let error as UsageError {
            FileHandle.standardError.write(Data("error: \(error.message)\n\n".utf8))
            printUsage(to: FileHandle.standardError)
            exit(4)
        } catch {
            FileHandle.standardError.write(Data("error: \(error.localizedDescription)\n".utf8))
            exit(4)
        }

        if options.version {
            print("NodeConsoleCheck \(version)")
            exit(0)
        }
        if options.help {
            printUsage(to: FileHandle.standardOutput)
            exit(0)
        }

        let environment = ProcessInfo.processInfo.environment
        let resolver = ConfigurationResolver(environment: environment)
        let resolution = resolver.resolve(options.configuration)

        let tokenResolution = resolveToken(source: options.configuration.tokenSource, environment: environment)
        exit(resolution.issues.isEmpty && tokenResolution.issues.isEmpty
            ? await run(options: options, resolution: resolution, token: tokenResolution, environment: environment)
            : printConfigurationFailure(resolution: resolution, token: tokenResolution))
    }

    // MARK: - Main flow

    private static func printConfigurationFailure(
        resolution: ConfigurationResolution,
        token: TokenResolution
    ) -> Int32 {
        print("NodeConsoleCheck \(version)")
        print("Node token: \(token.summary)")
        let issues = resolution.issues + token.issues.map { issue in
            ConfigurationIssue(field: .token, message: issue)
        }
        print("Configuration: INVALID (\(issues.count) issue(s))")
        for issue in issues {
            print("  - [\(issue.field.rawValue)] \(issue.message)")
        }
        return 1
    }

    private static func run(
        options: Options,
        resolution: ConfigurationResolution,
        token: TokenResolution,
        environment: [String: String]
    ) async -> Int32 {
        guard let configuration = resolution.configuration else {
            return 1
        }
        print("NodeConsoleCheck \(version)")
        print("Repository root:   \(configuration.repositoryRoot.path)")
        print("Coordinator:       \(configuration.coordinator.absoluteString) (\(configuration.coordinator.isLoopback ? "loopback, direct" : "remote, direct"))")
        print("Web client:        \(configuration.webClient.absoluteString)")
        print("Node / project:    \(configuration.nodeID) / \(configuration.projectID) (capability \(configuration.capabilityRef), harness \(configuration.harness.rawValue))")
        print("Source repository: \(configuration.sourceRepository.path)")
        print("Assertion packs:   \(configuration.assertionPacks.map(\.path).joined(separator: ", "))")
        print("Workspace root:    \(configuration.workspaceRoot.path)")
        print("Node store:        \(configuration.nodeStoreLocation)")
        print("Poll seconds:      \(configuration.pollSeconds)")
        print("uv executable:     \(configuration.uvExecutable.path)")
        print("Node token:        \(token.summary)")

        let builder = RunnerCommandBuilder(
            uvExecutable: configuration.uvExecutable,
            baseEnvironment: environment
        )
        let command: RunnerCommand
        do {
            command = try builder.build(configuration: configuration, token: token.token)
        } catch {
            print("Configuration: INVALID")
            print("  - \(error.localizedDescription)")
            return 1
        }
        print("Configuration: VALID")
        print("Command preview:   \(command.preview)")

        var exitCode: Int32 = 0

        // `--run-once` probes the project node directory before spawning so a
        // Host-managed/removed project is refused without starting a runner.
        // `--probe` prints the same probe result.
        var outcome: ProbeOutcome?
        if options.runOnce || options.probe {
            outcome = await runProbe(configuration: configuration, printReport: options.probe)
        }

        if options.runOnce {
            if let outcome {
                let policyExit = printRunOncePolicy(outcome: outcome, probeReportPrinted: options.probe)
                if policyExit != 0 {
                    return policyExit
                }
            }
            let runnerExit = await runOnce(command: command)
            if runnerExit != 0 {
                exitCode = 3
            }
        }

        if options.probe, let outcome, outcome.probeFailed, exitCode == 0 {
            exitCode = 2
        }

        return exitCode
    }

    // MARK: - Token

    private static func resolveToken(source: TokenSource, environment: [String: String]) -> TokenResolution {
        let resolver = TokenResolver(environment: environment)
        let envToken = environment["AC_NODE_TOKEN"]?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        var keychainToken: String?
        var keychainError: String?

        let needsKeychain: Bool
        switch source {
        case .keychain:
            needsKeychain = true
        case .automatic:
            needsKeychain = envToken.isEmpty
        case .environment, .session, .none:
            needsKeychain = false
        }
        if needsKeychain {
            do {
                keychainToken = try KeychainTokenStore().readToken()
            } catch {
                keychainError = (error as? LocalizedError)?.errorDescription ?? error.localizedDescription
            }
        }
        return resolver.resolve(
            source: source,
            sessionToken: "",
            keychainToken: keychainToken,
            keychainReadError: keychainError
        )
    }

    // MARK: - Probe

    private struct ProbeOutcome {
        let expectation: NodeExpectation
        let health: ProbeResult<CoordinatorHealth>
        let directory: ProbeResult<NodeDirectoryPage>
        let hostManaged: HostManagedProject?
        let probeFailed: Bool

        var registration: NodeProjectRegistration? {
            directory.value?.project
        }
    }

    private static func runProbe(
        configuration: ResolvedRunnerConfiguration,
        printReport: Bool
    ) async -> ProbeOutcome {
        let expectation = NodeExpectation(
            nodeID: configuration.nodeID,
            projectID: configuration.projectID,
            capabilityRef: configuration.capabilityRef,
            harness: configuration.harness
        )
        let client = CoordinatorProbeClient(baseURL: configuration.coordinator, timeout: 2.0)
        async let healthTask = client.fetchHealth()
        async let directoryTask = client.fetchNodeDirectory(projectID: configuration.projectID)
        let health = await healthTask
        let directory = await directoryTask

        let hostManaged = directory.value.flatMap { page in
            HostManagementDetector.detect(
                page: page,
                expectedNodeID: configuration.nodeID,
                expectedProjectID: configuration.projectID
            )
        }
        var probeFailed = false
        switch health {
        case .success(let payload, _):
            if !payload.isHealthy { probeFailed = true }
        case .failure:
            probeFailed = true
        }
        if directory.failure != nil {
            probeFailed = true
        }

        let outcome = ProbeOutcome(
            expectation: expectation,
            health: health,
            directory: directory,
            hostManaged: hostManaged,
            probeFailed: probeFailed
        )
        if printReport {
            printProbeReport(outcome: outcome, configuration: configuration)
        }
        return outcome
    }

    private static func printProbeReport(
        outcome: ProbeOutcome,
        configuration: ResolvedRunnerConfiguration
    ) {
        switch outcome.health {
        case .success(let payload, let latency):
            let verdict = payload.isHealthy ? "OK" : "UNHEALTHY"
            print("Health probe:      \(verdict) (HTTP 200, status='\(payload.status)', \(Int(latency.rounded())) ms)")
        case .failure(let failure):
            print("Health probe:      FAILED (\(failure.message))")
        }

        switch outcome.directory {
        case .success(let page, let latency):
            print("Directory probe:   OK (\(page.nodes.count) node(s), \(Int(latency.rounded())) ms)")
            for node in page.nodes {
                let marker = node.nodeID == configuration.nodeID ? "*" : " "
                let harness = node.reportedHarness ?? "not reported"
                var line = "  \(marker) \(node.nodeID) harness=\(harness) capability=\(node.capabilityRef.isEmpty ? "-" : node.capabilityRef) actions=[\(node.availableActions.joined(separator: ", "))] lastSeen=\(node.lastSeen)"
                if let host = node.host {
                    var parts: [String] = []
                    if let label = host.hostLabel, !label.isEmpty { parts.append("hostLabel=\"\(label)\"") }
                    if let id = host.hostId, !id.isEmpty { parts.append("hostId=\(id)") }
                    if let source = host.sourceLabel, !source.isEmpty { parts.append("sourceLabel=\"\(source)\"") }
                    if let kind = host.kind, !kind.isEmpty { parts.append("kind=\(kind)") }
                    if !parts.isEmpty {
                        line += " host=[\(parts.joined(separator: ", "))]"
                    }
                }
                print(line)
            }
            print("Project registration: \(HostManagementPolicy.registrationSummary(page.project))")
        case .failure(let failure):
            print("Directory probe:   FAILED (\(failure.message))")
            print("Project registration: unavailable (directory probe failed)")
        }

        if let hostManaged = outcome.hostManaged {
            print("Host-managed:       YES — \(HostManagementPolicy.describe(hostManaged)); runner starts are blocked")
        } else if outcome.directory.value != nil {
            print("Host-managed:       NO (legacy/unregistered project or older coordinator without host metadata)")
        } else {
            print("Host-managed:       UNKNOWN (directory probe failed)")
        }

        // This CLI does not own the app's runner process. Evaluate readiness
        // assuming a runner is running so it reports whether the coordinator
        // side is ready for tasks; the SwiftUI console incorporates its own
        // live runner state.
        let status = CoordinatorStatusEvaluator().evaluate(
            health: outcome.health,
            directory: outcome.directory,
            expectation: outcome.expectation,
            runnerRunning: true,
            checkedAt: Date()
        )
        switch status.taskReadiness {
        case .ready:
            print("Node readiness:    READY (health + registration compatible, assuming a runner is running)")
        case .notReady(let reasons):
            print("Node readiness:    NOT READY")
            for reason in reasons {
                print("  - \(reason)")
            }
        case .unknown:
            print("Node readiness:    UNKNOWN")
        }
    }

    /// Prints the Host-managed policy decision for `--run-once`. Returns `3`
    /// when the runner must not be spawned (Host-managed/removed project, or
    /// the project node directory could not be probed); `0` allows the legacy
    /// single-project run.
    private static func printRunOncePolicy(
        outcome: ProbeOutcome,
        probeReportPrinted: Bool
    ) -> Int32 {
        if !probeReportPrinted {
            switch outcome.directory {
            case .failure:
                print("Project registration: unavailable (directory probe failed)")
            case .success:
                print("Project registration: \(HostManagementPolicy.registrationSummary(outcome.registration))")
            }
        }
        switch outcome.directory {
        case .failure(let failure):
            print("Runner policy:     REFUSED (project node directory unavailable)")
            print("  Could not verify that project \(outcome.expectation.projectID) is not Host-managed before starting the runner: \(failure.message)")
            print("  Node Console will not spawn a legacy runner without probing the project node directory. Start the coordinator and retry, or run --probe to inspect connectivity.")
            return 3
        case .success:
            break
        }
        if let hostManaged = outcome.hostManaged {
            if !probeReportPrinted {
                print("Host-managed:       YES — \(HostManagementPolicy.describe(hostManaged)); runner starts are blocked")
            }
            print("Runner policy:     REFUSED (Host-managed project)")
            print(HostManagementPolicy.refusalMessage(for: hostManaged))
            return 3
        }
        print("Runner policy:     ALLOWED (legacy/unregistered project; no Host registration detected)")
        return 0
    }

    // MARK: - Run once

    private static func runOnce(command: RunnerCommand) async -> Int32 {
        let logStore = RunnerLogStore(capacity: 5000)
        let process = NodeRunnerProcess(logStore: logStore)
        print("Runner:            starting `--once` smoke run (no model turn is started when no commands are pending)")
        do {
            try process.start(command: command.appending(arguments: ["--once"]))
        } catch {
            print("Runner:            FAILED to start: \(error.localizedDescription)")
            return 1
        }

        var printed = 0
        var didStop = false
        let deadline = Date().addingTimeInterval(90)

        while Date() < deadline {
            let snapshot = logStore.snapshot()
            if snapshot.count > printed {
                for line in snapshot[printed...] {
                    print("  [\(line.stream.label)] \(line.text)")
                }
                printed = snapshot.count
            }
            if !process.isActive {
                break
            }
            try? await Task.sleep(for: .milliseconds(100))
        }

        if process.isActive {
            didStop = true
            print("Runner:            timed out waiting for --once; stopping gracefully")
            _ = await Task.detached { process.stop(gracePeriod: 5.0) }.value
        }

        let snapshot = logStore.snapshot()
        if snapshot.count > printed {
            for line in snapshot[printed...] {
                print("  [\(line.stream.label)] \(line.text)")
            }
        }

        switch process.currentState {
        case .exited(let exit):
            if exit.exitCode == 0 {
                print("Runner:            exited successfully (exit code 0)")
                return 0
            }
            print("Runner:            exited with \(exit.summary)")
            return 1
        case .failed(let message):
            print("Runner:            failed: \(message)")
            return 1
        default:
            print("Runner:            did not exit cleanly (stop requested: \(didStop))")
            return 1
        }
    }

    // MARK: - Parsing

    struct UsageError: Error {
        let message: String
    }

    static func parse(_ arguments: [String]) throws -> Options {
        var options = Options()
        var index = 0
        var providedPacks: [String] = []

        func value(for flag: String) throws -> String {
            index += 1
            guard index < arguments.count else {
                throw UsageError(message: "\(flag) requires a value")
            }
            return arguments[index]
        }

        while index < arguments.count {
            let argument = arguments[index]
            switch argument {
            case "--help", "-h":
                options.help = true
            case "--version":
                options.version = true
            case "--repo-root":
                options.configuration.repositoryRoot = try value(for: argument)
            case "--coordinator":
                options.configuration.coordinatorURL = try value(for: argument)
            case "--web-client":
                options.configuration.webClientURL = try value(for: argument)
            case "--node":
                options.configuration.nodeID = try value(for: argument)
            case "--project":
                options.configuration.projectID = try value(for: argument)
            case "--capability":
                options.configuration.capabilityRef = try value(for: argument)
            case "--harness":
                let raw = try value(for: argument)
                guard let harness = Harness(rawValue: raw) else {
                    throw UsageError(message: "--harness must be 'codex' or 'claude'")
                }
                options.configuration.harness = harness
            case "--source":
                options.configuration.sourceRepository = try value(for: argument)
            case "--assertion-pack":
                providedPacks.append(try value(for: argument))
                options.assertionPacksProvided = true
            case "--poll-seconds":
                let raw = try value(for: argument)
                guard let seconds = Int(raw) else {
                    throw UsageError(message: "--poll-seconds must be an integer")
                }
                options.configuration.pollSeconds = seconds
            case "--workspace-root":
                options.configuration.workspaceRoot = try value(for: argument)
            case "--node-store":
                options.configuration.nodeStorePath = try value(for: argument)
            case "--uv":
                options.configuration.uvExecutable = try value(for: argument)
            case "--token-source":
                let raw = try value(for: argument)
                guard let source = TokenSource(rawValue: raw) else {
                    let choices = TokenSource.allCases.map(\.rawValue).joined(separator: ", ")
                    throw UsageError(message: "--token-source must be one of: \(choices)")
                }
                if source == .session {
                    throw UsageError(message: "--token-source session is only available in the SwiftUI app (SecureField); use automatic, environment, keychain or none")
                }
                options.configuration.tokenSource = source
            case "--probe":
                options.probe = true
            case "--run-once":
                options.runOnce = true
            default:
                throw UsageError(message: "unknown option or argument: \(argument)")
            }
            index += 1
        }

        if options.assertionPacksProvided {
            options.configuration.assertionPacks = providedPacks
        }
        if !options.probe && !options.runOnce && !options.help && !options.version {
            options.probe = true
        }
        return options
    }

    static func printUsage(to handle: FileHandle) {
        let text = """
        Sinan Node Console — headless diagnostics (NodeConsoleCheck \(version))

        Usage:
          NodeConsoleCheck [options]

        Options:
          --repo-root PATH         Sinan checkout (default: auto-detect from AC_REPO_ROOT, cwd, executable)
          --coordinator URL        Coordinator base URL (default: http://127.0.0.1:8080)
          --web-client URL         Web client URL (default: http://127.0.0.1:8081)
          --node ID                Node id (default: N3)
          --project ID             Project id (default: P9)
          --capability REF         Capability ref (default: K1)
          --harness codex|claude   Runner harness (required; no default)
          --source PATH            Source repository (default: examples/demo/repo relative to the repo root)
          --assertion-pack PATH    Assertion pack; repeatable (replaces the default examples/demo/ac01.json)
          --poll-seconds N         Runner poll interval, 0-20 (default: 2)
          --workspace-root PATH    Runner workspace root (default: .agentconsistency/workspaces)
          --node-store PATH        Node SQLite store or :memory: (default: .agentconsistency/node.sqlite3)
          --uv PATH                Explicit uv executable (default: auto-detect)
          --token-source SOURCE    automatic|environment|keychain|none (default: automatic; "session" is app-only)
          --probe                  Probe coordinator /v1/health and /v1/projects/{projectId}/nodes; prints project registration and Host-managed status (default when no action)
          --run-once               Probe the project directory, then run the real node runner with --once via the console's process controller; refuses Host-managed/removed projects
          --help, -h               Show this help
          --version                Print the version

        A runner harness must be selected explicitly with --harness codex or --harness claude;
        no default harness is applied.

        Host-managed projects:
          Node Console is a legacy single-project runner supervisor. It does not manage Host
          projects, project profiles, workspace modes, delivery profiles or output directories.
          `--run-once` probes GET /v1/projects/{projectId}/nodes before spawning. When the response
          reports an active Host registration (`project.registered`), a removed Host project
          (`project.removed`), or the configured node carries `host` metadata (older-coordinator
          fallback), the runner is not spawned and the command exits 3. If the project node
          directory cannot be read, `--run-once` also refuses to spawn (exit 3). Legacy
          unregistered projects (for example after `scripts/run_demo.py --no-runner`) run as
          before. For Host-managed projects use the Host worker and the Web console, or the Host
          CLI (`uv run python -m node.host run` / `project add`).

        The node token is read from AC_NODE_TOKEN (or the Keychain for --token-source keychain/automatic).
        It is never accepted on the command line, persisted, printed, or included in logs (all runner
        output is passed through the same token redaction as the SwiftUI app).

        Exit codes: 0 ok · 1 configuration/token issues · 2 probe failed · 3 runner failed or runner start refused (Host-managed/removed project, or unverifiable project directory before --run-once) · 4 usage error

        """
        handle.write(Data(text.utf8))
    }
}
