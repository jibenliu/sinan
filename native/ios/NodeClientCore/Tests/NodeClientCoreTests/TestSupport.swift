import Foundation
import XCTest
@testable import NodeClientCore

struct RecordedRequest: Sendable, Equatable {
    let method: String
    let url: URL
    let headers: [String: String]
    let body: Data?

    /// Percent-encoded request path (what actually goes on the wire).
    var path: String {
        URLComponents(url: url, resolvingAgainstBaseURL: false)?.percentEncodedPath ?? url.path
    }

    var queryItems: [String: String] {
        guard let components = URLComponents(url: url, resolvingAgainstBaseURL: false),
              let items = components.queryItems else { return [:] }
        var result: [String: String] = [:]
        for item in items {
            result[item.name] = item.value ?? ""
        }
        return result
    }

    func header(_ name: String) -> String? {
        headers[name.lowercased()]
    }

    func decodeBody<Value: Decodable>(_ type: Value.Type) throws -> Value {
        try JSONDecoder().decode(type, from: body ?? Data())
    }
}

/// Deterministic transport double. Records every request and lets tests route
/// by method/path or throw transport errors.
final class MockTransport: HTTPTransport, @unchecked Sendable {
    typealias Handler = @Sendable (RecordedRequest) throws -> HTTPResponse

    private let lock = NSLock()
    private var recorded: [RecordedRequest] = []
    private let handler: Handler

    init(handler: @escaping Handler) {
        self.handler = handler
    }

