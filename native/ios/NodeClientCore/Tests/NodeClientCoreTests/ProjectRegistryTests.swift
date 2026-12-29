import Foundation
import XCTest
@testable import NodeClientCore

final class ProjectRegistryTests: XCTestCase {
    private let devConfiguration = makeDevConfiguration()
    private let trustedConfiguration = makeTrustedConfiguration()
    private let decoder = JSONDecoder()

    private func devAPI(_ transport: MockTransport) -> NodeClientAPI {
        NodeClientAPI(
            configuration: devConfiguration,
            identity: .dev(actor: "actor:U7"),
            transport: transport
        )
    }

    private func trustedAPI(_ transport: MockTransport) -> NodeClientAPI {
        NodeClientAPI(
            configuration: trustedConfiguration,
            identity: makeTrustedIdentity(),
            transport: transport
        )
    }

    // MARK: - Transport / identity

    func testFetchProjectsUsesGetProjectsPathAndDevActor() async throws {
        let transport = MockTransport(routes: [
            "GET /api/v1/projects": jsonResponse(
                json: #"{"projects":[{"projectId":"P9","displayName":"Timeline Service","registered":true}]}"#
            )
        ])
        let projects = try await devAPI(transport).fetchProjects()
        XCTAssertEqual(projects.map(\.projectId), ["P9"])
        XCTAssertEqual(projects.first?.displayName, "Timeline Service")

        XCTAssertEqual(transport.requests.count, 1)
        let request = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(request.method, "GET")
        XCTAssertEqual(request.path, "/api/v1/projects")
        XCTAssertEqual(request.url.absoluteString, "http://127.0.0.1:8081/api/v1/projects")
        XCTAssertNil(URLComponents(url: request.url, resolvingAgainstBaseURL: false)?.query)
        XCTAssertEqual(request.header("x-actor"), "actor:U7")
        XCTAssertNil(request.header("cookie"))
        XCTAssertNil(request.header("idempotency-key"), "project registry is a read")
        XCTAssertEqual(request.header("accept"), "application/json")
        XCTAssertEqual(request.header("cache-control"), "no-store")
        XCTAssertEqual(request.header("x-client-kind"), NodeClientAPI.clientKind)
        XCTAssertEqual(request.header("x-client-version"), "0.1.0")
    }

    func testFetchProjectsTrustedSendsCookieNeverActor() async throws {
        let transport = MockTransport(routes: [
            "GET /api/v1/projects": jsonResponse(json: #"{"projects":[]}"#)
        ])
        let projects = try await trustedAPI(transport).fetchProjects()
        XCTAssertEqual(projects, [])

        let request = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(request.method, "GET")
        XCTAssertEqual(request.path, "/api/v1/projects")
        XCTAssertEqual(request.header("cookie"), "__Host-sinan_sso=session-cookie-value")
        XCTAssertNil(request.header("x-actor"), "trusted mode must never send X-Actor")
        XCTAssertNil(request.header("idempotency-key"))
        XCTAssertEqual(request.header("accept"), "application/json")
        XCTAssertEqual(request.header("cache-control"), "no-store")
    }

    func testFetchProjectsEncodesNothingInPath() async throws {
        let transport = MockTransport(routes: [
            "GET /api/v1/projects": jsonResponse(json: #"{"projects":[]}"#)
        ])
        _ = try await devAPI(transport).fetchProjects()
        let request = try XCTUnwrap(transport.requests.first)
        XCTAssertEqual(request.path, "/api/v1/projects")
        XCTAssertFalse(request.path.contains("P9"))
    }

    func testFetchProjectsPropagatesHTTPAndDecodingErrors() async {
        // 403: identity/claims not authorized.
        let forbiddenTransport = MockTransport(routes: [
            "GET /api/v1/projects": jsonResponse(
                status: 403,
                json: #"{"code":"FORBIDDEN","message":"project claims do not allow this project"}"#
            )
        ])
        do {
            _ = try await devAPI(forbiddenTransport).fetchProjects()
            XCTFail("expected forbidden")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .forbidden)
            XCTAssertEqual(error.status, 403)
            XCTAssertEqual(error.code, "FORBIDDEN")
            XCTAssertTrue(error.userFacingMessage.contains("project claims"))
            XCTAssertNotNil(error.recoverySuggestion)
        } catch {
            XCTFail("unexpected error: \(error)")
        }
        XCTAssertEqual(forbiddenTransport.requests.count, 1, "errors propagate without retry")

        // 500: server errors stay retryable.
        let serverTransport = MockTransport(routes: [
            "GET /api/v1/projects": jsonResponse(
                status: 500,
                json: #"{"code":"INTERNAL","message":"internal error"}"#
            )
        ])
        do {
            _ = try await devAPI(serverTransport).fetchProjects()
            XCTFail("expected server error")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .server)
            XCTAssertEqual(error.status, 500)
            XCTAssertTrue(error.isRetryable)
        } catch {
            XCTFail("unexpected error: \(error)")
        }

        // 200 with malformed JSON.
        let malformedTransport = MockTransport(routes: [
            "GET /api/v1/projects": jsonResponse(json: "{not json")
        ])
        do {
            _ = try await devAPI(malformedTransport).fetchProjects()
            XCTFail("expected invalidResponse")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .invalidResponse)
            XCTAssertEqual(error.status, 200)
            XCTAssertTrue(error.message.contains("/api/v1/projects"))
        } catch {
            XCTFail("unexpected error: \(error)")
        }

