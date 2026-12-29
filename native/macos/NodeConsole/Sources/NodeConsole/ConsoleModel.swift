import AppKit
import Foundation
import NodeConsoleCore

/// Main-actor view model for the SwiftUI console.
///
/// Responsibilities:
/// - hold the editable configuration and the in-memory secure-field token;
/// - resolve/validate configuration and token state (Keychain is only read
///   lazily and cached; the token is never persisted or logged by this type);
/// - start/stop the Python node runner via `NodeRunnerProcess` and stream its
///   redacted logs;
/// - poll coordinator health and the project node directory through
///   `CoordinatorProbeClient` (direct connections, no ambient proxy);
/// - open the browser client for task/approval work.
@MainActor
final class ConsoleModel: ObservableObject {
    private enum KeychainLoadState {
        case unknown
        case loaded(String?)
        case failed(String)
    }

    // MARK: - Dependencies

    private let environment: [String: String]
    private let settingsStore: SettingsStoring
    private let keychainStore: TokenStoring
    private let logStore: RunnerLogStore
    private let runnerProcess: NodeRunnerProcess
    private let configurationResolver: ConfigurationResolver
    private let tokenResolver: TokenResolver
    private let repositoryLocator: RepositoryLocator

    private var pollTask: Task<Void, Never>?
    private var probeClient: CoordinatorProbeClient?
    private var probeClientBase: String?
    private var isRefreshingStatus = false
    private var keychainState: KeychainLoadState = .unknown
    private var keychainChecked = false
    private var stopRequested = false

    // MARK: - Published state

    @Published var configuration: NodeConsoleConfiguration {
        didSet {
            if configuration != oldValue {
                configurationChanged(previous: oldValue)
            }
        }
    }

    /// Transient token typed into the SecureField. Held in memory only; never
    /// written to settings, logs, command arguments or the pasteboard.
    @Published var sessionToken: String = "" {
        didSet {
            if sessionToken != oldValue {
                tokenStateChanged()
            }
        }
    }

    @Published private(set) var configurationIssues: [ConfigurationIssue] = []
    @Published private(set) var resolvedConfiguration: ResolvedRunnerConfiguration?
    @Published private(set) var plannedCommandPreview: String?
    @Published private(set) var tokenResolution: TokenResolution
    @Published private(set) var keychainTokenPresent = false
    @Published private(set) var status: ConsoleStatus
    @Published private(set) var logs: [LogLine] = []
    @Published private(set) var runnerState: RunnerProcessState = .idle
    @Published private(set) var isRefreshing = false
    /// True while `startRunner()` is re-probing the project node directory
    /// before spawning (blocks double starts).
    @Published private(set) var isStartingRunner = false
    @Published private(set) var notice: String?
    @Published private(set) var noticeIsError = false
    @Published var followLogs = true

    // MARK: - Init

    init(
        environment: [String: String] = ProcessInfo.processInfo.environment,
        settingsStore: SettingsStoring = UserDefaultsSettingsStore(),
        keychainStore: TokenStoring = KeychainTokenStore(),
        logStore: RunnerLogStore = RunnerLogStore(capacity: 1000)
    ) {
        self.environment = environment
        self.settingsStore = settingsStore
        self.keychainStore = keychainStore
        self.logStore = logStore
        self.runnerProcess = NodeRunnerProcess(logStore: logStore)
        self.configurationResolver = ConfigurationResolver(environment: environment)
        self.tokenResolver = TokenResolver(environment: environment)
        let locator = RepositoryLocator(environment: environment)
        self.repositoryLocator = locator

        var initialConfiguration = settingsStore.load() ?? NodeConsoleConfiguration.default
        if initialConfiguration.repositoryRoot.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
           let located = locator.locate() {
            initialConfiguration.repositoryRoot = located.path
        }
        self.configuration = initialConfiguration
        self.tokenResolution = TokenResolution(
            token: nil,
            origin: .none,
            issues: [],
            keychainTokenPresent: false,
            environmentTokenPresent: false
        )
        self.status = .initial(expectation: CoordinatorProbePlan.expectation(for: initialConfiguration))

        logStore.setOnChange { [weak self] lines in
            Task { @MainActor [weak self] in
                self?.logs = lines
            }
        }
        runnerProcess.onStateChange = { [weak self] state in
            Task { @MainActor [weak self] in
                self?.handleRunnerState(state)
            }
        }

        refreshTokenResolution()
        validateNow()
        status = .initial(expectation: CoordinatorProbePlan.expectation(for: initialConfiguration))
    }

