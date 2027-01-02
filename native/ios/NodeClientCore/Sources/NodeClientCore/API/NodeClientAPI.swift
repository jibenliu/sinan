import Foundation

/// HTTP client for the native user client.
///
/// Talks only to the browser-facing web client/edge origin:
/// - `GET /identity` (dev identity document or trusted-mode web login check)
/// - `GET /api/v1/health`
/// - `GET /api/v1/projects` (accessible project registry, PR1)
/// - `GET /api/v1/projects/{projectId}/nodes`
/// - `GET/POST /api/v1/tasks`, `GET /api/v1/tasks/{taskId}`
/// - `POST /api/v1/tasks/{taskId}/goals` (P3 goal revision)
/// - `POST /api/v1/tasks/{taskId}/commands` (P4 stop/cancel/replan + retry, soft STEER_RUN)
/// - `POST /api/v1/tasks/{taskId}/takeover` (P6 explicit same-node takeover)
/// - `GET /api/v1/tasks/{taskId}/context-manifests` (Q6 audit summaries)
/// - `GET /api/v1/approvals/{approvalId}`, `POST /api/v1/approvals/{approvalId}/decisions`
///
/// In dev mode requests carry `X-Actor`; in trusted mode they carry the
/// oauth2-proxy session `Cookie` header and never `X-Actor`. The client never
/// logs request headers or cookies and never talks directly to the coordinator
/// (which is not exposed at the edge).
public struct NodeClientAPI: Sendable {
    /// Client minimum-version metadata. The same core is
    /// compiled for the iOS app and its macOS target; each build declares the
    /// platform kind it actually is. The coordinator gate is opt-in/OFF by
    /// default and these two headers are compatibility metadata, not auth.
    public static var clientKind: String {
#if os(macOS)
        return "macos"
#else
        return "ios"
#endif
    }
    public static let clientVersion = "0.1.0"

    public let configuration: ResolvedClientConfiguration
    public let identity: ClientIdentity
    private let transport: any HTTPTransport

    public init(
        configuration: ResolvedClientConfiguration,
        identity: ClientIdentity,
        transport: any HTTPTransport = LiveHTTPTransport()
    ) {
        self.configuration = configuration
        self.identity = identity
        self.transport = transport
    }

    // MARK: - Identity / health / nodes

    public func fetchIdentity() async throws -> IdentityInfo {
        let identity = try validatedIdentity()
        let request = try makeRequest(method: "GET", url: configuration.identityURL, identity: identity)
        return try await perform(request)
    }

    public func fetchHealth() async throws -> HealthResponse {
        let identity = try validatedIdentity()
        let request = try makeRequest(
            method: "GET",
            url: configuration.baseURL.apiURL(path: "/v1/health"),
            identity: identity
        )
        return try await perform(request)
    }

    /// List the projects accessible to the caller (`GET /api/v1/projects`).
    ///
    /// The coordinator filters the list by the caller's identity/claims (dev
    /// lists all active projects; trusted intersects Host registrations with
    /// the caller's project claims) and never returns Host-local paths. Uses
    /// the same identity, validation and transport pipeline as `fetchNodes`:
    /// dev sends `X-Actor`, trusted sends only the edge `Cookie` and never
    /// `X-Actor`.
    public func fetchProjects() async throws -> [ProjectSummary] {
        let identity = try validatedIdentity()
        let request = try makeRequest(
            method: "GET",
            url: configuration.baseURL.apiURL(path: "/v1/projects"),
            identity: identity
        )
        let page: ProjectListResponse = try await perform(request)
        return page.projects
    }

    public func fetchNodes(projectID: String? = nil, harness: String? = nil, requiredMode: String? = nil) async throws -> [NodeInfo] {
        let identity = try validatedIdentity()
        let project = try resolvedProjectID(projectID)
        let encoded = BaseURL.encodePathSegment(project)
        var query: [URLQueryItem] = []
        if let harness { query.append(URLQueryItem(name: "harness", value: harness)) }
        if let requiredMode { query.append(URLQueryItem(name: "requiredMode", value: requiredMode)) }
        let request = try makeRequest(
            method: "GET",
            url: configuration.baseURL.apiURL(path: "/v1/projects/\(encoded)/nodes", query: query),
            identity: identity
        )
        let page: NodeDirectoryPage = try await perform(request)
        if let binding = page.project {
            guard binding.projectId == project, !binding.removed else {
                throw ClientError(kind: .invalidRequest, message: TaskCreatePlanner.targetChanged)
            }
            if binding.registered { return page.nodes.filter { $0.nodeId == binding.workerNodeId } }
        }
        return page.nodes
    }

