import NodeClientCore
import SwiftUI

/// P4 task-control panel. Shows phase/in-flight/degraded gating, STOPPING
/// retry buttons (retry stop / retry cancel), normal stop/cancel/replan
/// actions, and confirmation dialogs that spell out the no-optimistic-cancel
/// semantics. Nothing changes locally until the server accepts and the task
/// detail is refreshed.
struct TaskControlCard: View {
    @ObservedObject var model: AppModel
    let task: TaskDetail

    @State private var pending: TaskControlConfirmation?
    @State private var localError: String?

    var body: some View {
        let availability = TaskControlPlanner.availability(for: task)
        Card {
            HStack(spacing: 8) {
                SectionTitle(title: "Task controls", systemImage: "slider.horizontal.3")
                Spacer()
                if model.controlInFlight != nil {
                    HStack(spacing: 6) {
                        ProgressView()
                            .controlSize(.small)
                        Text("Submitting control…")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
            }
            NoticeBanner(text: availability.stateText, tone: availability.stateTone)
            if let localError {
                NoticeBanner(text: localError, tone: .error, onDismiss: { self.localError = nil })
            }
            actionButtons(availability)
            Text(availability.hint)
                .font(.caption2)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            if let control = availability.latestControl {
                HStack(spacing: 6) {
                    Text("Latest")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(.secondary)
                    Text("\(TaskPresentation.controlKindLabel(control.kind)) · \(control.status)")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                    Text(control.commandId)
                        .font(.system(.caption2, design: .monospaced))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
            }
        }
        .alert(
            pending?.title ?? "Confirm control",
            isPresented: Binding(
                get: { pending != nil },
                set: { presented in
                    if !presented { pending = nil }
                }
            ),
            presenting: pending
        ) { confirmation in
            Button(
                confirmation.confirmLabel,
                role: confirmation.isDestructive ? .destructive : nil
            ) {
                let action = confirmation
                pending = nil
                Task {
                    await model.sendControl(
                        taskID: task.taskId,
                        kind: action.kind,
                        retry: action.retry,
                        reason: action.reason
                    )
                }
            }
            Button("Cancel", role: .cancel) {
                pending = nil
            }
        } message: { confirmation in
            Text(confirmation.message)
        }
    }

    @ViewBuilder
    private func actionButtons(_ availability: TaskControlAvailability) -> some View {
        let blockedByModel = model.controlInFlight != nil || model.goalRevisionInFlight
        if availability.retryAllowed {
            VStack(alignment: .leading, spacing: 8) {
                Text("Retry after a degraded control receipt")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)
                HStack(spacing: 8) {
                    controlButton(
                        label: "Retry stop",
                        systemImage: "arrow.clockwise",
                        kind: "REQUEST_STOP",
                        retry: true,
                        prominent: availability.defaultRetryKind == "REQUEST_STOP",
                        destructive: false,
                        disabled: blockedByModel
                    )
                    controlButton(
                        label: "Retry cancel",
                        systemImage: "arrow.clockwise",
                        kind: "CANCEL_RUN",
                        retry: true,
                        prominent: availability.defaultRetryKind == "CANCEL_RUN",
                        destructive: true,
                        disabled: blockedByModel
                    )
                }
            }
        } else if availability.hasNormalActions {
            VStack(alignment: .leading, spacing: 8) {
                if availability.stopAllowed || availability.cancelAllowed {
                    HStack(spacing: 8) {
                        controlButton(
                            label: "Request stop",
                            systemImage: "stop.circle",
                            kind: "REQUEST_STOP",
                            retry: false,
                            prominent: true,
                            destructive: false,
                            disabled: blockedByModel || availability.busyControl != nil || availability.epoch == nil
                        )
                        controlButton(
                            label: "Cancel run",
                            systemImage: "xmark.circle",
                            kind: "CANCEL_RUN",
                            retry: false,
                            prominent: false,
                            destructive: true,
                            disabled: blockedByModel || availability.busyControl != nil || availability.epoch == nil
                        )
                    }
                }
                if availability.replanAllowed {
                    controlButton(
                        label: "Request replan",
                        systemImage: "arrow.triangle.2.circlepath",
                        kind: "REQUEST_REPLAN",
                        retry: false,
                        prominent: false,
                        destructive: false,
                        disabled: blockedByModel || availability.busyControl != nil || availability.epoch == nil
                    )
                }
            }
        } else {
            Text("No control actions are available for phase \(availability.phase).")
                .font(.caption)
                .foregroundStyle(.secondary)
        }
    }

    @ViewBuilder
    private func controlButton(
        label: String,
        systemImage: String,
        kind: String,
        retry: Bool,
        prominent: Bool,
        destructive: Bool,
        disabled: Bool
    ) -> some View {
        let button = Button {
            localError = nil
            do {
                let preparation = try TaskControlPlanner.prepare(task: task, kind: kind, retry: retry)
                pending = preparation.confirmation
            } catch {
                localError = (error as? ClientError)?.userFacingMessage ?? error.localizedDescription
                Task { await model.refreshDetail(taskID: task.taskId) }
            }
        } label: {
            Label(label, systemImage: systemImage)
                .font(.callout.weight(.semibold))
        }
        .disabled(disabled || model.controlInFlight != nil || model.goalRevisionInFlight)
        .accessibilityHint("Opens a confirmation explaining that HTTP 202 only queues the command and stop/cancel is not confirmed until an APPLIED receipt.")

        if prominent {
            button
                .buttonStyle(.borderedProminent)
                .tint(destructive ? Color.red : Color.accentColor)
        } else if destructive {
            button
                .buttonStyle(.bordered)
                .tint(.red)
        } else {
            button
                .buttonStyle(.bordered)
        }
    }
}