    // MARK: - Derived state

    var allIssues: [ConfigurationIssue] {
        configurationIssues + tokenResolution.issues.map {
            ConfigurationIssue(field: .token, message: $0)
        }
    }

    var canStartRunner: Bool {
        guard !runnerIsActive, !isStartingRunner else { return false }
        // Host-managed (or removed Host) projects are never started by the
        // legacy single-runner console. Unknown/legacy status is allowed.
        guard RunnerStartPolicy().evaluate(status: status).isAllowed else { return false }
        return resolvedConfiguration != nil && tokenResolution.issues.isEmpty
    }

    /// Non-nil when the current status identifies the configured project/node
    /// as Host-managed; the views show this prominently and disable Start.
    var hostManagedProject: HostManagedProject? {
        status.hostManagedProject
    }

    var isHostManaged: Bool {
        status.isHostManaged
    }

    var hostManagedMessage: String? {
        status.hostManagedMessage
    }

    var canStopRunner: Bool {
        runnerIsActive && !isStopping
    }

    var isStopping: Bool {
        if case .stopping = runnerState { return true }
        return stopRequested
    }

    /// True when the published state or the process controller itself reports
    /// an active runner. Consulting the controller closes the window between
    /// `start()` returning and the async state callback reaching the UI (for
    /// example an immediate Cmd+Q after Start must still stop the child).
    var runnerIsActive: Bool {
        runnerState.isActive || runnerProcess.isActive
    }

    var webClientBaseURL: HTTPBaseURL? {
        try? HTTPBaseURL.parse(configuration.webClientURL)
    }

    var coordinatorBaseURL: HTTPBaseURL? {
        try? HTTPBaseURL.parse(configuration.coordinatorURL)
    }

    var expectedNodeLabel: String {
        let trimmed = configuration.nodeID.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? "—" : trimmed
    }

    // MARK: - Lifecycle

    /// Called when the window appears. Idempotent.
    func start() {
        refreshTokenResolution()
        validateNow()
        startPolling()
        refreshNow()
    }

    /// Called from `applicationShouldTerminate`; stops polling and terminates
    /// the runner process group gracefully before the app exits.
    func shutdownForTermination() async {
        pollTask?.cancel()
        pollTask = nil
        guard runnerIsActive else { return }
        let process = runnerProcess
        _ = await Task.detached(priority: .userInitiated) {
            process.stop(gracePeriod: 5.0)
        }.value
    }

    // MARK: - Configuration / token

    private func configurationChanged(previous: NodeConsoleConfiguration) {
        refreshTokenResolution()
        validateNow()
        // A status (and any Host-managed classification) computed for another
        // coordinator, project or node must not mis-explain or block the new
        // configuration. Reset to Unknown; the poll and the pre-spawn re-probe
        // immediately re-evaluate the current settings.
        if configuration.projectID != previous.projectID
            || configuration.nodeID != previous.nodeID
            || configuration.coordinatorURL != previous.coordinatorURL {
            status = .initial(expectation: CoordinatorProbePlan.expectation(for: configuration))
        }
    }

    /// Refresh token state and rebuild the command preview (the preview shows
    /// whether `AC_NODE_TOKEN=***` will be supplied) without altering the token
    /// value.
    private func tokenStateChanged() {
        refreshTokenResolution()
        validateNow()
    }

    private func validateNow() {
        let resolution = configurationResolver.resolve(configuration)
        var issues = resolution.issues
        var resolved = resolution.configuration
        var preview: String?

        if let configuration = resolved {
            do {
                let builder = RunnerCommandBuilder(
                    uvExecutable: configuration.uvExecutable,
                    baseEnvironment: environment
                )
                let command = try builder.build(configuration: configuration, token: tokenResolution.token)
                preview = command.preview
            } catch {
                let message = (error as? LocalizedError)?.errorDescription ?? "Could not build the runner command."
                issues.append(ConfigurationIssue(field: .assertionPacks, message: message))
                resolved = nil
            }
        }

        configurationIssues = issues
        resolvedConfiguration = resolved
        plannedCommandPreview = preview
    }