    // MARK: - Tasks

    public func fetchTaskList(
        projectID: String? = nil,
        creator: String? = nil,
        limit: Int = 50,
        afterCursor: String? = nil
    ) async throws -> TaskListPage {
        let identity = try validatedIdentity()
        let project = try resolvedProjectID(projectID)
        guard (1...100).contains(limit) else {
            throw ClientError(kind: .invalidRequest, message: "Task list limit must be between 1 and 100.")
        }
        var query: [URLQueryItem] = [
            URLQueryItem(name: "projectId", value: project),
            URLQueryItem(name: "limit", value: String(limit)),
        ]
        let creatorValue = (creator ?? identity.actor)?.trimmingCharacters(in: .whitespacesAndNewlines)
        if let creatorValue, !creatorValue.isEmpty {
            query.append(URLQueryItem(name: "creator", value: creatorValue))
        }
        if let afterCursor = afterCursor?.trimmingCharacters(in: .whitespacesAndNewlines), !afterCursor.isEmpty {
            query.append(URLQueryItem(name: "afterCursor", value: afterCursor))
        }
        let request = try makeRequest(
            method: "GET",
            url: configuration.baseURL.apiURL(path: "/v1/tasks", query: query),
            identity: identity
        )
        return try await perform(request)
    }

    public func fetchTask(taskID: String) async throws -> TaskDetail {
        let identity = try validatedIdentity()
        let id = try nonEmpty(taskID, label: "Task id")
        let encoded = BaseURL.encodePathSegment(id)
        let request = try makeRequest(
            method: "GET",
            url: configuration.baseURL.apiURL(path: "/v1/tasks/\(encoded)"),
            identity: identity
        )
        return try await perform(request)
    }

    public func createTask(
        _ request: TaskCreateRequest, idempotencyKey: String, tool: ProjectTool? = nil
    ) async throws -> TaskAccepted {
        let identity = try validatedIdentity()
        let issues = Self.validateCreateRequest(request, tool: tool)
        guard issues.isEmpty else {
            throw ClientError(kind: .invalidRequest, message: issues.joined(separator: " "))
        }
        if let tool {
            let nodes = try await fetchNodes(
                projectID: request.projectId, harness: request.harness, requiredMode: request.mode
            ).filter { $0.nodeId == request.nodeId }
            guard nodes.count == 1, ProjectTool(projectID: request.projectId, node: nodes[0]) == tool else {
                throw ClientError(kind: .invalidRequest, message: TaskCreatePlanner.targetChanged)
            }
            try Task.checkCancellation()
        }
        var urlRequest = try makeRequest(
            method: "POST",
            url: configuration.baseURL.apiURL(path: "/v1/tasks"),
            identity: identity,
            idempotencyKey: idempotencyKey
        )
        urlRequest.httpBody = try JSONEncoder().encode(request)
        urlRequest.setValue("application/json", forHTTPHeaderField: "Content-Type")
        return try await perform(urlRequest)
    }

    // MARK: - P3 goal revision / P4 controls / Q6 audit

    /// Submit a P3 goal revision. The coordinator accepts only HOLDING or
    /// WAITING_DECISION snapshots, expires in-flight commands, supersedes
    /// pending approvals, raises `goalVersion` and queues `START_RUN`.
    public func reviseGoal(
        taskID: String,
        request: GoalRevisionRequest,
        idempotencyKey: String
    ) async throws -> GoalRevisionAccepted {
        let identity = try validatedIdentity()
        let id = try nonEmpty(taskID, label: "Task id")
        let issues = Self.validateGoalRevisionRequest(request)
        guard issues.isEmpty else {
            throw ClientError(kind: .invalidRequest, message: issues.joined(separator: " "))
        }
        let encoded = BaseURL.encodePathSegment(id)
        var urlRequest = try makeRequest(
            method: "POST",
            url: configuration.baseURL.apiURL(path: "/v1/tasks/\(encoded)/goals"),
            identity: identity,
            idempotencyKey: idempotencyKey
        )
        urlRequest.httpBody = try JSONEncoder().encode(request)
        urlRequest.setValue("application/json", forHTTPHeaderField: "Content-Type")
        return try await perform(urlRequest)
    }