        // 200 without the required projects array (e.g. wrong route/endpoint).
        let missingArrayTransport = MockTransport(routes: [
            "GET /api/v1/projects": jsonResponse(json: #"{"items":[]}"#)
        ])
        do {
            _ = try await devAPI(missingArrayTransport).fetchProjects()
            XCTFail("expected invalidResponse")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .invalidResponse)
        } catch {
            XCTFail("unexpected error: \(error)")
        }

        // 401 in trusted mode maps to the sign-in session-expiry kind.
        let unauthorizedTransport = MockTransport(routes: [
            "GET /api/v1/projects": jsonResponse(
                status: 401,
                json: #"{"code":"UNAUTHENTICATED","message":"trusted identity header is missing"}"#
            )
        ])
        do {
            _ = try await trustedAPI(unauthorizedTransport).fetchProjects()
            XCTFail("expected unauthenticated")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .unauthenticated)
            XCTAssertEqual(error.status, 401)
            XCTAssertTrue(error.isUnauthenticated)
            XCTAssertNotNil(error.recoverySuggestion)
        } catch {
            XCTFail("unexpected error: \(error)")
        }
    }

    func testFetchProjectsRejectsInvalidIdentityBeforeNetwork() async {
        let transport = MockTransport(routes: [:])
        let badTrustedIdentity = ClientIdentity.trusted(
            TrustedWebSession(
                cookieHeader: "   ",
                identity: IdentityInfo(mode: "trusted-header", actor: "user:alice", authenticated: true)
            )
        )
        let missingCookieAPI = NodeClientAPI(
            configuration: trustedConfiguration,
            identity: badTrustedIdentity,
            transport: transport
        )
        do {
            _ = try await missingCookieAPI.fetchProjects()
            XCTFail("expected unauthenticated")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .unauthenticated)
            XCTAssertTrue(error.message.contains("Sign in"))
        } catch {
            XCTFail("unexpected error: \(error)")
        }

        let mismatchAPI = NodeClientAPI(
            configuration: trustedConfiguration,
            identity: .dev(actor: "actor:U7"),
            transport: transport
        )
        do {
            _ = try await mismatchAPI.fetchProjects()
            XCTFail("expected configuration error")
        } catch let error as ClientError {
            XCTAssertEqual(error.kind, .configuration)
            XCTAssertTrue(error.message.contains("Identity mode"))
        } catch {
            XCTFail("unexpected error: \(error)")
        }
        XCTAssertTrue(transport.requests.isEmpty)
    }

    // MARK: - Decoding

    func testDecodesRegisteredAndLegacyProjectsTolerantly() throws {
        let json = """
        {
          "projects": [
            {
              "projectId": "P9",
              "displayName": "Timeline Service",
              "kind": "git",
              "registered": true,
              "sourceLabel": "timeline-service",
              "hostId": "host-1",
              "hostLabel": "Host A",
              "workerNodeId": "N3",
              "workerOnline": true,
              "gitRemoteIdentity": "github.com/acme/timeline",
              "profileSummary": {
                "schemaVersion": "1",
                "projectId": "P9",
                "allowedModes": ["isolated_copy", "git_worktree"],
                "defaultMode": "git_worktree",
                "hasBaseRef": true
              },
              "nodeCount": 3,
              "onlineNodeCount": 2,
              "createdAt": "2026-12-23T04:00:00Z",
              "updatedAt": "2026-12-23T04:05:00Z",
              "unknownField": {"nested": true}
            },
            {
              "projectId": "P-LEGACY",
              "displayName": null,
              "kind": "unknown",
              "registered": false,
              "sourceLabel": "",
              "hostId": "",
              "hostLabel": "",
              "workerNodeId": null,
              "workerOnline": null,
              "gitRemoteIdentity": null,
              "profileSummary": {},
              "nodeCount": 1,
              "onlineNodeCount": 0,
              "createdAt": null,
              "updatedAt": null
            }
          ],
          "extra": "ignored"
        }
        """
        let page = try decoder.decode(ProjectListResponse.self, from: Data(json.utf8))
        XCTAssertEqual(page.projects.map(\.projectId), ["P9", "P-LEGACY"])

        let registered = page.projects[0]
        XCTAssertEqual(registered.displayName, "Timeline Service")
        XCTAssertEqual(registered.kind, "git")
        XCTAssertEqual(registered.kindValue, .git)
        XCTAssertTrue(registered.registered)
        XCTAssertEqual(registered.sourceLabel, "timeline-service")
        XCTAssertEqual(registered.hostId, "host-1")
        XCTAssertEqual(registered.hostLabel, "Host A")
        XCTAssertEqual(registered.workerNodeId, "N3")
        XCTAssertEqual(registered.workerOnline, true)
        XCTAssertEqual(registered.gitRemoteIdentity, "github.com/acme/timeline")
        XCTAssertEqual(registered.nodeCount, 3)
        XCTAssertEqual(registered.onlineNodeCount, 2)
        XCTAssertEqual(registered.createdAt, "2026-12-23T04:00:00Z")
        XCTAssertEqual(registered.updatedAt, "2026-12-23T04:05:00Z")
        XCTAssertEqual(registered.profileSummary?.objectValue?["defaultMode"], .string("git_worktree"))
        XCTAssertEqual(registered.profileSummary?.objectValue?["hasBaseRef"], .bool(true))
        XCTAssertEqual(registered.profileSummary?.objectValue?["allowedModes"]?.arrayValue?.count, 2)

        let legacy = page.projects[1]
        XCTAssertEqual(legacy.displayName, "P-LEGACY", "null displayName falls back to projectId")
        XCTAssertEqual(legacy.kindValue, .unknown)
        XCTAssertFalse(legacy.registered)
        XCTAssertNil(legacy.workerNodeId)
        XCTAssertNil(legacy.workerOnline)
        XCTAssertNil(legacy.gitRemoteIdentity)
        XCTAssertNil(legacy.createdAt)
        XCTAssertNil(legacy.updatedAt)
        XCTAssertEqual(legacy.nodeCount, 1)
        XCTAssertEqual(legacy.onlineNodeCount, 0)
        XCTAssertEqual(legacy.profileSummary, .object([:]))
    }

    func testDecodesMinimalProjectWithDefaults() throws {
        let minimal = try decoder.decode(ProjectSummary.self, from: Data(#"{"projectId":"P7"}"#.utf8))
        XCTAssertEqual(minimal.projectId, "P7")
        XCTAssertEqual(minimal.displayName, "P7")
        XCTAssertEqual(minimal.kind, "unknown")
        XCTAssertEqual(minimal.kindValue, .unknown)
        XCTAssertFalse(minimal.registered)
        XCTAssertEqual(minimal.sourceLabel, "")
        XCTAssertEqual(minimal.hostId, "")
        XCTAssertEqual(minimal.hostLabel, "")
        XCTAssertNil(minimal.workerNodeId)
        XCTAssertNil(minimal.workerOnline)
        XCTAssertNil(minimal.gitRemoteIdentity)
        XCTAssertNil(minimal.profileSummary)
        XCTAssertEqual(minimal.nodeCount, 0)
        XCTAssertEqual(minimal.onlineNodeCount, 0)
        XCTAssertNil(minimal.createdAt)
        XCTAssertNil(minimal.updatedAt)

        let messy = try decoder.decode(
            ProjectSummary.self,
            from: Data(#"{"projectId":"  P8  ","displayName":"   ","kind":"svn","registered":"yes","workerNodeId":"  ","nodeCount":-3,"onlineNodeCount":"2","profileSummary":[],"hostLabel":null}"#.utf8)
        )
        XCTAssertEqual(messy.projectId, "P8")
        XCTAssertEqual(messy.displayName, "P8", "whitespace-only displayName falls back to projectId")
        XCTAssertEqual(messy.kind, "unknown", "unknown kinds map to unknown")
        XCTAssertEqual(messy.kindValue, .unknown)
        XCTAssertFalse(messy.registered)
        XCTAssertNil(messy.workerNodeId)
        XCTAssertNil(messy.profileSummary, "non-object profileSummary is ignored")
        XCTAssertEqual(messy.nodeCount, 0, "negative counts are clamped")
        XCTAssertEqual(messy.onlineNodeCount, 0)
        XCTAssertEqual(messy.hostLabel, "")
    }

    func testProjectListSkipsMalformedEntriesDeduplicatesAndRequiresArray() throws {
        let json = """
        {
          "projects": [
            null,
            "P1",
            {"displayName": "Missing id"},
            {"projectId": "P9", "displayName": "First"},
            {"projectId": "P9", "displayName": "Duplicate"},
            {"projectId": "P10", "kind": "folder", "nodeCount": 2, "onlineNodeCount": 1, "unknown": true}
          ]
        }
        """
        let page = try decoder.decode(ProjectListResponse.self, from: Data(json.utf8))
        XCTAssertEqual(page.projects.map(\.projectId), ["P9", "P10"])
        XCTAssertEqual(page.projects[0].displayName, "First")
        XCTAssertEqual(page.projects[1].kindValue, .folder)

        XCTAssertThrowsError(try decoder.decode(ProjectListResponse.self, from: Data(#"{"items":[]}"#.utf8)))
        XCTAssertThrowsError(try decoder.decode(ProjectListResponse.self, from: Data(#"{"projects":null}"#.utf8)))
        XCTAssertThrowsError(try decoder.decode(ProjectListResponse.self, from: Data(#"{"projects":{}}"#.utf8)))

        let empty = try decoder.decode(ProjectListResponse.self, from: Data(#"{"projects":[]}"#.utf8))
        XCTAssertEqual(empty.projects, [])
    }

    func testProjectListRequestEncodingRoundTripsProjects() throws {
        let project = ProjectSummary(
            projectId: "P9",
            displayName: "Timeline Service",
            kind: "git",
            registered: true,
            sourceLabel: "timeline-service",
            hostId: "host-1",
            hostLabel: "Host A",
            workerNodeId: "N3",
            workerOnline: true,
            profileSummary: .object(["defaultMode": .string("git_worktree")]),
            nodeCount: 2,
            onlineNodeCount: 1
        )
        let encoded = try JSONEncoder().encode(ProjectListResponse(projects: [project]))
        let decoded = try decoder.decode(ProjectListResponse.self, from: encoded)
        XCTAssertEqual(decoded.projects, [project])
    }

    // MARK: - Presentation

    func testProjectPresentationFallbacksAndLabels() {
        let registered = ProjectSummary(
            projectId: "P9",
            displayName: "Timeline Service",
            kind: "git",
            registered: true,
            sourceLabel: "timeline-service",
            hostId: "host-1",
            hostLabel: "Host A",
            workerNodeId: "N3",
            workerOnline: true,
            nodeCount: 3,
            onlineNodeCount: 2
        )
        XCTAssertEqual(registered.resolvedDisplayName, "Timeline Service")
        XCTAssertEqual(registered.kindLabel, "Git repository")
        XCTAssertEqual(registered.registrationLabel, "Registered")
        XCTAssertEqual(registered.hostDisplayLabel, "Host A")
        XCTAssertEqual(registered.sourceDisplayLabel, "timeline-service")
        XCTAssertEqual(registered.workerStatusLabel, "worker online")
        XCTAssertEqual(registered.nodeSummaryLabel, "2/3 nodes online")
        XCTAssertTrue(registered.pickerDetailText.contains("P9"))
        XCTAssertTrue(registered.pickerDetailText.contains("Git repository"))
        XCTAssertTrue(registered.pickerDetailText.contains("timeline-service"))
        XCTAssertTrue(registered.pickerDetailText.contains("host Host A"))
        XCTAssertTrue(registered.pickerDetailText.contains("Registered"))
        XCTAssertTrue(registered.pickerDetailText.contains("worker online"))
        XCTAssertTrue(registered.pickerDetailText.contains("2/3 nodes online"))
        XCTAssertTrue(registered.selectionAccessibilityLabel.contains("Select project Timeline Service"))

        let legacy = ProjectSummary(projectId: "P1")
        XCTAssertEqual(legacy.displayName, "P1")
        XCTAssertEqual(legacy.resolvedDisplayName, "P1")
        XCTAssertEqual(legacy.kindLabel, "Unknown")
        XCTAssertEqual(legacy.registrationLabel, "Legacy (unregistered)")
        XCTAssertEqual(legacy.hostDisplayLabel, "—")
        XCTAssertEqual(legacy.sourceDisplayLabel, "—")
        XCTAssertEqual(legacy.workerStatusLabel, "worker —")
        XCTAssertEqual(legacy.nodeSummaryLabel, "0/0 nodes online")
        XCTAssertTrue(legacy.pickerDetailText.contains("Legacy (unregistered)"))
        XCTAssertTrue(legacy.pickerDetailText.contains("worker —"))

        let offline = ProjectSummary(
            projectId: "P2",
            displayName: "  Worktree  ",
            kind: "folder",
            registered: true,
            hostLabel: "   ",
            workerOnline: false,
            nodeCount: 1,
            onlineNodeCount: 0
        )
        XCTAssertEqual(offline.resolvedDisplayName, "Worktree")
        XCTAssertEqual(offline.kindLabel, "Folder")
        XCTAssertEqual(offline.hostDisplayLabel, "—")
        XCTAssertEqual(offline.workerStatusLabel, "worker offline")
        XCTAssertEqual(offline.nodeSummaryLabel, "0/1 nodes online")

        let dirty = ProjectSummary(
            projectId: "P3",
            displayName: "Line\nBreak",
            sourceLabel: "src\rleaf",
            hostLabel: "Host\tA"
        )
        XCTAssertFalse(dirty.resolvedDisplayName.contains("\n"))
        XCTAssertFalse(dirty.hostDisplayLabel.contains("\t"))
        XCTAssertFalse(dirty.sourceDisplayLabel.contains("\r"))
    }
}
