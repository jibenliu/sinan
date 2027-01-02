import Foundation
import NodeClientCore
import SwiftUI

/// Main-actor view model shared by the iOS app and the optional macOS target.
///
/// It owns editable configuration, identity/session state, task list/detail
/// state, auto-refresh and decision submission. All network/model logic lives
/// in `NodeClientCore`; this type only orchestrates UI state. Writes are never
/// optimistic: after a decision or task creation, authoritative state is
/// re-fetched from the server.
///
/// Feature behaviour is split across extensions in sibling files:
/// `AppModel+Tasks.swift`, `AppModel+Controls.swift`, `AppModel+Takeover.swift`,
/// `AppModel+ContextAudit.swift`, `AppModel+Projects.swift`, and
/// `AppModel+WebLinks.swift`. Stored state stays in this declaration.
@MainActor
final class AppModel: ObservableObject {
    struct Notice: Identifiable, Equatable {
        let id = UUID()
        let tone: PresentationTone
        let title: String?
        let message: String
    }

    struct ActionError: Identifiable, Equatable {
        let id = UUID()
        let title: String
        let message: String
        let hint: String?
    }

    enum CreateResult {
        case success(TaskCreated)
        case failure(message: String, goalIssues: [String], code: String?)
    }

    enum GoalRevisionResult {
        case success(GoalRevisionOutcome)
        case failure(MutationFailure)
    }

    enum SteerResult {
        case success(SteerOutcome)
        case failure(MutationFailure)
    }

    enum TakeoverResult {
        case success(TakeoverOutcome)
        case failure(MutationFailure)
    }

    // MARK: - Dependencies

    private let settingsStore: any ClientSettingsStoring
    private let resolver = ClientConfigurationResolver()

    private var started = false
    private var foreground = true
    private var refreshTask: Task<Void, Never>?
    var detailGeneration = 0
    var contextGeneration = 0

    // MARK: - Published state

    @Published private(set) var configuration: ClientConfiguration
    @Published private(set) var activeConfiguration: ResolvedClientConfiguration?
    @Published private(set) var configurationIssues: [ClientConfigurationIssue] = []

    @Published private(set) var identityInfo: IdentityInfo?
    @Published private(set) var trustedSession: TrustedWebSession?
    @Published private(set) var needsSignIn = false
    @Published private(set) var identityError: String?

    @Published var tasks: [TaskListItem] = []
    @Published var tasksError: String?
    @Published var isLoadingTasks = false
    @Published var tasksUpdatedAt: Date?
    @Published var isRefreshing = false

    @Published var navigationPath: [String] = []
    @Published var taskDetail: TaskDetail?
    @Published var detailError: String?
    @Published var isLoadingDetail = false
    @Published var detailUpdatedAt: Date?

    @Published var decisionInFlight: String?
    @Published var decisionBanner: DecisionOutcome?
    @Published var actionError: ActionError?
    @Published var isCreating = false

    @Published var controlInFlight: String?
    @Published var controlBanner: TaskControlOutcome?
    @Published var outputApplyRetryInFlight = false
    @Published var goalRevisionInFlight = false
    @Published var goalBanner: GoalRevisionOutcome?
    @Published var steerInFlight = false
    @Published var steerBanner: SteerOutcome?
    @Published var steerError: MutationFailure?

    // P6 same-node takeover (tracked queued state until Q1 shows the new
    // run/handoff; Q1 `latestTakeover` is rendered when the coordinator emits
    // it for cross-node takeovers).
    @Published var takeoverInFlight = false
    @Published var trackedTakeover: TakeoverTracker?
    @Published var takeoverError: MutationFailure?
    var takeoverErrorTaskID: String?
    // Cross-node target picker directory (fetched while takeover is available).
    @Published var takeoverNodes: [NodeInfo] = []
    @Published var takeoverNodesError: String?
    @Published var isLoadingTakeoverNodes = false
    @Published var takeoverNodesProjectID: String?
    @Published var takeoverNodesUpdatedAt: Date?
    var takeoverNodesGeneration = 0

    @Published var contextManifests: [ContextManifestSummary] = []
    @Published var contextManifestsError: String?
    @Published var isLoadingContextManifests = false
    @Published var contextManifestsUpdatedAt: Date?
    @Published var contextManifestsTaskID: String?
    @Published var contextManifestsHasMore = false