    convenience init(routes: [String: HTTPResponse], fallback: HTTPResponse? = nil) {
        let defaultResponse = fallback ?? HTTPResponse(
            statusCode: 404,
            headers: ["Content-Type": "application/json"],
            data: Data(#"{"code":"NOT_FOUND","message":"route not found"}"#.utf8)
        )
        self.init { request in
            if let response = routes["\(request.method) \(request.path)"] {
                return response
            }
            return defaultResponse
        }
    }

    func send(_ request: URLRequest) async throws -> HTTPResponse {
        var headers: [String: String] = [:]
        for (key, value) in request.allHTTPHeaderFields ?? [:] {
            headers[key.lowercased()] = value
        }
        let recordedRequest = RecordedRequest(
            method: request.httpMethod ?? "GET",
            url: request.url ?? URL(string: "http://invalid.invalid")!,
            headers: headers,
            body: request.httpBody
        )
        lock.withLock {
            recorded.append(recordedRequest)
        }
        return try handler(recordedRequest)
    }

    var requests: [RecordedRequest] {
        lock.withLock { recorded }
    }
}

func jsonResponse(
    status: Int = 200,
    json: String,
    headers: [String: String] = ["Content-Type": "application/json"]
) -> HTTPResponse {
    HTTPResponse(statusCode: status, headers: headers, data: Data(json.utf8))
}

func makeDevConfiguration(
    baseURL: String = "http://127.0.0.1:8081",
    actor: String = "actor:U7",
    projectID: String = "P9"
) -> ResolvedClientConfiguration {
    var raw = ClientConfiguration.default
    raw.baseURL = baseURL
    raw.identityMode = .dev
    raw.devActor = actor
    raw.projectID = projectID
    let resolution = ClientConfigurationResolver().resolve(raw)
    precondition(resolution.isValid, "invalid test configuration: \(resolution.issues)")
    return resolution.configuration!
}

func makeTrustedConfiguration(
    baseURL: String = "https://sinan.example.com",
    projectID: String = "P9"
) -> ResolvedClientConfiguration {
    var raw = ClientConfiguration.default
    raw.baseURL = baseURL
    raw.identityMode = .trusted
    raw.projectID = projectID
    let resolution = ClientConfigurationResolver().resolve(raw)
    precondition(resolution.isValid, "invalid test configuration: \(resolution.issues)")
    return resolution.configuration!
}

func makeTrustedIdentity(
    actor: String = "user:alice",
    projects: [String] = ["P9", "P10"],
    cookie: String = "__Host-sinan_sso=session-cookie-value"
) -> ClientIdentity {
    let info = IdentityInfo(
        mode: "trusted-header",
        actor: actor,
        authenticated: true,
        actorEditable: false,
        projects: projects,
        identityHeader: "X-Authenticated-Subject",
        projectClaimsHeader: "X-Authenticated-Projects"
    )
    return .trusted(TrustedWebSession(cookieHeader: cookie, identity: info))
}

func makeApproval(
    id: String = "approval-1",
    taskID: String? = "task-1",
    kind: String = "CORRECTION",
    state: String = "PENDING",
    choices: [String] = ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
    executable: Bool? = true,
    remainingSeconds: Int? = 600,
    approvalRev: String = "1",
    taskRev: String = "3",
    boundDigest: String = "sha256:bound",
    boundFacts: [String: JSONValue]? = nil,
    choice: String? = nil
) -> Approval {
    Approval(
        approvalId: id,
        taskId: taskID,
        runId: "run-1",
        kind: kind,
        state: state,
        approvalRev: approvalRev,
        taskRev: taskRev,
        boundDigest: boundDigest,
        expiresAt: "2026-12-23T10:00:00Z",
        choices: choices,
        remainingSeconds: remainingSeconds,
        executable: executable,
        boundFacts: boundFacts ?? [
            "taskId": .string(taskID ?? "task-1"),
            "runId": .string("run-1"),
            "nodeId": .string("N3"),
            "epoch": .string("1"),
            "goalVersion": .string("1"),
            "workspaceRev": .string("W0"),
            "allowedChoiceSet": .array(choices.map { .string($0) }),
            "expiresAt": .string("2026-12-23T10:00:00Z"),
        ],
        evidence: nil,
        decisionRef: "D1",
        actor: nil,
        choice: choice
    )
}

func makeTaskDetail(
    taskID: String = "task-1",
    phase: String = "WAITING_DECISION",
    rev: String = "3",
    approvals: [Approval]? = nil,
    control: ControlCommand? = nil,
    goal: Goal? = nil,
    goalVersion: String = "1",
    currentRunId: String? = "run-1",
    currentRunEpoch: String? = "1",
    currentRunNodeId: String? = nil
) -> TaskDetail {
    let effectiveApprovals = approvals ?? [makeApproval(taskID: taskID, taskRev: rev)]
    return TaskDetail(
        taskId: taskID,
        projectId: "P9",
        creator: "actor:U7",
        clientTaskId: "ios-task-1",
        goalVersion: goalVersion,
        phase: phase,
        rev: rev,
        currentRunId: currentRunId,
        currentRunEpoch: currentRunEpoch,
        currentRunNodeId: currentRunNodeId,
        latestControlCommand: control,
        goal: goal ?? GoalText.sample(),
        approvals: effectiveApprovals
    )
}

func makeControl(
    id: String = "cmd-control-1",
    kind: String = "REQUEST_STOP",
    status: String = "PENDING",
    runId: String? = "run-1",
    epoch: String? = "1",
    expectedPhase: String? = nil,
    receipt: ControlReceipt? = nil,
    instruction: String? = nil,
    createdAt: String? = "2026-12-23T04:00:00Z"
) -> ControlCommand {
    let defaultPhase: String
    switch kind {
    case "REQUEST_REPLAN": defaultPhase = "WAITING_DECISION"
    case "STEER_RUN": defaultPhase = "RUNNING"
    default: defaultPhase = "STOPPING"
    }
    return ControlCommand(
        commandId: id,
        kind: kind,
        status: status,
        runId: runId,
        epoch: epoch,
        expectedPhase: expectedPhase ?? defaultPhase,
        instruction: instruction,
        targetNodeId: "N3",
        claimedBy: nil,
        nativeReceipt: receipt,
        createdAt: createdAt,
        updatedAt: "2026-12-23T04:00:01Z"
    )
}

func makeManifestRecord(
    manifestId: String = "manifest-1",
    taskId: String = "task-1",
    runId: String = "run-1",
    commandId: String? = "cmd-1",
    goalVersion: String = "1",
    p0Digest: String = "sha256:p0",
    manifestDigest: String = "sha256:manifest",
    createdAt: String = "2026-12-23T04:00:00Z",
    tokenValue: Int = 128,
    planRef: String = "S1",
    included: Int = 1,
    omitted: Int = 0,
    summaries: Int = 0
) -> ContextManifestRecord {
    ContextManifestRecord(
        manifestId: manifestId,
        taskId: taskId,
        runId: runId,
        commandId: commandId,
        goalVersion: goalVersion,
        p0Digest: p0Digest,
        manifestDigest: manifestDigest,
        createdAt: createdAt,
        manifest: ContextManifest(
            goalVersion: goalVersion,
            planRef: planRef,
            p0Digest: p0Digest,
            includedEvidence: (0..<included).map { .object(["kind": .string("GOAL"), "ref": .string("goal:\($0)")]) },
            omittedEntries: (0..<omitted).map { .object(["ref": .string("history:\($0)"), "reason": .string("BUDGET")]) },
            summarySources: (0..<summaries).map { .object(["ref": .string("summary:\($0)")]) },
            renderer: ContextManifestRenderer(name: "context-renderer", version: "1.0.0"),
            tokenEstimate: ContextManifestTokenEstimate(method: "heuristic", value: tokenValue),
            createdAt: createdAt
        )
    )
}

func makeTaskSummary(
    taskID: String = "task-1",
    phase: String = "WAITING_DECISION",
    rev: String = "3"
) -> TaskSummary {
    TaskSummary(
        taskId: taskID,
        projectId: "P9",
        creator: "actor:U7",
        clientTaskId: "ios-task-\(taskID)",
        goalVersion: "1",
        phase: phase,
        rev: rev,
        currentRunId: "run-1"
    )
}

class NodeClientTestCase: XCTestCase {
    private var tempDirectories: [URL] = []

    override func tearDown() {
        for url in tempDirectories {
            try? FileManager.default.removeItem(at: url)
        }
        tempDirectories.removeAll()
        super.tearDown()
    }

    @discardableResult
    func makeTempDirectory(prefix: String = "nodeclient-tests") -> URL {
        let url = FileManager.default.temporaryDirectory
            .appendingPathComponent("\(prefix)-\(UUID().uuidString)", isDirectory: true)
        try! FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        let standardized = url.standardizedFileURL
        tempDirectories.append(standardized)
        return standardized
    }

    func makeIsolatedDefaults() -> (UserDefaults, String) {
        let suite = "com.agentconsistency.nodeclient.tests.\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suite)!
        defaults.removePersistentDomain(forName: suite)
        addTeardownBlock {
            UserDefaults(suiteName: suite)?.removePersistentDomain(forName: suite)
        }
        return (defaults, suite)
    }
}
