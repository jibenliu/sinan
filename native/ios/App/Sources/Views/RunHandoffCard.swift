import NodeClientCore
import SwiftUI

/// Read-only advisory card for a Q1 `latestHandoff` run handoff summary.
///
/// Prior-run context only: refs, digests, counts, states and choices are
/// rendered; raw workspace contents, prompts, manifests, assertion values,
/// boundFacts and tokens are never present. The card hides when no handoff is
/// present (`latestHandoff` absent/null), warns on malformed whole payloads,
/// and bounds every list/field in `RunHandoffParser`.
struct RunHandoffCard: View {
    let task: TaskDetail

    private var state: RunHandoffState {
        RunHandoffParser.state(for: task)
    }

    var body: some View {
        switch state {
        case .missing:
            EmptyView()
        case .malformed(let reason):
            malformedCard(reason: reason)
        case .available(let handoff):
            availableCard(handoff)
        }
    }

    // MARK: - Malformed

    private func malformedCard(reason: String) -> some View {
        Card {
            header
            NoticeBanner(
                text: "Run handoff unavailable: malformed handoff data (\(reason)). No handoff fields are shown; task controls are unaffected.",
                tone: .warning
            )
            advisoryNote
        }
    }

    // MARK: - Available

    private func availableCard(_ h: RunHandoffSummary) -> some View {
        Card {
            header
            badges(h)
            advisoryNote

            if !h.warnings.isEmpty {
                warningsBlock(h)
            }

            summaryRows(h)

            if h.hasBundle {
                bundleSection(h)
            } else {
                Text("No prior bundle recorded.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            assertionsSection(h)
            approvalsSection(h)
            manifestsSection(h)
            instructionsSection(h)
            effectsSection(h)
        }
    }

    private var header: some View {
        HStack(spacing: 6) {
            SectionTitle(title: "Run handoff (prior-run context)", systemImage: "arrow.triangle.branch")
            Spacer(minLength: 4)
            ToneBadge(text: "advisory", tone: .info)
        }
    }

    private var advisoryNote: some View {
        HStack(alignment: .top, spacing: 6) {
            Image(systemName: "info.circle")
                .foregroundStyle(.secondary)
            Text(RunHandoffParser.advisoryNote)
                .font(.caption2)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(Color.appBackground.opacity(0.7))
        )
    }

    @ViewBuilder
    private func badges(_ h: RunHandoffSummary) -> some View {
        HStack(spacing: 5) {
            ToneBadge(text: h.runTransitionBadge, tone: .info)
            if h.displayTruncated {
                ToneBadge(text: "truncated", tone: .pending)
            }
            ToneBadge(text: "approvals: \(h.priorApprovalCount)", tone: .neutral)
            ToneBadge(text: "manifests: \(h.priorManifestCount)", tone: .neutral)
            if !h.unresolvedEffects.isEmpty {
                ToneBadge(text: "unresolved: \(h.unresolvedEffects.count)", tone: .pending)
            }
            if !h.warnings.isEmpty {
                ToneBadge(text: "notices: \(h.warnings.count)", tone: .warning)
            }
        }
        .fixedSize(horizontal: false, vertical: true)
    }

    private func warningsBlock(_ h: RunHandoffSummary) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Handoff notices")
                .font(.caption.weight(.semibold))
                .foregroundStyle(.orange)
            ForEach(Array(h.warnings.enumerated()), id: \.offset) { _, warning in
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

    @ViewBuilder
    private func summaryRows(_ h: RunHandoffSummary) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            InfoRow(label: "handoffId", value: h.handoffID, monospaced: true)
            InfoRow(label: "fromRunId", value: h.fromRunID, monospaced: true)
            InfoRow(label: "fromEpoch", value: h.fromEpoch, monospaced: true)
            InfoRow(label: "fromGoalVersion", value: h.fromGoalVersion, monospaced: true)
            InfoRow(label: "toRunId", value: h.toRunID, monospaced: true)
            InfoRow(label: "toEpoch", value: h.toEpoch, monospaced: true)
            InfoRow(label: "toGoalVersion", value: h.toGoalVersion, monospaced: true)
            InfoRow(label: "priorWorkspaceRev", value: h.priorWorkspaceRev, monospaced: true)
            InfoRow(label: "priorBundleEligible", value: h.priorBundleEligible, monospaced: true)
            InfoRow(label: "priorApprovalCount", value: String(h.priorApprovalCount))
            InfoRow(label: "priorManifestCount", value: String(h.priorManifestCount))
            InfoRow(label: "unresolvedEffects", value: String(h.unresolvedEffects.count))
            InfoRow(label: "handoffDigest", value: h.handoffDigest, monospaced: true)
            InfoRow(label: "createdAt", value: h.createdAt, monospaced: true)
            InfoRow(label: "truncated", value: h.displayTruncated ? "true" : "false")
        }
    }

    @ViewBuilder
    private func bundleSection(_ h: RunHandoffSummary) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Prior bundle & workspace")
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            InfoRow(label: "priorBundleId", value: h.priorBundleID, monospaced: true)
            InfoRow(label: "priorBundleRef", value: h.priorBundleRef, monospaced: true)
            InfoRow(label: "priorArtifactRef", value: h.priorArtifactRef, monospaced: true)
            InfoRow(label: "priorBundleDigest", value: h.priorBundleDigest, monospaced: true)
            InfoRow(label: "priorWorkspaceRev", value: h.priorWorkspaceRev, monospaced: true)
        }
    }

    @ViewBuilder
    private func assertionsSection(_ h: RunHandoffSummary) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Prior assertions")
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            Text(h.assertions.summaryText)
                .font(.callout)
                .textSelection(.enabled)
            if h.assertions.missingAssertionIDs.isEmpty {
                Text("No missing assertion ids recorded.")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            } else {
                Text("Missing assertion ids (\(h.assertions.missingAssertionIDs.count))")
                    .font(.caption.weight(.medium))
                    .foregroundStyle(.secondary)
                ForEach(Array(h.assertions.missingAssertionIDs.enumerated()), id: \.offset) { _, id in
                    Text(id)
                        .font(.system(.caption2, design: .monospaced))
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if h.assertions.missing > h.assertions.missingAssertionIDs.count {
                    Text("Showing \(h.assertions.missingAssertionIDs.count) of \(h.assertions.missing) missing assertion ids.")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
            }
        }
    }

    @ViewBuilder
    private func approvalsSection(_ h: RunHandoffSummary) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            Text("Prior approvals (\(h.priorApprovalCount))")
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            if h.priorApprovals.isEmpty {
                Text("No prior approvals recorded.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            } else {
                ForEach(h.priorApprovals) { approval in
                    VStack(alignment: .leading, spacing: 2) {
                        Text(approval.headline)
                            .font(.caption.weight(.medium))
                            .fixedSize(horizontal: false, vertical: true)
                        Text(approval.detailLine)
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                        Text("created \(approval.createdAt) · updated \(approval.updatedAt)")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .fill(Color.appBackground.opacity(0.65))
                    )
                }
                if h.priorApprovalCount > h.priorApprovals.count {
                    Text("Showing \(h.priorApprovals.count) of \(h.priorApprovalCount) prior approvals (bounded display).")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
            }
        }
    }

    @ViewBuilder
    private func manifestsSection(_ h: RunHandoffSummary) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Prior context manifests (\(h.priorManifestCount))")
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            if h.priorManifestDigests.isEmpty {
                Text(h.priorManifestCount == 0 ? "No prior manifests recorded." : "No manifest digests available; count \(h.priorManifestCount).")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            } else {
                ForEach(Array(h.priorManifestDigests.enumerated()), id: \.offset) { _, digest in
                    Text(digest)
                        .font(.system(.caption2, design: .monospaced))
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if h.priorManifestCount > h.priorManifestDigests.count {
                    Text("Showing \(h.priorManifestDigests.count) of \(h.priorManifestCount) prior manifest digests (bounded display).")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
                if h.priorManifestsNodeTruncated {
                    Text("The prior manifest list was marked truncated by the coordinator.")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
            }
        }
    }

    @ViewBuilder
    private func instructionsSection(_ h: RunHandoffSummary) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Instruction refs")
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            InfoRow(label: "prior", value: h.instructionRefsPrior, monospaced: true)
            InfoRow(label: "new", value: h.instructionRefsNew, monospaced: true)
        }
    }

    @ViewBuilder
    private func effectsSection(_ h: RunHandoffSummary) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Unresolved effects (\(h.unresolvedEffects.count))")
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            if h.unresolvedEffects.isEmpty {
                Text("No unresolved effects recorded.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            } else {
                ForEach(Array(h.unresolvedEffects.enumerated()), id: \.offset) { _, effect in
                    Text(effect)
                        .font(.system(.caption2, design: .monospaced))
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
    }
}