    // Accessible project registry (GET /api/v1/projects). The manual Project
    // id setting remains a fallback when the list is empty or fails to load.
    @Published var projects: [ProjectSummary] = []
    @Published var projectsError: String?
    @Published var isLoadingProjects = false
    @Published var projectsUpdatedAt: Date?
    var projectsGeneration = 0

    @Published var nodes: [NodeInfo] = []
    @Published var nodesError: String?
    @Published var isLoadingNodes = false
    /// Project the current `nodes` list belongs to (nil after clear/failure to
    /// resolve). The create-task form only shows nodes for its draft project.
    @Published var nodesProjectID: String?
    var nodesGeneration = 0

    @Published var loginSheetPresented = false
    @Published private(set) var isCompletingLogin = false
    @Published private(set) var loginVerificationError: String?
    @Published var notice: Notice?

    // MARK: - Init

    init(
        settingsStore: any ClientSettingsStoring = UserDefaultsClientSettingsStore(),
        environment: [String: String] = ProcessInfo.processInfo.environment
    ) {
        self.settingsStore = settingsStore
        let loaded = settingsStore.load() ?? ClientConfiguration.default
        self.configuration = loaded
        let resolution = resolver.resolve(loaded)
        self.activeConfiguration = resolution.configuration
        self.configurationIssues = resolution.issues
    }

    // MARK: - Derived state

    var selectedTaskID: String? { navigationPath.last }
    var projectID: String { activeConfiguration?.projectID ?? configuration.projectID }
    var identityMode: IdentityMode { activeConfiguration?.identityMode ?? configuration.identityMode }
    var isTrustedMode: Bool { identityMode == .trusted }
    var baseURLString: String { activeConfiguration?.baseURL.absoluteString ?? configuration.baseURL }
    var isSignedIn: Bool { trustedSession != nil }
    var canSignIn: Bool { isTrustedMode && activeConfiguration != nil }
    var canUseAPI: Bool { currentIdentity != nil }

    var identitySummary: String {
        switch identityMode {
        case .dev:
            let actor = activeConfiguration?.devActor ?? configuration.devActor
            return "Dev actor: \(actor)"
        case .trusted:
            if let session = trustedSession {
                let projects = session.projects.isEmpty ? "no project claims" : session.projects.joined(separator: ", ")
                return "Signed in as \(session.actor ?? "unknown") · projects: \(projects)"
            }
            return needsSignIn ? "Not signed in — use Sign in" : "Trusted web login"
        }
    }

    var signInPrompt: String? {
        guard isTrustedMode else { return nil }
        if let identityError, needsSignIn { return identityError }
        return needsSignIn ? "Sign in through the web login to load tasks and decide approvals." : nil
    }

    /// Identity ready enough to issue API requests.
    var currentIdentity: ClientIdentity? {
        guard let config = activeConfiguration else { return nil }
        switch config.identityMode {
        case .dev:
            guard let actor = config.devActor, !actor.isEmpty else { return nil }
            return .dev(actor: actor)
        case .trusted:
            guard let session = trustedSession else { return nil }
            return .trusted(session)
        }
    }

    func makeService() -> TaskQueryService? {
        guard let config = activeConfiguration, let identity = currentIdentity else { return nil }
        return TaskQueryService(api: NodeClientAPI(configuration: config, identity: identity))
    }

    private func makeAPI() -> NodeClientAPI? {
        guard let config = activeConfiguration, let identity = currentIdentity else { return nil }
        return NodeClientAPI(configuration: config, identity: identity)
    }

    // MARK: - Lifecycle

    /// Called once from the root view's task.
    func start() async {
        guard !started else { return }
        started = true
        startAutoRefresh()
        await establishIdentityAndLoad()
    }

    func setForeground(_ value: Bool) {
        foreground = value
        if value, started, currentIdentity != nil, tasks.isEmpty, tasksError == nil {
            Task { [weak self] in await self?.refreshAll(silent: false) }
        }
    }

    private func startAutoRefresh() {
        refreshTask?.cancel()
        refreshTask = Task { [weak self] in
            while !Task.isCancelled {
                guard let self else { return }
                let enabled = self.activeConfiguration?.autoRefreshEnabled ?? false
                let interval = enabled ? TimeInterval(max(1, self.activeConfiguration?.refreshSeconds ?? 3)) : 2.0
                do {
                    try await Task.sleep(for: .seconds(interval))
                } catch {
                    return
                }
                guard self.foreground,
                      self.activeConfiguration?.autoRefreshEnabled == true,
                      self.currentIdentity != nil,
                      self.decisionInFlight == nil,
                      self.controlInFlight == nil,
                      !self.goalRevisionInFlight,
                      !self.steerInFlight,
                      !self.takeoverInFlight,
                      !self.isCreating,
                      !self.isRefreshing
                else { continue }
                await self.refreshAll(silent: true)
            }
        }
    }

