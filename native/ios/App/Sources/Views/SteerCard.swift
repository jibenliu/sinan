import NodeClientCore
import SwiftUI

/// Soft active-turn steer (`STEER_RUN`) panel.
///
/// - Available only in `PREPARING` / `CORRECTING` / `RUNNING` with a known run
///   and epoch; disabled while a steer or hard control is in flight.
/// - Sending queues a `STEER_RUN` command; HTTP 202 is not delivery. Status is
///   rendered from `latestControlCommand` after refresh: PENDING/DELIVERED/
///   ACCEPTED await the node receipt; APPLIED means delivered; REJECTED is a
///   stale/ended/changed turn (F10); UNSUPPORTED means no instruction was
///   delivered.
/// - Stop/cancel remain available while a steer is pending (handled by
///   `TaskControlCard`).
struct SteerCard: View {
    @ObservedObject var model: AppModel
    let task: TaskDetail

    @State private var instruction = ""
    @State private var localError: String?

    var body: some View {
        let availability = SteerPlanner.availability(for: task)
        if availability.isVisible {
            card(availability)
        }
    }

    @ViewBuilder
    private func card(_ availability: SteerAvailability) -> some View {
        let inputEnabled = availability.activePhase
            && availability.runId != nil
            && availability.epoch != nil
            && availability.hardBusy == nil
            && availability.steerBusy == nil
            && !model.steerInFlight
            && model.controlInFlight == nil
            && !model.goalRevisionInFlight
        let effectiveState: (tone: PresentationTone, text: String) = {
            if model.steerInFlight {
                return (.pending, "Submitting steer instruction — awaiting server response (queued is not delivery)…")
            }
            if model.controlInFlight != nil {
                return (.pending, "Steer is disabled while a task control request is in flight.")
            }
            return (availability.stateTone, availability.stateText)
        }()

        Card {
            HStack(spacing: 8) {
                SectionTitle(title: "Steer active turn (soft)", systemImage: "arrow.up.forward.circle")
                Spacer()
                if model.steerInFlight {
                    HStack(spacing: 6) {
                        ProgressView()
                            .controlSize(.small)
                        Text("Sending…")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
            }

            Text(availability.note)
                .font(.caption2)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)

            NoticeBanner(text: effectiveState.text, tone: effectiveState.tone)

            if let steer = availability.steerLatest {
                latestSteerView(steer)
            }

            if let banner = model.steerBanner, task.latestControlCommand?.commandId != banner.accepted.commandId {
                // Keep a queued outcome visible when the post-202 refresh did
                // not yet reflect the new command; once latestControlCommand
                // shows that command, the status view above is authoritative.
                NoticeBanner(
                    text: "\(banner.title): \(banner.message)",
                    tone: banner.tone,
                    onDismiss: { model.dismissSteerBanner() }
                )
            }
            if let error = model.steerError {
                NoticeBanner(
                    text: [error.title, error.message, error.hint]
                        .compactMap { $0 }
                        .filter { !$0.isEmpty }
                        .joined(separator: " — "),
                    tone: .error,
                    onDismiss: { model.dismissSteerError() }
                )
            }
            if let localError {
                NoticeBanner(
                    text: localError,
                    tone: .warning,
                    onDismiss: { self.localError = nil }
                )
            }

            if availability.activePhase {
                editor(availability: availability, inputEnabled: inputEnabled)
            } else {
                Text("Steer input is hidden because the task is no longer in an active turn phase.")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
        }
    }

    // MARK: - Latest steer status

    @ViewBuilder
    private func latestSteerView(_ control: ControlCommand) -> some View {
        let info = SteerPlanner.status(for: control)
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                ToneBadge(text: info.status, tone: info.tone)
                Text(info.title)
                    .font(.callout.weight(.semibold))
                    .foregroundStyle(info.tone.color)
                Spacer(minLength: 4)
                Text(info.commandId)
                    .font(.system(.caption2, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }
            Text(info.message)
                .font(.caption)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)
            if let display = info.instructionDisplay {
                Text(
                    "Latest steer instruction: \(display.text)"
                        + (display.truncated ? " (\(display.originalLength) characters total; display bounded)" : "")
                )
                .font(.caption)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(9)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 9, style: .continuous)
                .fill(info.tone.color.opacity(0.07))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 9, style: .continuous)
                .strokeBorder(info.tone.color.opacity(0.25), lineWidth: 1)
        )
    }

    // MARK: - Editor

    @ViewBuilder
    private func editor(availability: SteerAvailability, inputEnabled: Bool) -> some View {
        let count = SafeDisplayText.scalarCount(instruction)
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Text("Steer instruction")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)
                Spacer()
                Text("\(count) / \(SteerPlanner.maxInstructionChars)")
                    .font(.caption2.monospacedDigit())
                    .foregroundStyle(count > SteerPlanner.maxInstructionChars ? Color.red : Color.secondary)
            }
            TextEditor(text: $instruction)
                .font(.callout)
                .frame(minHeight: 90)
                .padding(4)
                .overlay(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .strokeBorder(Color.appSeparator.opacity(0.6), lineWidth: 1)
                )
                .disabled(!inputEnabled)
                .onChange(of: instruction) { _, _ in
                    if localError != nil { localError = nil }
                }
            HStack(spacing: 8) {
                Button {
                    Task { await send() }
                } label: {
                    Label("Send steer", systemImage: "paperplane")
                        .font(.callout.weight(.semibold))
                }
                .buttonStyle(.borderedProminent)
                .disabled(!inputEnabled)
                Button("Clear") {
                    instruction = ""
                    localError = nil
                    model.dismissSteerError()
                }
                .buttonStyle(.bordered)
                .disabled(!availability.activePhase || model.steerInFlight)
                Spacer(minLength: 0)
            }
            Text("Trims outer whitespace; 1–4000 code points; NUL is rejected. The audit reason is fixed to “\(SteerPlanner.defaultReason)”. A queued 202 is not delivery: wait for the node receipt (APPLIED delivered / REJECTED stale / UNSUPPORTED).")
                .font(.caption2)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func send() async {
        localError = nil
        let validation = SteerPlanner.validateInstruction(instruction)
        if let error = validation.error {
            localError = error
            model.dismissSteerError()
            return
        }
        let result = await model.sendSteer(taskID: task.taskId, instruction: validation.instruction)
        if case .success = result {
            instruction = ""
        }
    }
}