    /// Submit a P4 task control command (`REQUEST_STOP` / `CANCEL_RUN` /
    /// `REQUEST_REPLAN`, including STOPPING retry, or soft active-turn
    /// `STEER_RUN` with an `instruction`). HTTP 202 only queues the command;
    /// callers refresh task detail before showing phase/control/steer state.
    public func requestCommand(
        taskID: String,
        request: TaskControlRequest,
        idempotencyKey: String
    ) async throws -> TaskCommandAccepted {
        let identity = try validatedIdentity()
        let id = try nonEmpty(taskID, label: "Task id")
        let issues = Self.validateTaskControlRequest(request)
        guard issues.isEmpty else {
            throw ClientError(kind: .invalidRequest, message: issues.joined(separator: " "))
        }
        let encoded = BaseURL.encodePathSegment(id)
        var urlRequest = try makeRequest(
            method: "POST",
            url: configuration.baseURL.apiURL(path: "/v1/tasks/\(encoded)/commands"),
            identity: identity,
            idempotencyKey: idempotencyKey
        )
        urlRequest.httpBody = try JSONEncoder().encode(request)
        urlRequest.setValue("application/json", forHTTPHeaderField: "Content-Type")
        return try await perform(urlRequest)
    }

    /// Submit an explicit P6 run takeover (same-node fork or cross-node
    /// workspace-bundle relay). HTTP 202 only queues a same-node START_RUN or a
    /// cross-node EXPORT_WORKSPACE command (task becomes QUEUED); callers
    /// refresh task detail/list and only show completion via the run handoff
    /// card / `latestTakeover` progress.
    ///
    /// `targetNodeId` is present in the body only for cross-node takeover;
    /// same-node requests keep the original 4-field body. This client never
    /// sends node tokens or node-identity headers to the user endpoint.
    public func requestTakeover(
        taskID: String,
        request: TakeoverRequest,
        idempotencyKey: String
    ) async throws -> TakeoverAccepted {
        let identity = try validatedIdentity()
        let id = try nonEmpty(taskID, label: "Task id")
        let issues = Self.validateTakeoverRequest(request)
        guard issues.isEmpty else {
            throw ClientError(kind: .invalidRequest, message: issues.joined(separator: " "))
        }
        let encoded = BaseURL.encodePathSegment(id)
        var urlRequest = try makeRequest(
            method: "POST",
            url: configuration.baseURL.apiURL(path: "/v1/tasks/\(encoded)/takeover"),
            identity: identity,
            idempotencyKey: idempotencyKey
        )
        urlRequest.httpBody = try JSONEncoder().encode(request)
        urlRequest.setValue("application/json", forHTTPHeaderField: "Content-Type")
        return try await perform(urlRequest)
    }

    /// Read Q6 ContextManifest audit records for authorized task readers.
    public func fetchContextManifests(
        taskID: String,
        runID: String? = nil,
        limit: Int = 100,
        afterCursor: String? = nil
    ) async throws -> ContextManifestPage {
        let identity = try validatedIdentity()
        let id = try nonEmpty(taskID, label: "Task id")
        guard (1...100).contains(limit) else {
            throw ClientError(kind: .invalidRequest, message: "Context manifest limit must be between 1 and 100.")
        }
        var query: [URLQueryItem] = [URLQueryItem(name: "limit", value: String(limit))]
        if let runID {
            let trimmed = runID.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty else {
                throw ClientError(kind: .invalidRequest, message: "runId must not be empty when provided.")
            }
            guard !trimmed.unicodeScalars.contains(where: { $0.value < 0x20 || $0.value == 0x7F }) else {
                throw ClientError(kind: .invalidRequest, message: "runId must not contain control characters.")
            }
            query.append(URLQueryItem(name: "runId", value: trimmed))
        }
        if let afterCursor {
            let trimmed = afterCursor.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty {
                query.append(URLQueryItem(name: "afterCursor", value: trimmed))
            }
        }
        let encoded = BaseURL.encodePathSegment(id)
        let request = try makeRequest(
            method: "GET",
            url: configuration.baseURL.apiURL(path: "/v1/tasks/\(encoded)/context-manifests", query: query),
            identity: identity
        )
        return try await perform(request)
    }

