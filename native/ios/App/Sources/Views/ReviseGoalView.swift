import NodeClientCore
import SwiftUI

/// P3 goal revision editor for HOLDING / WAITING_DECISION tasks.
///
/// Prefills the current goal, expected task revision and parent goal version;
/// the user supplies a required reason and may edit the full replacement goal
/// JSON. Conflict responses (`REV_CONFLICT`, `GOAL_VERSION_CONFLICT`,
/// `INVALID_TASK_STATE`, `KEY_REUSED`) are shown as notices, the task is
/// refreshed from the server, and the snapshot fields are updated from the
/// refreshed task so the user can review and resubmit. No local "revised"
/// state is ever shown before the server accepts.
struct ReviseGoalView: View {
    @ObservedObject var model: AppModel
    let taskID: String
    @Environment(\.dismiss) private var dismiss

    @State private var draft: GoalRevisionDraft?
    @State private var issues: [String] = []
    @State private var failure: MutationFailure?
    @State private var submitting = false
    @State private var loaded = false

    private var task: TaskDetail? {
        guard let task = model.taskDetail, task.taskId == taskID else { return nil }
        return task
    }

    private var phaseAllowsRevision: Bool {
        guard let task else { return false }
        return GoalRevisionPlanner.canRevise(task: task)
    }

