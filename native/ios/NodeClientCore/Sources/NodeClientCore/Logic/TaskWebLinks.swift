import Foundation

/// Web console task tabs accepted by the `?tab=` query parameter.
public enum TaskWebTab: String, CaseIterable, Sendable {
    case overview
    case approvals
    case evidence
    case goal
}

/// Builds outbound web deep links for one task on the configured web/edge
/// origin: `<base origin>/?project=<projectId>&task=<taskId>&tab=<tab>`.
///
/// The web console remains authoritative for views that are still web-only
/// (full Q9/Q10/Q13 evidence views, SOP, outputs/landing and the scenario-pack
/// wizard); the native client opens those views through this link rather than
/// re-implementing them.
///
/// `project`, `task` and `tab` values are percent-encoded with RFC 3986
/// unreserved characters only, so `URLSearchParams` and `URLComponents`
/// round-trip them exactly (notably `+` becomes `%2B` and is never decoded as
/// a space). The origin must be a validated http(s) origin (`BaseURL`); a base
/// URL with a path, query, fragment or credentials is rejected.
public enum TaskWebLinkBuilder {
    public static let defaultTab: TaskWebTab = .evidence

    /// Build a task deep link on a validated origin. Defaults to the Evidence
    /// & SOP tab (`tab=evidence`). Returns nil when the origin cannot be
    /// represented or `projectID`/`taskID` is empty or contains control
    /// characters.
    public static func taskURL(
        baseURL: BaseURL,
        projectID: String,
        taskID: String,
        tab: TaskWebTab = .evidence
    ) -> URL? {
        guard let cleanProject = cleanIdentifier(projectID),
              let cleanTask = cleanIdentifier(taskID),
              var components = URLComponents(url: baseURL.url, resolvingAgainstBaseURL: false)
        else {
            return nil
        }
        components.percentEncodedPath = "/"
        let pairs: [(String, String)] = [
            ("project", cleanProject),
            ("task", cleanTask),
            ("tab", tab.rawValue),
        ]
        components.percentEncodedQuery = pairs
            .map { "\($0.0)=\(encodeQueryValue($0.1))" }
            .joined(separator: "&")
        return components.url
    }

    /// Build a task deep link from a raw base URL string (parsed with the same
    /// http(s)-origin rules as Settings). Returns nil for invalid origins.
    public static func taskURL(
        baseURLString: String,
        projectID: String,
        taskID: String,
        tab: TaskWebTab = .evidence
    ) -> URL? {
        guard let baseURL = try? BaseURL.parse(baseURLString) else { return nil }
        return taskURL(baseURL: baseURL, projectID: projectID, taskID: taskID, tab: tab)
    }

    /// Convenience for the Evidence & SOP tab used by the task detail deep link.
    public static func evidenceURL(
        baseURL: BaseURL,
        projectID: String,
        taskID: String
    ) -> URL? {
        taskURL(baseURL: baseURL, projectID: projectID, taskID: taskID, tab: .evidence)
    }

    /// Percent-encode one query value using RFC 3986 unreserved characters only
    /// (`A-Z a-z 0-9 - . _ ~`), matching the path-segment encoding used for API
    /// identifiers.
    public static func encodeQueryValue(_ value: String) -> String {
        BaseURL.encodePathSegment(value)
    }

    private static func cleanIdentifier(_ value: String) -> String? {
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        guard !trimmed.unicodeScalars.contains(where: { $0.value < 0x20 || $0.value == 0x7F }) else {
            return nil
        }
        return trimmed
    }
}
