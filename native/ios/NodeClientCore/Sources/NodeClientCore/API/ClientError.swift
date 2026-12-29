import Foundation

/// Normalized client error surfaced by the API layer and shown in the UI.
///
/// Messages never include request headers, cookies or tokens. Conflict and
/// stale-state errors are explicit so the UI can refresh and retry without
/// pretending a decision succeeded.
public struct ClientError: Error, Equatable, LocalizedError, Sendable {
    public enum Kind: String, Equatable, Sendable {
        case configuration
        case invalidRequest
        case transport
        case timeout
        case cancelled
        case unauthenticated
        case forbidden
        case notFound
        case conflict
        case preconditionFailed
        case gone
        case unsupported
        case badRequest
        case server
        case invalidResponse
        case unexpectedRedirect
    }

    public let kind: Kind
    public let status: Int?
    public let code: String?
    public let message: String

    public init(kind: Kind, status: Int? = nil, code: String? = nil, message: String) {
        self.kind = kind
        self.status = status
        self.code = code
        self.message = message
    }

    public var errorDescription: String? {
        userFacingMessage
    }

    public var userFacingMessage: String {
        var prefix: String
        if let status {
            prefix = "HTTP \(status)"
            if let code, !code.isEmpty {
                prefix += " \(code)"
            }
            prefix += ": "
        } else if let code, !code.isEmpty {
            prefix = "\(code): "
        } else {
            prefix = ""
        }
        return prefix + message
    }

    public var recoverySuggestion: String? {
        if let code {
            switch code {
            case "KEY_REUSED":
                return "Retry with a fresh idempotency key (for tasks, a fresh client task id). The previous key was used with a different request."
            case "APPROVAL_STALE", "REV_CONFLICT", "APPROVAL_FINAL":
                return "The task or approval changed since it was loaded. Refresh to see the current state before acting again."
            case "BOUND_DIGEST_MISMATCH":
                return "The approval binding changed. Refresh the task and review the approval again."
            case "EXPIRED", "APPROVAL_EXPIRED":
                return "This approval has expired. Refresh the task to see the current state."
            case "INVALID_TASK_STATE", "NO_ACTIVE_RUN", "RUN_CONFLICT", "EPOCH_STALE", "RUN_NOT_FOUND", "NO_NODE_TARGET":
                return "The task phase or run changed. Refresh the task and choose an available action."
            case "GOAL_VERSION_CONFLICT":
                return "The parent goal version is no longer current. Refresh the task and review the current goal before revising."
            case "CONTROL_IN_PROGRESS":
                return "A control command is already in flight. Wait for the node receipt and refresh before sending another control."
            case "CONTROL_NOT_RETRYABLE":
                return "The latest control command is not in a degraded terminal state; retry is unavailable. Refresh the task."
            case "STEER_IN_PROGRESS":
                return "A steer command is already in flight for this run. Wait for its terminal receipt and refresh before sending another steer."
            case "FORBIDDEN":
                return "Your identity or project claims are not authorized for this action."
            case "NODE_FORBIDDEN":
                return "This is a user-only action; node tokens and node headers are not accepted. Use a user session and retry."
            case "TARGET_NODE_UNAVAILABLE":
                return "Choose an online target node in the same project or same-node takeover. The coordinator rejected the target as unknown, foreign or offline; refresh the project nodes and retry."
            case "UNAUTHENTICATED":
                return "Sign in through the web login, or check the app identity mode and X-Actor configuration."
            case "INVALID_PROJECT_CLAIMS":
                return "The edge injected invalid project claims. Check the OIDC group-to-project mapping."
            case "COORDINATOR_UNAVAILABLE":
                return "The web proxy could not reach the coordinator. Check the coordinator service and retry."
            default:
                break
            }
        }
        switch kind {
        case .unauthenticated, .unexpectedRedirect:
            return "Sign in through the web login again, or check that the app identity mode matches the web/edge identity mode."
        case .forbidden:
            return "Your identity or project claims are not authorized for this action."
        case .conflict, .preconditionFailed, .gone:
            return "Refresh the task; the server state changed since it was loaded."
        case .transport, .timeout, .server:
            return "Check connectivity to the web client/edge and retry. Auto-refresh will retry while the screen is open."
        case .cancelled:
            return nil
        case .configuration, .invalidRequest, .badRequest, .notFound, .unsupported, .invalidResponse:
            return nil
        }
    }