    // MARK: - Identity / configuration

    /// Validate and apply a configuration draft. Returns validation issues
    /// (empty on success). Persists non-secret settings and rebuilds the
    /// session when the mode or origin changed.
    @discardableResult
    func applyConfiguration(_ draft: ClientConfiguration) async -> [ClientConfigurationIssue] {
        let resolution = resolver.resolve(draft)
        guard resolution.isValid, let resolved = resolution.configuration else {
            configurationIssues = resolution.issues
            return resolution.issues
        }

        let previousBase = activeConfiguration?.baseURL.absoluteString
        let previousMode = activeConfiguration?.identityMode
        let previousProject = activeConfiguration?.projectID
        let originOrModeChanged = previousBase != resolved.baseURL.absoluteString || previousMode != resolved.identityMode
        let projectChanged = previousProject != resolved.projectID

        configuration = draft
        activeConfiguration = resolved
        configurationIssues = []
        settingsStore.save(draft)

        if originOrModeChanged {
            trustedSession = nil
            identityInfo = nil
            tasks = []
            taskDetail = nil
            navigationPath = []
            tasksError = nil
            detailError = nil
            decisionBanner = nil
            actionError = nil
            controlBanner = nil
            goalBanner = nil
            steerInFlight = false
            steerBanner = nil
            steerError = nil
            takeoverInFlight = false
            trackedTakeover = nil
            takeoverError = nil
            takeoverErrorTaskID = nil
            resetTakeoverNodeState()
            contextManifests = []
            contextManifestsError = nil
            contextManifestsTaskID = nil
            contextManifestsHasMore = false
            resetProjectsState()
            resetNodesState()
            needsSignIn = false
            identityError = nil
        }
        if projectChanged, !originOrModeChanged {
            resetNodesState()
        }
        startAutoRefresh()
        await establishIdentityAndLoad()
        return []
    }

    private func establishIdentityAndLoad() async {
        guard let config = activeConfiguration else { return }
        guard let identity = currentIdentity else {
            if config.identityMode == .trusted {
                needsSignIn = true
                tasks = []
                taskDetail = nil
            }
            return
        }
        let api = NodeClientAPI(configuration: config, identity: identity)
        do {
            let info = try await api.fetchIdentity()
            switch config.identityMode {
            case .dev:
                if info.isTrusted {
                    identityError = "The web endpoint reports trusted-header identity, but this app is configured for dev mode. Switch to Trusted web login or start the web client in dev mode."
                    tasksError = identityError
                    return
                }
                identityInfo = info
                needsSignIn = false
                identityError = nil
                await refreshAll(silent: false)
            case .trusted:
                guard info.isTrusted, info.isAuthenticated, let actor = info.trimmedActor, !actor.isEmpty else {
                    handleSessionExpired(message: "The web session is not authenticated. Sign in through the web login.")
                    return
                }
                if case .trusted(let session) = identity {
                    trustedSession = session.replacingIdentity(info)
                }
                identityInfo = info
                needsSignIn = false
                identityError = nil
                await refreshAll(silent: false)
            }
        } catch let error as ClientError {
            if handleUnauthenticatedIfNeeded(error) { return }
            identityError = error.userFacingMessage + (error.recoverySuggestion.map { " — \($0)" } ?? "")
            tasksError = identityError
        } catch {
            identityError = error.localizedDescription
            tasksError = identityError
        }
    }

    private func handleSessionExpired(message: String) {
        trustedSession = nil
        identityInfo = nil
        needsSignIn = true
        identityError = message
        tasks = []
        taskDetail = nil
        navigationPath = []
        tasksError = nil
        detailError = nil
        decisionInFlight = nil
        decisionBanner = nil
        controlInFlight = nil
        controlBanner = nil
        goalRevisionInFlight = false
        goalBanner = nil
        steerInFlight = false
        steerBanner = nil
        steerError = nil
        takeoverInFlight = false
        trackedTakeover = nil
        takeoverError = nil
        takeoverErrorTaskID = nil
        resetTakeoverNodeState()
        contextManifests = []
        contextManifestsError = nil
        contextManifestsTaskID = nil
        contextManifestsHasMore = false
        resetProjectsState()
        resetNodesState()
    }