    private func refreshTokenResolution() {
        let source = configuration.tokenSource
        let environmentToken = environment["AC_NODE_TOKEN"]?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let needsKeychain: Bool
        switch source {
        case .keychain:
            needsKeychain = true
        case .automatic:
            needsKeychain = environmentToken.isEmpty
        case .environment, .session, .none:
            needsKeychain = false
        }

        if needsKeychain, case .unknown = keychainState {
            loadKeychain()
        }

        let keychainRaw: String?
        let keychainError: String?
        switch keychainState {
        case .unknown:
            keychainRaw = nil
            keychainError = nil
        case .loaded(let value):
            keychainRaw = value
            keychainError = nil
        case .failed(let message):
            keychainRaw = nil
            keychainError = message
        }

        tokenResolution = tokenResolver.resolve(
            source: source,
            sessionToken: sessionToken,
            keychainToken: keychainRaw,
            keychainReadError: keychainError
        )
        keychainTokenPresent = keychainRaw?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false
    }

    private func loadKeychain() {
        keychainChecked = true
        do {
            let raw = try keychainStore.readToken()
            keychainState = .loaded(raw)
        } catch {
            let message = (error as? LocalizedError)?.errorDescription ?? error.localizedDescription
            keychainState = .failed(message)
        }
    }

    /// Human-readable Keychain status for the token section. Never includes a
    /// token value.
    var keychainStatusText: String {
        guard keychainChecked else {
            return "Keychain: not checked (current token source takes precedence)"
        }
        switch keychainState {
        case .unknown:
            return "Keychain: not checked"
        case .loaded(let value):
            return value?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false
                ? "Keychain: token stored"
                : "Keychain: no token stored"
        case .failed(let message):
            return "Keychain: unavailable (\(message))"
        }
    }

