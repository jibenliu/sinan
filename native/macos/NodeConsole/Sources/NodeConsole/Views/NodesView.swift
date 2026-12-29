import NodeConsoleCore
import SwiftUI

struct NodesView: View {
    @ObservedObject var model: ConsoleModel

    var body: some View {
        SectionCard {
            HStack(spacing: 8) {
                CardHeader(title: "Project Node Directory", systemImage: "server.rack")
                if let projectID = model.status.expectation?.projectID {
                    Badge(text: "GET /v1/projects/\(projectID)/nodes", color: .blue)
                }
                if let registration = model.status.projectRegistration {
                    Badge(
                        text: projectBadgeText(registration),
                        color: projectBadgeColor(registration)
                    )
                } else if model.status.isHostManaged {
                    Badge(text: "Host-bound node", color: .orange)
                }
                Spacer()
                if case .loaded(let nodes, let latency) = model.status.directory {
                    Text("\(nodes.count) node(s) · \(Int(latency.rounded())) ms")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }

            switch model.status.directory {
            case .unknown:
                emptyState(
                    title: "Waiting for the first probe",
                    detail: "The console polls the coordinator health and project node directory every \(max(1, model.configuration.pollSeconds))s."
                )
            case .unavailable(let failure):
                NoticeBanner(text: "Node directory probe failed: \(failure.message)", isError: true)
            case .loaded(let nodes, _):
                if nodes.isEmpty {
                    if let project = model.status.hostManagedProject {
                        if project.isRemoved {
                            emptyState(
                                title: "No nodes in removed Host project \(project.projectID)",
                                detail: "This project was removed from its Host and its id is a retired tombstone. Node Console is a legacy single-runner supervisor and will not start a runner here; register and manage projects through the Web console or the Host CLI (`python -m node.host project add`)."
                            )
                        } else {
                            emptyState(
                                title: "No nodes in Host-managed project \(project.projectID) yet",
                                detail: "This project is served by a Host worker, not by the legacy Node Console runner. Start or keep the Host worker running (`uv run python -m node.host run`) and manage the project in the Web console; Node Console will not start a runner here."
                            )
                        }
                    } else {
                        emptyState(
                            title: "No nodes registered in project \(model.status.expectation?.projectID ?? model.configuration.projectID) yet",
                            detail: "Start the node runner. It self-registers with its project, harness and capability on the next heartbeat."
                        )
                    }
                } else {
                    ScrollView {
                        VStack(spacing: 6) {
                            ForEach(nodes) { node in
                                NodeRowView(
                                    node: node,
                                    isExpected: node.nodeID == model.status.expectation?.nodeID,
                                    expectedHarness: model.status.expectation?.harness
                                )
                            }
                        }
                        .padding(.vertical, 2)
                    }
                    .frame(maxHeight: 168)
                }
            }

            if model.status.registration.state == .registered,
               !model.status.registration.issues.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    ForEach(Array(model.status.registration.issues.enumerated()), id: \.offset) { _, issue in
                        HStack(alignment: .firstTextBaseline, spacing: 6) {
                            Image(systemName: "exclamationmark.triangle.fill")
                                .font(.caption2)
                                .foregroundStyle(.orange)
                            Text(issue)
                                .font(.caption)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                }
            }
        }
    }

    private func projectBadgeText(_ registration: NodeProjectRegistration) -> String {
        if registration.registered { return "Host-managed project" }
        if registration.removed { return "Removed Host project" }
        return "Legacy project"
    }

    private func projectBadgeColor(_ registration: NodeProjectRegistration) -> Color {
        if registration.registered || registration.removed { return .orange }
        return .secondary
    }

    private func emptyState(title: String, detail: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.callout)
            Text(detail)
                .font(.caption)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.vertical, 6)
    }
}

private struct NodeRowView: View {
    let node: DirectoryNode
    let isExpected: Bool
    let expectedHarness: Harness?

    var body: some View {
        HStack(alignment: .center, spacing: 10) {
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Image(systemName: isExpected ? "desktopcomputer" : "server.rack")
                        .font(.caption)
                        .foregroundStyle(isExpected ? Color.accentColor : Color.secondary)
                    Text(node.nodeID)
                        .font(.callout.weight(.semibold))
                    if isExpected {
                        Badge(text: "configured", color: .accentColor)
                    }
                    if node.host != nil {
                        Badge(text: "Host worker", color: .orange)
                    }
                }
                Text("capability \(node.capabilityRef.isEmpty ? "—" : node.capabilityRef)")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                if let host = node.host, let summary = Self.hostSummary(host) {
                    Text(summary)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .help(summary)
                }
            }
            .frame(minWidth: 120, alignment: .leading)

            VStack(alignment: .leading, spacing: 2) {
                Text("harness")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                if let harness = node.reportedHarness {
                    let mismatch = expectedHarness.map { $0.rawValue != harness.lowercased() } ?? false
                    Badge(text: harness, color: mismatch ? .orange : .green)
                } else {
                    Badge(text: "not reported", color: .gray)
                }
            }
            .frame(width: 96, alignment: .leading)

            VStack(alignment: .leading, spacing: 2) {
                Text("actions")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                Text(node.availableActions.isEmpty ? "—" : node.availableActions.joined(separator: ", "))
                    .font(.caption)
                    .lineLimit(1)
                    .help(node.availableActions.joined(separator: ", "))
            }
            .frame(minWidth: 90, alignment: .leading)

            VStack(alignment: .leading, spacing: 2) {
                Text("last heartbeat")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                Text(Self.relativeLastSeen(node.lastSeen))
                    .font(.caption)
                    .help("UTC timestamp: \(node.lastSeen)")
            }
            .frame(minWidth: 94, alignment: .leading)

            Spacer(minLength: 0)
        }
        .padding(.horizontal, 9)
        .padding(.vertical, 7)
        .background(
            RoundedRectangle(cornerRadius: 7, style: .continuous)
                .fill(isExpected ? Color.accentColor.opacity(0.08) : Color(nsColor: .textBackgroundColor).opacity(0.45))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 7, style: .continuous)
                .strokeBorder(isExpected ? Color.accentColor.opacity(0.35) : Color(nsColor: .separatorColor).opacity(0.4), lineWidth: 1)
        )
    }

    static func relativeLastSeen(_ raw: String) -> String {
        guard let date = TimestampParser.parse(raw) else {
            return "invalid timestamp"
        }
        let age = Date().timeIntervalSince(date)
        if age < 2 {
            return "just now"
        }
        if age < 60 {
            return "\(Int(age))s ago"
        }
        if age < 3600 {
            return "\(Int(age / 60))m ago"
        }
        return "\(Int(age / 3600))h ago"
    }

    /// Bounded Host binding summary shown under a node row; never includes a
    /// local filesystem path.
    static func hostSummary(_ host: NodeHostMetadata) -> String? {
        var parts: [String] = []
        let label = host.hostLabel?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let id = host.hostId?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        if !label.isEmpty, !id.isEmpty, label != id {
            parts.append("Host \"\(label)\" (\(id))")
        } else if !label.isEmpty {
            parts.append("Host \"\(label)\"")
        } else if !id.isEmpty {
            parts.append("Host \(id)")
        }
        if let source = host.sourceLabel?.trimmingCharacters(in: .whitespacesAndNewlines), !source.isEmpty {
            parts.append("project \"\(source)\"")
        }
        if let kind = host.kind?.trimmingCharacters(in: .whitespacesAndNewlines), !kind.isEmpty {
            parts.append(kind)
        }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }
}