    /// Returns true when the error represents an expired/missing trusted
    /// session that was cleared (so callers should stop and not show a
    /// separate error).
    func handleUnauthenticatedIfNeeded(_ error: ClientError) -> Bool {
        guard error.kind == .unauthenticated || error.kind == .unexpectedRedirect else { return false }
        guard activeConfiguration?.identityMode == .trusted else { return false }
        handleSessionExpired(message: error.userFacingMessage + (error.recoverySuggestion.map { " — \($0)" } ?? ""))
        return true
    }

    func beginLogin() {
        guard canSignIn else { return }
        loginVerificationError = nil
        isCompletingLogin = false
        loginSheetPresented = true
    }

    func cancelLogin() {
        loginSheetPresented = false
        loginVerificationError = nil
        isCompletingLogin = false
    }

    func clearLoginError() {
        loginVerificationError = nil
    }

    /// Hand cookies captured from the WKWebView login to the API client, verify
    /// them through `GET /identity` (never logs or persists them in
    /// UserDefaults/project files), then load tasks.
    func completeLogin(cookies: [CookieRecord]) async {
        guard let config = activeConfiguration, config.identityMode == .trusted else {
            loginVerificationError = "Trusted web login is only available in trusted mode."
            return
        }
        isCompletingLogin = true
        loginVerificationError = nil
        defer { isCompletingLogin = false }

        guard let header = CookieHeaderBuilder.header(for: config.baseURL.url, cookies: cookies) else {
            loginVerificationError = "No usable edge session cookie was found for \(config.baseURL.host). Finish signing in in the web view, then try again."
            return
        }
        let placeholder = IdentityInfo(mode: "trusted-header", authenticated: true)
        let bootstrap = NodeClientAPI(
            configuration: config,
            identity: .trusted(TrustedWebSession(cookieHeader: header, identity: placeholder))
        )
        do {
            let info = try await bootstrap.fetchIdentity()
            guard info.isTrusted, info.isAuthenticated, let actor = info.trimmedActor, !actor.isEmpty else {
                loginVerificationError = "The edge session did not produce an authenticated trusted subject. Check the OIDC login and project claims."
                return
            }
            let session = TrustedWebSession(cookieHeader: header, identity: info)
            trustedSession = session
            identityInfo = info
            needsSignIn = false
            identityError = nil
            loginVerificationError = nil
            loginSheetPresented = false
            notice = Notice(tone: .success, title: "Signed in", message: "Signed in as \(actor).")
            await refreshAll(silent: false)
            await loadProjects()
        } catch let error as ClientError {
            loginVerificationError = error.userFacingMessage + (error.recoverySuggestion.map { " — \($0)" } ?? "")
        } catch {
            loginVerificationError = error.localizedDescription
        }
    }

    /// Forget the in-memory edge session. WebKit may still hold the
    /// oauth2-proxy SSO cookie (system-managed), so a fresh sign-in can
    /// complete without re-entering credentials if the IdP session is alive.
    func forgetSession() {
        trustedSession = nil
        identityInfo = nil
        needsSignIn = true
        identityError = nil
        tasks = []
        taskDetail = nil
        navigationPath = []
        tasksError = nil
        detailError = nil
        decisionBanner = nil
        actionError = nil
        controlInFlight = nil
        controlBanner = nil
        goalRevisionInFlight = false
        goalBanner = nil
        steerInFlight = false
        steerBanner = nil
        steerError = nil
        takeoverInFlight = false
        trackedTakeover = nil
        takeoverError = nil
        takeoverErrorTaskID = nil
        resetTakeoverNodeState()
        contextManifests = []
        contextManifestsError = nil
        contextManifestsTaskID = nil
        contextManifestsHasMore = false
        resetProjectsState()
        resetNodesState()
        notice = Notice(
            tone: .info,
            title: "Signed out locally",
            message: "The in-memory API session was cleared. WebKit may still hold the edge SSO cookie until it expires or you sign out at the edge."
        )
    }

    // MARK: - Configuration reset

    func resetToDefaults() {
        configuration = .default
        let resolution = resolver.resolve(.default)
        configurationIssues = resolution.issues
    }
}