    /// Explicitly store the secure-field token in the login Keychain.
    func saveTokenToKeychain() {
        let trimmed = sessionToken.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            showNotice("Enter a node token in the secure field before saving it to the Keychain.", isError: true)
            return
        }
        do {
            let token = try NodeToken(validating: trimmed)
            let stored = try token.withRawValue { raw -> String in
                try keychainStore.saveToken(raw)
                return raw
            }
            keychainState = .loaded(stored)
            keychainChecked = true
            keychainTokenPresent = true
            sessionToken = ""
            if configuration.tokenSource == .session {
                configuration.tokenSource = .automatic
            }
            refreshTokenResolution()
            showNotice("Node token saved to the Keychain. It is not written to settings, project files or logs.")
        } catch {
            let message = (error as? LocalizedError)?.errorDescription ?? error.localizedDescription
            showNotice("Could not save the node token to the Keychain: \(message)", isError: true)
        }
    }

    func removeTokenFromKeychain() {
        do {
            try keychainStore.deleteToken()
            keychainState = .loaded(nil)
            keychainChecked = true
            refreshTokenResolution()
            validateNow()
            showNotice("Node token removed from the Keychain.")
        } catch {
            let message = (error as? LocalizedError)?.errorDescription ?? error.localizedDescription
            showNotice("Could not remove the node token from the Keychain: \(message)", isError: true)
        }
    }

    func clearSessionToken() {
        if sessionToken.isEmpty {
            refreshTokenResolution()
            validateNow()
        } else {
            sessionToken = ""
        }
    }

    // MARK: - Settings

    func saveSettings() {
        settingsStore.save(configuration)
        showNotice("Settings saved to UserDefaults (node token is not included).")
    }

    func resetToDefaults() {
        var defaults = NodeConsoleConfiguration.default
        if let located = repositoryLocator.locate() {
            defaults.repositoryRoot = located.path
        }
        configuration = defaults
        sessionToken = ""
        settingsStore.reset()
        refreshTokenResolution()
        validateNow()
        status = .initial(expectation: CoordinatorProbePlan.expectation(for: defaults))
        refreshNow()
        showNotice("Settings reset to local demo defaults; select a harness before starting the runner. The Keychain item, if any, was not removed.")
    }

    func addAssertionPacks(_ paths: [String]) {
        var packs = configuration.assertionPacks
        for path in paths where !path.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            if !packs.contains(path) {
                packs.append(path)
            }
        }
        configuration.assertionPacks = packs
    }

    func updateAssertionPack(at index: Int, to value: String) {
        var packs = configuration.assertionPacks
        guard packs.indices.contains(index) else { return }
        packs[index] = value
        configuration.assertionPacks = packs
    }

    func removeAssertionPack(at index: Int) {
        var packs = configuration.assertionPacks
        guard packs.indices.contains(index) else { return }
        packs.remove(at: index)
        configuration.assertionPacks = packs
    }

    func appendEmptyAssertionPack() {
        var packs = configuration.assertionPacks
        packs.append("")
        configuration.assertionPacks = packs
    }

    // MARK: - Runner control

    func startRunner() {
        guard !runnerIsActive, !isStartingRunner else { return }
        refreshTokenResolution()
        validateNow()
        guard configurationIssues.isEmpty, tokenResolution.issues.isEmpty, resolvedConfiguration != nil else {
            showNotice("Fix the configuration and token issues before starting the node runner.", isError: true)
            return
        }
        // Fast path: the published status already proves this is a
        // Host-managed/removed Host project. Never spawn a legacy runner for it.
        if let refusal = RunnerStartPolicy().evaluate(status: status).refusalMessage {
            showNotice(refusal, isError: true)
            return
        }
        guard let plan = CoordinatorProbePlan.make(configuration: configuration) else {
            showNotice(
                "Could not build the coordinator probe for the configured coordinator, node and project. Review those settings before starting the runner.",
                isError: true
            )
            return
        }
        isStartingRunner = true
        Task { [weak self] in
            await self?.startRunnerAfterPreflight(plan: plan)
        }
    }

    /// Re-probe the project node directory immediately before spawning so a
    /// stale "legacy" status cannot start a runner for a project the
    /// coordinator reports as Host-managed. When the probe cannot determine
    /// (coordinator unreachable, older coordinator without metadata), existing
    /// legacy behavior is preserved.
    private func startRunnerAfterPreflight(plan: CoordinatorProbePlan) async {
        defer { isStartingRunner = false }
        let client = probeClient(for: plan.coordinator)
        let freshStatus = await client.probe(plan, runnerRunning: runnerProcess.isRunning)
        guard !Task.isCancelled else { return }
        // If the coordinator/node/project/capability/harness settings changed
        // while the probe was in flight, discard the stale result (and the
        // stale refusal) and ask the user to start again with the new settings.
        guard CoordinatorProbePlan.make(configuration: configuration) == plan else {
            status = .initial(expectation: CoordinatorProbePlan.expectation(for: configuration))
            showNotice(
                "The coordinator, node or project settings changed while checking the project directory. Review them and start the runner again.",
                isError: true
            )
            refreshNow()
            return
        }
        status = freshStatus
        if let refusal = RunnerStartPolicy().evaluate(status: freshStatus).refusalMessage {
            showNotice(refusal, isError: true)
            return
        }
        guard !runnerIsActive else { return }

        // The configuration may have been edited while the probe was in
        // flight; only spawn a configuration the preflight actually verified.
        refreshTokenResolution()
        validateNow()
        guard configurationIssues.isEmpty, tokenResolution.issues.isEmpty, let resolved = resolvedConfiguration else {
            showNotice("Fix the configuration and token issues before starting the node runner.", isError: true)
            return
        }
        // A poll may have published a Host-managed status while the
        // configuration was being re-validated; check once more before spawn.
        if let refusal = RunnerStartPolicy().evaluate(status: status).refusalMessage {
            showNotice(refusal, isError: true)
            return
        }
        do {
            let builder = RunnerCommandBuilder(
                uvExecutable: resolved.uvExecutable,
                baseEnvironment: environment
            )
            let command = try builder.build(configuration: resolved, token: tokenResolution.token)
            try runnerProcess.start(command: command)
            settingsStore.save(configuration)
            notice = nil
            refreshNow()
        } catch {
            let message = (error as? LocalizedError)?.errorDescription ?? error.localizedDescription
            showNotice("Could not start the node runner: \(message)", isError: true)
            refreshNow()
        }
    }

    func stopRunner() {
        guard runnerIsActive, !isStopping else { return }
        stopRequested = true
        let process = runnerProcess
        Task { [weak self] in
            let result = await Task.detached(priority: .userInitiated) {
                process.stop(gracePeriod: 5.0)
            }.value
            guard let self else { return }
            self.stopRequested = false
            switch result.outcome {
            case .alreadyExited:
                self.showNotice("The node runner had already exited.")
            case .terminatedGracefully:
                self.showNotice("Node runner stopped gracefully (SIGTERM).")
            case .forcedKill:
                self.showNotice("Node runner ignored SIGTERM and was force-killed.", isError: true)
            case .failedToStop:
                self.showNotice("The node runner could not be stopped.", isError: true)
            }
            self.refreshNow()
        }
    }

    private func handleRunnerState(_ state: RunnerProcessState) {
        runnerState = state
        if !state.isActive {
            stopRequested = false
        }
        refreshNow()
    }

    // MARK: - Coordinator polling

    private var pollInterval: TimeInterval {
        let seconds = configuration.pollSeconds
        if seconds <= 0 { return 1.0 }
        return TimeInterval(max(1, min(20, seconds)))
    }

    private func startPolling() {
        guard pollTask == nil else { return }
        pollTask = Task { [weak self] in
            while !Task.isCancelled {
                guard let self else { return }
                await self.refreshStatus()
                do {
                    try await Task.sleep(for: .seconds(self.pollInterval))
                } catch {
                    return
                }
            }
        }
    }

    func refreshNow() {
        Task { [weak self] in
            await self?.refreshStatus()
        }
    }

    private func refreshStatus() async {
        guard !isRefreshingStatus else { return }
        guard let plan = CoordinatorProbePlan.make(configuration: configuration) else {
            status = .initial(expectation: nil)
            return
        }
        isRefreshingStatus = true
        defer { isRefreshingStatus = false }

        isRefreshing = true
        defer { isRefreshing = false }

        let client = probeClient(for: plan.coordinator)
        // Read the process controller directly so a just-started runner is
        // reflected even before its async state callback reaches the UI.
        let runnerRunning = runnerProcess.isRunning
        let newStatus = await client.probe(plan, runnerRunning: runnerRunning)
        guard !Task.isCancelled else { return }
        // Drop a result computed for settings that changed during the probe;
        // the next tick (or the reset done by configurationChanged) uses the
        // current configuration.
        guard CoordinatorProbePlan.make(configuration: configuration) == plan else { return }
        status = newStatus
    }

    private func probeClient(for baseURL: HTTPBaseURL) -> CoordinatorProbeClient {
        if let probeClient, probeClientBase == baseURL.absoluteString {
            return probeClient
        }
        let client = CoordinatorProbeClient(baseURL: baseURL, timeout: 2.0)
        probeClient = client
        probeClientBase = baseURL.absoluteString
        return client
    }

    // MARK: - Web client

    func openWebClient() {
        do {
            let base = try HTTPBaseURL.parse(configuration.webClientURL)
            if !NSWorkspace.shared.open(base.url) {
                showNotice("macOS could not open \(base.absoluteString) in the default browser.", isError: true)
            }
        } catch {
            let message = (error as? LocalizedError)?.errorDescription ?? "Invalid web client URL."
            showNotice("Web client URL is invalid: \(message)", isError: true)
        }
    }

    // MARK: - Logs

    func clearLogs() {
        logStore.clear()
        logs = []
    }

    func logsForClipboard() -> String {
        logs.map { line in
            let time = line.timestamp.formatted(.dateTime.hour().minute().second())
            return "[\(time)] \(line.stream.label) \(line.text)"
        }.joined(separator: "\n")
    }

    // MARK: - Notices

    func showNotice(_ text: String, isError: Bool = false) {
        notice = text
        noticeIsError = isError
    }

    func dismissNotice() {
        notice = nil
        noticeIsError = false
    }
}