    // MARK: - Approvals

    public func fetchApproval(approvalID: String) async throws -> Approval {
        let identity = try validatedIdentity()
        let id = try nonEmpty(approvalID, label: "Approval id")
        let encoded = BaseURL.encodePathSegment(id)
        let request = try makeRequest(
            method: "GET",
            url: configuration.baseURL.apiURL(path: "/v1/approvals/\(encoded)"),
            identity: identity
        )
        return try await perform(request)
    }

    public func decideApproval(
        approvalID: String,
        request: ApprovalDecisionRequest,
        idempotencyKey: String
    ) async throws -> ApprovalDecisionResponse {
        let identity = try validatedIdentity()
        let id = try nonEmpty(approvalID, label: "Approval id")
        let issues = Self.validateDecisionRequest(request)
        guard issues.isEmpty else {
            throw ClientError(kind: .invalidRequest, message: issues.joined(separator: " "))
        }
        let encoded = BaseURL.encodePathSegment(id)
        var urlRequest = try makeRequest(
            method: "POST",
            url: configuration.baseURL.apiURL(path: "/v1/approvals/\(encoded)/decisions"),
            identity: identity,
            idempotencyKey: idempotencyKey
        )
        urlRequest.httpBody = try JSONEncoder().encode(request)
        urlRequest.setValue("application/json", forHTTPHeaderField: "Content-Type")
        return try await perform(urlRequest)
    }

    // MARK: - Request validation

    public static func validateCreateRequest(_ request: TaskCreateRequest, tool: ProjectTool? = nil) -> [String] {
        var issues: [String] = []
        func check(_ value: String, _ label: String) {
            let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed.isEmpty {
                issues.append("\(label) must not be empty.")
            } else if trimmed.unicodeScalars.contains(where: { $0.value < 0x20 || $0.value == 0x7F }) {
                issues.append("\(label) must not contain control characters.")
            }
        }
        check(request.clientTaskId, "clientTaskId")
        check(request.projectId, "projectId")
        check(request.nodeId, "nodeId")
        let harness = request.harness.trimmingCharacters(in: .whitespacesAndNewlines)
        if harness.isEmpty {
            issues.append(TaskCreatePlanner.missingHarnessMessage)
        } else if harness.unicodeScalars.contains(where: { $0.value < 0x20 || $0.value == 0x7F }) {
            issues.append("harness must not contain control characters.")
        } else if tool == nil && !TaskCreateDraft.harnessOptions.contains(harness) {
            issues.append(TaskCreatePlanner.invalidHarnessMessage)
        }
        issues += TaskCreatePlanner.toolIssues(
            tool, project: request.projectId, node: request.nodeId, capability: request.capabilityRef,
            harness: request.harness, mode: request.mode, goal: request.goal
        )
        check(request.mode, "mode")
        check(request.capabilityRef, "capabilityRef")
        check(request.sopRef, "sopRef")
        issues.append(contentsOf: TaskCreatePlanner.executionRequestIssues(request))
        issues.append(contentsOf: GoalValidator.validate(request.goal))
        return issues
    }

