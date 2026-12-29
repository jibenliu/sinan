import NodeClientCore
import SwiftUI

struct ApprovalCardView: View {
    @ObservedObject var model: AppModel
    let approval: Approval
    let taskRev: String

    @State private var reason = ""
    @State private var pendingOption: ApprovalChoiceOption?

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            header
            // Advisory workspace preview (A1/A2 boundFacts.preview): bounded,
            // read-only, and never consulted by decision gating.
            ApprovalPreviewSection(approval: approval, showMissingState: approval.isPending)
            if approval.isPending {
                if approval.isExecutable {
                    choices
                    reasonField
                } else {
                    NoticeBanner(
                        text: "This pending approval is not executable right now (task phase, revision or expiry changed). Refresh the task or wait for the required phase.",
                        tone: .warning
                    )
                }
            } else {
                stateSummary
            }
            metadata
            if !facts.isEmpty {
                factsSection
            }
            if let evidence = approval.evidence {
                evidenceSection(evidence)
            }
        }
        .padding(12)
        .background(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(Color.appCardBackground)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder(
                    approval.isExecutable ? Color.orange.opacity(0.55) : Color.appSeparator.opacity(0.45),
                    lineWidth: approval.isExecutable ? 1.5 : 1
                )
        )
        .confirmationDialog(
            pendingOption?.confirmationTitle ?? "Confirm decision",
            isPresented: Binding(
                get: { pendingOption != nil },
                set: { presented in
                    if !presented { pendingOption = nil }
                }
            ),
            titleVisibility: .visible
        ) {
            if let option = pendingOption {
                Button(
                    option.label,
                    role: option.isDestructive ? .destructive : nil
                ) {
                    let selected = option
                    pendingOption = nil
                    Task {
                        await model.decide(approval: approval, choice: selected.choice, reason: reason)
                    }
                }
                Button("Cancel", role: .cancel) {
                    pendingOption = nil
                }
            }
        } message: {
            Text(pendingOption?.confirmationMessage ?? "")
        }
    }

    // MARK: - Header

    private var header: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .center, spacing: 8) {
                Image(systemName: approval.kind == "FINAL" ? "checkmark.seal" : "wrench.and.screwdriver")
                    .foregroundStyle(approval.isExecutable ? Color.orange : Color.secondary)
                Text("\(TaskPresentation.kindLabel(approval.kind)) approval")
                    .font(.callout.weight(.semibold))
                Spacer(minLength: 4)
                ToneBadge(
                    text: approval.isPending
                        ? (approval.isExecutable ? "PENDING · action needed" : "PENDING · not executable")
                        : TaskPresentation.approvalStateLabel(approval.state),
                    tone: approval.isPending
                        ? (approval.isExecutable ? .pending : .warning)
                        : TaskPresentation.approvalStateTone(approval.state)
                )
            }
            Text(approval.approvalId)
                .font(.system(.caption, design: .monospaced))
                .foregroundStyle(.secondary)
                .textSelection(.enabled)
            HStack(spacing: 8) {
                if let remaining = TaskPresentation.remainingSecondsText(approval.remainingSeconds) {
                    Text(remaining)
                        .font(.caption)
                        .foregroundStyle(approval.isPending && (approval.remainingSeconds ?? 0) < 120 ? Color.orange : Color.secondary)
                }
                if approval.executable == nil && approval.isPending {
                    Text("executable flag not reported")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
                Spacer(minLength: 0)
                Text("taskRev \(taskRev) · approvalRev \(approval.approvalRev)")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
        }
    }

    // MARK: - Choices

    private var choices: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Choose a decision")
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            ForEach(ApprovalPlanner.options(for: approval)) { option in
                Button {
                    pendingOption = option
                } label: {
                    HStack(alignment: .top, spacing: 8) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(option.label)
                                .font(.callout.weight(.semibold))
                                .foregroundStyle(option.isDestructive ? Color.red : Color.accentColor)
                            Text(option.detail)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .multilineTextAlignment(.leading)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        Spacer(minLength: 4)
                        if isInFlight(option) {
                            ProgressView()
                                .controlSize(.small)
                        } else if !option.isSupported {
                            Image(systemName: "nosign")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        } else {
                            Image(systemName: "chevron.right")
                                .font(.caption)
                                .foregroundStyle(.tertiary)
                        }
                    }
                    .padding(10)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .fill((option.isDestructive ? Color.red : Color.accentColor).opacity(0.08))
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .strokeBorder((option.isDestructive ? Color.red : Color.accentColor).opacity(0.25), lineWidth: 1)
                    )
                }
                .buttonStyle(.plain)
                .disabled(!option.isSupported || model.decisionInFlight != nil)
                .opacity(option.isSupported ? 1 : 0.55)
                .accessibilityLabel(option.label)
                .accessibilityHint(option.detail)
            }
            Text("Decisions are submitted with the loaded task/approval revisions and bound digest. If the server rejects them as stale, the task refreshes and nothing is changed locally; the server-confirmed phase is always shown.")
                .font(.caption2)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private var reasonField: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Decision reason (optional)")
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            TextField("Add context for the audit record", text: $reason, axis: .vertical)
                .lineLimit(1...3)
                .textFieldStyle(.roundedBorder)
                .disabled(model.decisionInFlight != nil)
        }
    }

    private func isInFlight(_ option: ApprovalChoiceOption) -> Bool {
        model.decisionInFlight == "\(approval.approvalId):\(option.choice)"
    }

    // MARK: - State / metadata

    private var stateSummary: some View {
        VStack(alignment: .leading, spacing: 4) {
            if approval.state == "DECIDED", let choice = approval.choice {
                Text("Decided: \(choice)\(approval.actor.map { " by \($0)" } ?? "")")
                    .font(.callout.weight(.medium))
            } else {
                Text("Approval state: \(TaskPresentation.approvalStateLabel(approval.state))")
                    .font(.callout.weight(.medium))
            }
            if approval.state == "EXPIRED" {
                Text("This approval expired before a decision was recorded. Refresh the task to see the current state.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            if approval.state == "SUPERSEDED" || approval.state == "REVOKED" {
                Text("This approval was \(approval.state.lowercased()) and can no longer be decided.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
    }

    private var metadata: some View {
        VStack(alignment: .leading, spacing: 4) {
            InfoRow(label: "Kind", value: approval.kind)
            InfoRow(label: "State", value: approval.state)
            InfoRow(label: "Task rev", value: approval.taskRev)
            InfoRow(label: "Approval rev", value: approval.approvalRev)
            InfoRow(label: "Expires at", value: approval.expiresAt, monospaced: true)
            InfoRow(label: "Bound digest", value: ViewFormatting.shortDigest(approval.boundDigest), monospaced: true)
            if let choice = approval.choice, !choice.isEmpty {
                InfoRow(label: "Recorded choice", value: choice)
            }
            if let actor = approval.actor, !actor.isEmpty {
                InfoRow(label: "Decided by", value: actor)
            }
            if let decisionRef = approval.decisionRef, !decisionRef.isEmpty {
                InfoRow(label: "Decision ref", value: decisionRef)
            }
        }
    }

    private var facts: [BoundFactItem] {
        TaskPresentation.boundFacts(for: approval)
    }

    private var factsSection: some View {
        VStack(alignment: .leading, spacing: 5) {
            Text("Bound facts")
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            ForEach(facts) { fact in
                InfoRow(label: fact.label, value: fact.value, monospaced: fact.key.hasSuffix("Digest") || fact.key == "workspaceRev")
            }
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(Color.appBackground.opacity(0.7))
        )
    }

    private func evidenceSection(_ evidence: JSONValue) -> some View {
        DisclosureGroup("Evidence") {
            Text(Self.prettyJSON(evidence))
                .font(.system(.caption2, design: .monospaced))
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(8)
                .background(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .fill(Color.appBackground.opacity(0.7))
                )
        }
        .font(.caption.weight(.semibold))
        .foregroundStyle(.secondary)
    }

    private static func prettyJSON(_ value: JSONValue) -> String {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        guard let data = try? encoder.encode(value), let text = String(data: data, encoding: .utf8) else {
            return value.description
        }
        return text
    }
}