    var body: some View {
        NavigationStack {
            Form {
                if let failure {
                    Section {
                        NoticeBanner(
                            text: [failure.title, failure.message, failure.hint]
                                .compactMap { $0 }
                                .filter { !$0.isEmpty }
                                .joined(separator: " — "),
                            tone: .error
                        )
                    }
                }
                if !issues.isEmpty {
                    Section("Validation issues") {
                        ForEach(issues, id: \.self) { issue in
                            Text("• \(issue)")
                                .font(.caption)
                                .foregroundStyle(.red)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                }

                if let task {
                    Section("Task snapshot") {
                        HStack {
                            Text("Task")
                                .foregroundStyle(.secondary)
                            Spacer()
                            Text(task.taskId)
                                .font(.system(.caption, design: .monospaced))
                                .textSelection(.enabled)
                        }
                        HStack {
                            Text("Phase")
                                .foregroundStyle(.secondary)
                            Spacer()
                            PhaseBadge(phase: task.phase)
                        }
                        HStack {
                            Text("Current goal")
                                .foregroundStyle(.secondary)
                            Spacer()
                            Text("v\(task.goalVersion) · rev \(task.rev)")
                                .font(.system(.caption, design: .monospaced))
                        }
                        if !phaseAllowsRevision {
                            NoticeBanner(
                                text: "Goal revision requires HOLDING or WAITING_DECISION (current phase \(task.phase)). Close this editor and refresh the task.",
                                tone: .warning
                            )
                        }
                        TextField("Expected task rev", text: textBinding(\.expectedTaskRev))
                            .font(.system(.callout, design: .monospaced))
                        TextField("Parent goal version", text: textBinding(\.parentGoalVersion))
                            .font(.system(.callout, design: .monospaced))
                        Text("P3 sends the full replacement goal with expectedTaskRev, parentGoalVersion and a required reason. The server rejects stale snapshots with REV_CONFLICT / GOAL_VERSION_CONFLICT; this screen refreshes the task and shows the conflict instead of applying anything locally.")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }

                    Section("Reason") {
                        TextField("Reason (required, recorded in the audit trail)", text: textBinding(\.reason), axis: .vertical)
                            .lineLimit(1...3)
                            .textFieldStyle(.roundedBorder)
                        Text("A reason is required for P3. It is recorded on the goal version and task events.")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                    }

                    Section("Revised goal (full replacement JSON)") {
                        TextEditor(text: textBinding(\.goalText))
                            .font(.system(.caption, design: .monospaced))
                            .frame(minHeight: 220)
                            .padding(4)
                            .overlay(
                                RoundedRectangle(cornerRadius: 8, style: .continuous)
                                    .strokeBorder(Color.appSeparator.opacity(0.6), lineWidth: 1)
                            )
                        HStack {
                            Button {
                                loadSnapshot(from: task, resetGoalText: true)
                                issues = []
                                failure = nil
                            } label: {
                                Label("Reset to current goal", systemImage: "arrow.uturn.backward")
                            }
                            Spacer()
                            Button {
                                setDraft(goalText: GoalText.prettyJSON(GoalText.sample()), task: task)
                                issues = []
                            } label: {
                                Label("Sample goal", systemImage: "doc.text")
                            }
                        }
                        .font(.caption)
                        Text("Required: instructionRef, allow, deny, acceptanceRefs, sourceRefs. The coordinator validates the full goal again; P0 terms must never be dropped from the replacement.")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }

                    Section("Effect of P3") {
                        Text("A successful revision raises goalVersion, closes the current run, expires in-flight commands, supersedes pending approvals and queues a new START_RUN command. The task moves to QUEUED; the node then claims the command and starts a new run/epoch. Nothing is marked revised until the server accepts and the task is refreshed.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                } else {
                    Section {
                        HStack(spacing: 8) {
                            ProgressView()
                            Text("Loading task snapshot…")
                                .font(.callout)
                                .foregroundStyle(.secondary)
                        }
                    }
                }
            }
            .navigationTitle("Revise Goal (P3)")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") {
                        dismiss()
                    }
                    .disabled(submitting)
                }
                ToolbarItem(placement: .confirmationAction) {
                    if submitting {
                        ProgressView()
                    } else {
                        Button("Revise Goal") {
                            Task { await submit() }
                        }
                        .disabled(
                            draft == nil
                            || submitting
                            || model.goalRevisionInFlight
                            || !phaseAllowsRevision
                        )
                    }
                }
            }
        }
        .task {
            guard !loaded else { return }
            loaded = true
            if task == nil {
                await model.loadTaskDetail(taskID: taskID)
            }
            if let task {
                draft = GoalRevisionDraft(task: task)
            }
        }
        .onChange(of: model.taskDetail?.phase) { _, _ in
            // If the task moves out of the revision phases while this sheet is
            // open (for example due to a conflict refresh), keep the snapshot
            // fields current and let the warning/disabled submit explain why.
            guard !submitting, !model.goalRevisionInFlight, let task else { return }
            if draft != nil {
                setDraft(goalText: nil, task: task)
            }
        }
    }

    private func textBinding(_ keyPath: WritableKeyPath<GoalRevisionDraft, String>) -> Binding<String> {
        Binding(
            get: { draft?[keyPath: keyPath] ?? "" },
            set: { newValue in
                guard var copy = draft else { return }
                copy[keyPath: keyPath] = newValue
                draft = copy
            }
        )
    }

    private func setDraft(goalText: String?, task: TaskDetail) {
        guard var copy = draft else { return }
        copy.expectedTaskRev = task.rev
        copy.parentGoalVersion = task.goalVersion
        if let goalText {
            copy.goalText = goalText
        }
        draft = copy
    }

    private func loadSnapshot(from task: TaskDetail, resetGoalText: Bool) {
        var copy = draft ?? GoalRevisionDraft(task: task)
        copy.taskID = task.taskId
        copy.expectedTaskRev = task.rev
        copy.parentGoalVersion = task.goalVersion
        if resetGoalText {
            copy.goalText = task.goal.map(GoalText.prettyJSON) ?? GoalText.prettyJSON(GoalText.sample())
        }
        draft = copy
    }

    private func submit() async {
        guard var current = draft else { return }
        guard let task else {
            failure = MutationFailure(title: "Task not loaded", message: "Refresh the task and try again.")
            return
        }
        failure = nil
        issues = GoalRevisionPlanner.validate(task: task, draft: current)
        guard issues.isEmpty else { return }

        submitting = true
        defer { submitting = false }
        let oldParent = current.parentGoalVersion
        let result = await model.reviseGoal(
            taskID: taskID,
            expectedTaskRev: current.expectedTaskRev,
            parentGoalVersion: current.parentGoalVersion,
            goalText: current.goalText,
            reason: current.reason
        )
        switch result {
        case .success:
            dismiss()
        case .failure(let mapped):
            if mapped.shouldRefresh, let refreshed = model.taskDetail, refreshed.taskId == taskID {
                current.expectedTaskRev = refreshed.rev
                current.parentGoalVersion = refreshed.goalVersion
                if mapped.code == "GOAL_VERSION_CONFLICT" || refreshed.goalVersion != oldParent,
                   let goal = refreshed.goal {
                    current.goalText = GoalText.prettyJSON(goal)
                }
                draft = current
                let suffix = " Task refreshed to rev \(refreshed.rev) · goal v\(refreshed.goalVersion) · phase \(refreshed.phase)."
                failure = MutationFailure(
                    title: mapped.title,
                    message: mapped.message + suffix,
                    hint: mapped.hint,
                    code: mapped.code,
                    shouldRefresh: false
                )
            } else {
                failure = mapped
            }
        }
    }
}