    public static func validateGoalRevisionRequest(_ request: GoalRevisionRequest) -> [String] {
        var issues: [String] = []
        if !MutationSupport.isNonNegativeInteger(request.expectedTaskRev) {
            issues.append("expectedTaskRev must be a non-negative integer string.")
        }
        if request.parentGoalVersion.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            issues.append("parentGoalVersion must not be empty.")
        } else if MutationSupport.containsControlCharacters(request.parentGoalVersion) {
            issues.append("parentGoalVersion must not contain control characters.")
        }
        if request.reason.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            issues.append("reason must not be empty.")
        } else if MutationSupport.containsControlCharacters(request.reason, allowNewlines: true) {
            issues.append("reason must not contain control characters.")
        }
        issues.append(contentsOf: GoalValidator.validate(request.goal))
        return issues
    }

    public static func validateTaskControlRequest(_ request: TaskControlRequest) -> [String] {
        var issues: [String] = []
        if !MutationSupport.isNonNegativeInteger(request.expectedTaskRev) {
            issues.append("expectedTaskRev must be a non-negative integer string.")
        }
        if request.runId.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            issues.append("runId must not be empty.")
        } else if MutationSupport.containsControlCharacters(request.runId) {
            issues.append("runId must not contain control characters.")
        }
        if !MutationSupport.isNonNegativeInteger(request.epoch) {
            issues.append("epoch must be a non-negative integer string.")
        }
        if request.kind == "RETRY_OUTPUT_APPLY" {
            if let raw = request.instruction,
               !raw.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                issues.append("instruction is only valid for STEER_RUN.")
            }
        } else if let kind = TaskControlKind(rawValue: request.kind) {
            if kind == .steerRun {
                if let raw = request.instruction {
                    let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
                    if trimmed.isEmpty {
                        issues.append("instruction must not be empty or whitespace-only.")
                    } else if raw.unicodeScalars.contains(where: { $0.value == 0 }) {
                        issues.append("instruction must not contain NUL characters.")
                    } else if trimmed.unicodeScalars.count > SteerPlanner.maxInstructionChars {
                        issues.append("instruction must be at most \(SteerPlanner.maxInstructionChars) characters.")
                    }
                } else {
                    issues.append("instruction is required for STEER_RUN.")
                }
            } else if let raw = request.instruction,
                      !raw.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                issues.append("instruction is only valid for STEER_RUN.")
            }
        } else {
            issues.append("kind must be REQUEST_STOP, CANCEL_RUN, REQUEST_REPLAN, STEER_RUN or RETRY_OUTPUT_APPLY.")
        }
        if request.reason.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            issues.append("reason must not be empty.")
        } else if MutationSupport.containsControlCharacters(request.reason, allowNewlines: true) {
            issues.append("reason must not contain control characters.")
        }
        return issues
    }

    /// Validate a P6 takeover request. Mirrors coordinator rules: positive
    /// expected rev, non-empty run id, non-negative epoch, trimmed 1..1000
    /// code-point reason with no NUL. There is no target-node field.
    public static func validateTakeoverRequest(_ request: TakeoverRequest) -> [String] {
        var issues: [String] = []
        if !MutationSupport.isNonNegativeInteger(request.expectedTaskRev) {
            issues.append("expectedTaskRev must be a non-negative integer string.")
        }
        if request.runId.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            issues.append("runId must not be empty.")
        } else if MutationSupport.containsControlCharacters(request.runId) {
            issues.append("runId must not contain control characters.")
        }
        if !MutationSupport.isNonNegativeInteger(request.epoch) {
            issues.append("epoch must be a non-negative integer string.")
        }
        if let target = request.targetNodeId {
            let trimmedTarget = target.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmedTarget.isEmpty {
                issues.append("targetNodeId must not be empty when provided.")
            } else if MutationSupport.containsControlCharacters(trimmedTarget) {
                issues.append("targetNodeId must not contain control characters.")
            } else if trimmedTarget.unicodeScalars.count > TakeoverPlanner.maxTargetNodeIDChars {
                issues.append("targetNodeId must be at most \(TakeoverPlanner.maxTargetNodeIDChars) characters.")
            }
        }
        if request.reason.unicodeScalars.contains(where: { $0.value == 0 }) {
            issues.append("reason must not contain NUL characters.")
        } else {
            let trimmed = request.reason.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed.isEmpty {
                issues.append("reason must not be empty or whitespace-only.")
            } else if trimmed.unicodeScalars.count > TakeoverPlanner.maxReasonChars {
                issues.append("reason must be at most \(TakeoverPlanner.maxReasonChars) characters.")
            }
        }
        return issues
    }

    public static func validateDecisionRequest(_ request: ApprovalDecisionRequest) -> [String] {
        var issues: [String] = []
        func check(_ value: String, _ label: String) {
            if value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                issues.append("\(label) must not be empty.")
            }
        }
        check(request.choice, "choice")
        check(request.expectedTaskRev, "expectedTaskRev")
        check(request.expectedApprovalRev, "expectedApprovalRev")
        check(request.boundDigest, "boundDigest")
        if let reason = request.reason,
           reason.unicodeScalars.contains(where: { $0.value < 0x20 && $0 != "\n" && $0 != "\t" || $0.value == 0x7F }) {
            issues.append("reason must not contain control characters.")
        }
        return issues
    }

    // MARK: - Internals

    private func resolvedProjectID(_ override: String?) throws -> String {
        let value = (override ?? configuration.projectID).trimmingCharacters(in: .whitespacesAndNewlines)
        guard !value.isEmpty else {
            throw ClientError(kind: .configuration, message: "Project id must not be empty.")
        }
        guard !value.unicodeScalars.contains(where: { $0.value < 0x20 || $0.value == 0x7F }) else {
            throw ClientError(kind: .configuration, message: "Project id must not contain control characters.")
        }
        return value
    }

    private func nonEmpty(_ value: String, label: String) throws -> String {
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            throw ClientError(kind: .invalidRequest, message: "\(label) must not be empty.")
        }
        return trimmed
    }

    private func validatedIdentity() throws -> ClientIdentity {
        guard identity.mode == configuration.identityMode else {
            throw ClientError(
                kind: .configuration,
                message: "Identity mode does not match the app configuration (configured \(configuration.identityMode.rawValue), got \(identity.mode.rawValue))."
            )
        }
        switch identity {
        case .dev(let actor):
            guard !actor.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                throw ClientError(kind: .configuration, message: "Dev actor must not be empty.")
            }
        case .trusted(let session):
            guard !session.cookieHeader.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                throw ClientError(kind: .unauthenticated, message: "No web-login session is available. Sign in through the web login.")
            }
        }
        return identity
    }

    private func makeRequest(
        method: String,
        url: URL,
        identity: ClientIdentity,
        idempotencyKey: String? = nil
    ) throws -> URLRequest {
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 20)
        request.httpMethod = method
        request.httpShouldHandleCookies = false
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        request.setValue("NodeClient/0.1.0 (Apple)", forHTTPHeaderField: "User-Agent")
        request.setValue("no-store", forHTTPHeaderField: "Cache-Control")
        request.setValue(Self.clientKind, forHTTPHeaderField: "X-Client-Kind")
        request.setValue(Self.clientVersion, forHTTPHeaderField: "X-Client-Version")

        switch identity {
        case .dev(let actor):
            request.setValue(actor.trimmingCharacters(in: .whitespacesAndNewlines), forHTTPHeaderField: "X-Actor")
        case .trusted(let session):
            // Only the edge/oauth2-proxy cookie header is attached; X-Actor is
            // never sent in trusted mode (the edge strips it anyway).
            request.setValue(session.cookieHeader, forHTTPHeaderField: "Cookie")
        }

        if let idempotencyKey {
            let trimmed = idempotencyKey.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty else {
                throw ClientError(kind: .invalidRequest, message: "Idempotency-Key must not be empty.")
            }
            request.setValue(trimmed, forHTTPHeaderField: "Idempotency-Key")
        }
        return request
    }

    private func perform<Value: Decodable>(_ request: URLRequest) async throws -> Value {
        let response: HTTPResponse
        do {
            response = try await transport.send(request)
        } catch let error as ClientError {
            throw error
        } catch is CancellationError {
            throw ClientError(kind: .cancelled, message: "Request cancelled.")
        } catch let error as URLError {
            throw ClientError.mapURLError(error)
        } catch {
            throw ClientError(kind: .transport, message: error.localizedDescription)
        }

        guard (200...299).contains(response.statusCode) else {
            throw ClientError.mapHTTP(
                status: response.statusCode,
                data: response.data,
                contentType: response.contentType,
                identityMode: configuration.identityMode
            )
        }

        do {
            return try JSONDecoder().decode(Value.self, from: response.data)
        } catch {
            let path = request.url?.path ?? "the request"
            if ClientError.isHTMLResponse(data: response.data, contentType: response.contentType) {
                if configuration.identityMode == .trusted {
                    throw ClientError(
                        kind: .unauthenticated,
                        status: response.statusCode,
                        message: "The edge returned a sign-in page instead of JSON. Sign in through the web login again."
                    )
                }
                throw ClientError(
                    kind: .invalidResponse,
                    status: response.statusCode,
                    message: "The web endpoint returned an HTML page instead of JSON for \(path). Check the base URL."
                )
            }
            throw ClientError(
                kind: .invalidResponse,
                status: response.statusCode,
                message: "The server returned an unexpected response for \(path)."
            )
        }
    }
}
