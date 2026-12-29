import NodeClientCore
import SwiftUI

/// Q6 context-manifest audit summary section. Shows only summary metadata
/// (goal version, run/command references, P0/manifest digests, token estimate,
/// renderer, counts, timestamps); raw manifest evidence contents and any
/// credentials/tokens are never displayed.
struct ContextAuditSection: View {
    @ObservedObject var model: AppModel
    let taskID: String

    var body: some View {
        Card {
            HStack(spacing: 8) {
                SectionTitle(title: "Context & audit (Q6)", systemImage: "doc.text.magnifyingglass")
                Spacer()
                Button {
                    Task { await model.refreshContextManifests(taskID: taskID) }
                } label: {
                    Label("Refresh", systemImage: "arrow.clockwise")
                        .font(.caption)
                }
                .disabled(model.isLoadingContextManifests || model.contextManifestsTaskID != taskID)
                .accessibilityLabel("Refresh context audit summaries")
            }

            if model.contextManifestsTaskID != taskID
                || (model.isLoadingContextManifests && model.contextManifests.isEmpty) {
                HStack(spacing: 8) {
                    ProgressView()
                        .controlSize(.small)
                    Text("Loading context-manifest audit summaries…")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            } else {
                if let error = model.contextManifestsError {
                    NoticeBanner(text: error, tone: model.contextManifests.isEmpty ? .error : .warning)
                    if model.contextManifests.isEmpty {
                        Button {
                            Task { await model.refreshContextManifests(taskID: taskID) }
                        } label: {
                            Label("Retry context audit", systemImage: "arrow.clockwise")
                        }
                        .font(.caption)
                    }
                }

                if model.contextManifests.isEmpty {
                    if model.contextManifestsError == nil && !model.isLoadingContextManifests {
                        Text("No ContextManifest audit records for this task yet. The node uploads one manifest per model step; summaries appear here after the first step.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                } else {
                    HStack(spacing: 6) {
                        Text("\(model.contextManifests.count) manifest record\(model.contextManifests.count == 1 ? "" : "s") · newest first")
                            .font(.caption.weight(.medium))
                            .foregroundStyle(.secondary)
                        Spacer()
                        if let updated = model.contextManifestsUpdatedAt {
                            Text("updated \(ViewFormatting.time(updated))")
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                        }
                    }
                    VStack(alignment: .leading, spacing: 10) {
                        ForEach(model.contextManifests) { summary in
                            ContextManifestRow(summary: summary)
                        }
                    }
                    if model.contextManifestsHasMore {
                        Text("Audit display capped at \(model.contextManifests.count) records (50 pages × 100); more records exist beyond the fetched pages. Use the web client or a run filter for the complete audit trail.")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }

            Text("Summaries only: goal version, run/command references, P0 and manifest digests, token estimate, renderer, counts and timestamps. Raw manifest evidence contents, cookies and tokens are not displayed. Q6 authorization follows task read access; in trusted deployments the web/edge allowlist must expose GET /api/v1/tasks/{taskId}/context-manifests.")
                .font(.caption2)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}

private struct ContextManifestRow: View {
    let summary: ContextManifestSummary

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                ToneBadge(text: "goal v\(summary.goalVersion)", tone: .info)
                if let token = summary.tokenEstimate {
                    ToneBadge(text: token, tone: .neutral)
                }
                Spacer(minLength: 4)
            }
            InfoRow(label: "Manifest id", value: summary.manifestId, monospaced: true)
            InfoRow(label: "Run", value: summary.runId.isEmpty ? "—" : summary.runId, monospaced: true)
            if let commandId = summary.commandId, !commandId.isEmpty {
                InfoRow(label: "Command", value: commandId, monospaced: true)
            }
            InfoRow(label: "Plan ref", value: summary.planRef.isEmpty ? "—" : summary.planRef)
            if let renderer = summary.renderer {
                InfoRow(label: "Renderer", value: renderer)
            }
            InfoRow(label: "P0 digest", value: summary.p0Digest.isEmpty ? "—" : summary.p0Digest, monospaced: true)
            InfoRow(label: "Manifest digest", value: summary.manifestDigest.isEmpty ? "—" : summary.manifestDigest, monospaced: true)
            InfoRow(label: "Token estimate", value: summary.tokenEstimate ?? "not reported")
            InfoRow(label: "Counts", value: summary.countsText)
            InfoRow(label: "Recorded", value: summary.createdAt.isEmpty ? "—" : summary.createdAt, monospaced: true)
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(Color.appBackground.opacity(0.7))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(Color.appSeparator.opacity(0.35), lineWidth: 1)
        )
    }
}