    public var isUnauthenticated: Bool {
        kind == .unauthenticated || kind == .unexpectedRedirect
    }

    public var isStaleConflict: Bool {
        kind == .conflict || kind == .preconditionFailed || kind == .gone
    }

    public var isRetryable: Bool {
        kind == .transport || kind == .timeout || kind == .server
    }

    // MARK: - Mapping

    /// Map an HTTP response (or transport failure) into a `ClientError`.
    public static func mapHTTP(
        status: Int,
        data: Data,
        contentType: String?,
        identityMode: IdentityMode
    ) -> ClientError {
        let payload = try? JSONDecoder().decode(APIErrorPayload.self, from: data)
        let code = payload?.code?.trimmingCharacters(in: .whitespacesAndNewlines)
        let rawMessage = payload?.message?.trimmingCharacters(in: .whitespacesAndNewlines)
        let serverMessage = rawMessage.flatMap { $0.isEmpty ? nil : String($0.prefix(240)) }

        if (300...399).contains(status) {
            if identityMode == .trusted {
                return ClientError(
                    kind: .unauthenticated,
                    status: status,
                    code: code,
                    message: "The edge redirected the request to sign in. Sign in through the web login again."
                )
            }
            return ClientError(
                kind: .unexpectedRedirect,
                status: status,
                code: code,
                message: "Unexpected HTTP \(status) redirect. Check the base URL and that the web client is running with identity mode dev."
            )
        }

        if isHTMLResponse(data: data, contentType: contentType) {
            if identityMode == .trusted {
                return ClientError(
                    kind: .unauthenticated,
                    status: status,
                    code: code,
                    message: "The edge returned a sign-in page instead of JSON. Sign in through the web login again."
                )
            }
            return ClientError(
                kind: .invalidResponse,
                status: status,
                code: code,
                message: "The web endpoint returned an HTML page instead of JSON. Check the base URL."
            )
        }

        func make(_ kind: Kind, _ defaultMessage: String) -> ClientError {
            ClientError(
                kind: kind,
                status: status,
                code: code,
                message: serverMessage ?? defaultMessage
            )
        }

        switch status {
        case 400:
            return make(.badRequest, "The request was rejected as invalid.")
        case 401:
            return make(.unauthenticated, "Authentication is required.")
        case 403:
            return make(.forbidden, "The request is not authorized.")
        case 404:
            return make(.notFound, "The requested resource was not found.")
        case 409:
            return make(.conflict, "The request conflicts with the current task state.")
        case 410:
            return make(.gone, "The resource is no longer available (for example an expired approval).")
        case 412:
            return make(.preconditionFailed, "The request precondition failed (stale revision or binding).")
        case 422:
            return make(.unsupported, "The requested operation is not supported in the current state.")
        case 500..<600:
            return make(.server, "The server returned HTTP \(status).")
        default:
            return make(.badRequest, "The server returned HTTP \(status).")
        }
    }

    public static func mapURLError(_ error: URLError) -> ClientError {
        switch error.code {
        case .cancelled:
            return ClientError(kind: .cancelled, message: "Request cancelled.")
        case .timedOut:
            return ClientError(kind: .timeout, message: "The request timed out.")
        case .cannotConnectToHost:
            return ClientError(kind: .transport, message: "Could not connect to the web client or edge. Is it running and reachable?")
        case .cannotFindHost, .dnsLookupFailed:
            return ClientError(kind: .transport, message: "The host could not be resolved.")
        case .notConnectedToInternet:
            return ClientError(kind: .transport, message: "No network connection is available.")
        case .networkConnectionLost:
            return ClientError(kind: .transport, message: "The network connection was lost.")
        case .secureConnectionFailed, .serverCertificateUntrusted, .serverCertificateHasBadDate, .serverCertificateNotYetValid, .serverCertificateHasUnknownRoot:
            return ClientError(kind: .transport, message: "The TLS connection to the edge could not be established.")
        default:
            return ClientError(
                kind: .transport,
                message: "Network error (\(error.code.rawValue)): \(error.localizedDescription)"
            )
        }
    }

    static func isHTMLResponse(data: Data, contentType: String?) -> Bool {
        if let contentType, contentType.lowercased().contains("text/html") {
            return true
        }
        let prefix = data.prefix(64)
        guard let text = String(data: prefix, encoding: .utf8) else { return false }
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return trimmed.hasPrefix("<!doctype html") || trimmed.hasPrefix("<html") || trimmed.hasPrefix("<")
    }
}
