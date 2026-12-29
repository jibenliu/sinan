import NodeClientCore
import SwiftUI

/// Read-only advisory workspace preview for an approval
/// (`boundFacts.preview`, A1/A2).
///
/// The preview never affects approval choices, executability or A4; it is
/// rendered from bounded parser output using plain SwiftUI `Text` (no markup
/// interpretation), with explicit missing/malformed notices and bounded files
/// and diff excerpts.
struct ApprovalPreviewSection: View {
    let approval: Approval
    let showMissingState: Bool

    private var state: ApprovalPreviewState {
        ApprovalPreviewParser.state(for: approval)
    }

    var body: some View {
        Group {
            switch state {
            case .missing:
                if showMissingState {
                    section {
                        Text(ApprovalPreviewParser.missingMessage)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                        advisoryNote
                    }
                }
            case .malformed(let reason):
                section {
                    NoticeBanner(
                        text: ApprovalPreviewParser.malformedMessage(reason: reason),
                        tone: .warning
                    )
                    advisoryNote
                }
            case .available(let preview):
                section {
                    availableContent(preview)
                }
            }
        }
    }

    // MARK: - Container

    private func section<Content: View>(@ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                Image(systemName: "doc.text.magnifyingglass")
                    .foregroundStyle(.secondary)
                Text("Workspace preview")
                    .font(.callout.weight(.semibold))
                Spacer(minLength: 4)
                Text("advisory")
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(.secondary)
            }
            content()
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(Color.appBackground.opacity(0.75))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(Color.appSeparator.opacity(0.4), lineWidth: 1)
        )
    }

    private var advisoryNote: some View {
        Text(ApprovalPreviewParser.advisoryNote)
            .font(.caption2)
            .foregroundStyle(.secondary)
            .fixedSize(horizontal: false, vertical: true)
    }

    // MARK: - Available preview

    @ViewBuilder
    private func availableContent(_ preview: WorkspacePreview) -> some View {
        badgeRow(preview)

        VStack(alignment: .leading, spacing: 4) {
            InfoRow(label: "Workspace rev", value: preview.workspaceRev.isEmpty ? "—" : preview.workspaceRev, monospaced: true)
            InfoRow(label: "Preview digest", value: preview.previewDigest ?? "—", monospaced: true)
            if let baseline = preview.baselineDigest {
                InfoRow(label: "Baseline digest", value: baseline, monospaced: true)
            }
            InfoRow(label: "Generated at", value: preview.generatedAt.isEmpty ? "—" : preview.generatedAt, monospaced: true)
            InfoRow(label: "Files", value: preview.fileCountText)
            InfoRow(label: "Additions / deletions", value: "+\(preview.additions) / -\(preview.deletions)")
            InfoRow(label: "Truncated", value: preview.displayTruncated ? "true" : "false")
            InfoRow(label: "Redactions", value: preview.redactionsText)
            if !preview.schemaVersion.isEmpty {
                InfoRow(label: "Schema", value: "v\(preview.schemaVersion)")
            }
        }

        if !preview.warnings.isEmpty {
            VStack(alignment: .leading, spacing: 4) {
                Text("Preview notices")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.orange)
                ForEach(Array(preview.warnings.enumerated()), id: \.offset) { _, warning in
                    Text("• \(warning)")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .padding(8)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .fill(Color.orange.opacity(0.08))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .strokeBorder(Color.orange.opacity(0.25), lineWidth: 1)
            )
        }

        if preview.files.isEmpty {
            Text("No file entries were provided in the workspace preview.")
                .font(.caption)
                .foregroundStyle(.secondary)
        } else {
            VStack(alignment: .leading, spacing: 8) {
                ForEach(Array(preview.files.enumerated()), id: \.offset) { _, file in
                    ApprovalPreviewFileRow(file: file)
                }
            }
        }

        advisoryNote
    }

    @ViewBuilder
    private func badgeRow(_ preview: WorkspacePreview) -> some View {
        HStack(spacing: 6) {
            if !preview.schemaVersion.isEmpty {
                ToneBadge(text: "schema v\(preview.schemaVersion)", tone: .neutral)
            }
            if preview.displayTruncated {
                ToneBadge(text: "truncated", tone: .pending)
            }
            if preview.redactions > 0 {
                ToneBadge(text: "redactions: \(preview.redactions)", tone: .pending)
            }
            if preview.hasWarningFiles {
                ToneBadge(text: "\(preview.protectedFileCount + preview.outsideAllowFileCount) warning file(s)", tone: .warning)
            }
        }
        .fixedSize(horizontal: false, vertical: true)
    }
}

private struct ApprovalPreviewFileRow: View {
    let file: WorkspacePreviewFile

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(alignment: .top, spacing: 6) {
                Text(file.path)
                    .font(.system(.caption, design: .monospaced))
                    .textSelection(.enabled)
                    .lineLimit(4)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 4)
                ToneBadge(text: file.status, tone: statusTone)
            }
            HStack(spacing: 5) {
                ToneBadge(text: "+\(file.additions)", tone: .success)
                ToneBadge(text: "-\(file.deletions)", tone: .error)
                if file.binary {
                    ToneBadge(text: "binary", tone: .neutral)
                }
                if file.protected {
                    ToneBadge(text: "protected", tone: .warning)
                }
                if file.outsideAllow {
                    ToneBadge(text: "outsideAllow", tone: .warning)
                }
                if file.displayTruncated {
                    ToneBadge(text: "truncated", tone: .pending)
                }
            }
            .fixedSize(horizontal: false, vertical: true)

            diffContent
        }
        .padding(9)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 9, style: .continuous)
                .fill((file.protected || file.outsideAllow) ? Color.orange.opacity(0.06) : Color.appCardBackground)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 9, style: .continuous)
                .strokeBorder(
                    (file.protected || file.outsideAllow) ? Color.orange.opacity(0.4) : Color.appSeparator.opacity(0.35),
                    lineWidth: 1
                )
        )
    }

    @ViewBuilder
    private var diffContent: some View {
        if file.binary {
            Text("Binary file — no diff excerpt displayed.")
                .font(.caption2)
                .foregroundStyle(.secondary)
        } else if !file.hasDisplayableDiff {
            Text(diffUnavailableText)
                .font(.caption2)
                .foregroundStyle(.secondary)
        } else {
            DisclosureGroup(
                "Diff excerpt (+\(file.additions) / -\(file.deletions))\(file.diffTruncated ? " · bounded" : "")"
            ) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(file.diffText)
                        .font(.system(.caption2, design: .monospaced))
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(8)
                        .background(
                            RoundedRectangle(cornerRadius: 8, style: .continuous)
                                .fill(Color.appBackground.opacity(0.85))
                        )
                    if file.diffTruncated {
                        Text("Diff excerpt truncated for display at \(ApprovalPreviewParser.maxDiffLines) lines / \(ApprovalPreviewParser.maxDiffChars) characters.")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    } else if file.nodeTruncated {
                        Text("The node marked this diff excerpt as truncated.")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                    }
                }
            }
            .font(.caption.weight(.medium))
            .foregroundStyle(.secondary)
        }
    }

    private var diffUnavailableText: String {
        if file.diffOmittedForBudget {
            return "Diff excerpt omitted: preview display budget reached."
        }
        if file.nodeTruncated {
            return "No diff excerpt available (truncated by the node)."
        }
        return "No diff excerpt available for this file."
    }

    private var statusTone: PresentationTone {
        switch file.status {
        case "ADDED": return .success
        case "DELETED": return .error
        case "MODIFIED": return .pending
        case "RENAMED": return .info
        default: return .neutral
        }
    }
}
