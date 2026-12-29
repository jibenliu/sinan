import Foundation

/// Pure display helpers for the accessible project registry (PR1).
///
/// The coordinator guarantees bounded metadata and never returns Host-local
/// paths; these helpers still sanitize/bound text defensively before it is
/// rendered by SwiftUI (`Text` is plain text, never HTML). Legacy projects
/// (`registered == false`) have empty host labels and unknown worker state, so
/// their metadata is rendered as `—` / `worker —` instead of invented values.
public extension ProjectSummary {
    /// Human-readable name with the `projectId` fallback, bounded and
    /// control-character safe.
    var resolvedDisplayName: String {
        let cleaned = SafeDisplayText.sanitize(displayName, maxCharacters: 120)
            .text
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return cleaned.isEmpty ? boundedProjectID : cleaned
    }

    /// Project kind label (`Git repository`, `Folder`, `Unknown`).
    var kindLabel: String { kindValue.displayName }

    /// Registration state; legacy node projects stay usable but are marked.
    var registrationLabel: String {
        registered ? "Registered" : "Legacy (unregistered)"
    }

    /// Host label or `—` when the project has no Host registration.
    var hostDisplayLabel: String {
        let cleaned = SafeDisplayText.sanitize(hostLabel, maxCharacters: 80)
            .text
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return cleaned.isEmpty ? "—" : cleaned
    }

    /// Bounded leaf source label or `—` when absent.
    var sourceDisplayLabel: String {
        let cleaned = SafeDisplayText.sanitize(sourceLabel, maxCharacters: 80)
            .text
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return cleaned.isEmpty ? "—" : cleaned
    }

    /// Worker node status: online/offline when reported, `worker —` for legacy
    /// or unknown payloads (`workerOnline == nil`).
    var workerStatusLabel: String {
        switch workerOnline {
        case .some(true): return "worker online"
        case .some(false): return "worker offline"
        case .none: return "worker —"
        }
    }

    /// Online/total node summary, clamped to non-negative counts.
    var nodeSummaryLabel: String {
        let online = max(0, onlineNodeCount)
        let total = max(0, nodeCount)
        return "\(online)/\(total) nodes online"
    }

    /// One-line metadata shown under the project name in the Settings and
    /// create-task pickers: `projectId · kind · source · host … · registered ·
    /// worker … · nodes …`.
    var pickerDetailText: String {
        var parts: [String] = [boundedProjectID, kindLabel]
        if sourceDisplayLabel != "—" {
            parts.append(sourceDisplayLabel)
        }
        parts.append("host \(hostDisplayLabel)")
        parts.append(registrationLabel)
        parts.append(workerStatusLabel)
        parts.append(nodeSummaryLabel)
        return parts.joined(separator: " · ")
    }

    /// Accessibility label for project selection controls.
    var selectionAccessibilityLabel: String {
        "Select project \(resolvedDisplayName), \(pickerDetailText)"
    }

    private var boundedProjectID: String {
        SafeDisplayText.sanitize(projectId, maxCharacters: 128)
            .text
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }
}
