import NodeClientCore
import SwiftUI

struct TaskListView: View {
    @ObservedObject var model: AppModel
    @Binding var showSettings: Bool
    @Binding var showCreate: Bool

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 12) {
                identityCard

                if let notice = model.notice {
                    NoticeBanner(text: notice.message, tone: notice.tone, onDismiss: { model.dismissNotice() })
                }
                if let prompt = model.signInPrompt {
                    signInPromptCard(prompt)
                }
                if model.activeConfiguration == nil {
                    configurationProblemCard
                }
                if let error = model.tasksError {
                    NoticeBanner(text: error, tone: .error)
                }

                taskSection
            }
            .padding(16)
        }
        .background(Color.appBackground)
        .navigationTitle("Tasks")
        .refreshable {
            await model.refreshAll()
        }
        .onAppear {
            model.listAppeared()
        }
        .toolbar {
            ToolbarItem(placement: .cancellationAction) {
                Button {
                    showSettings = true
                } label: {
                    Label("Settings", systemImage: "gearshape")
                }
                .accessibilityLabel("Settings")
            }
            ToolbarItemGroup(placement: .primaryAction) {
                Button {
                    Task { await model.refreshAll() }
                } label: {
                    Label("Refresh", systemImage: "arrow.clockwise")
                }
                .disabled(model.isRefreshing || !model.canUseAPI)
                .accessibilityLabel("Refresh tasks")

                Button {
                    showCreate = true
                } label: {
                    Label("New Task", systemImage: "plus")
                }
                .disabled(!model.canUseAPI || model.isCreating)
                .accessibilityLabel("Create task")
            }
        }
    }

    // MARK: - Sections

    private var identityCard: some View {
        Card {
            HStack(alignment: .top, spacing: 10) {
                Image(systemName: model.isTrustedMode ? "lock.shield.fill" : "person.crop.circle.fill")
                    .font(.title3)
                    .foregroundStyle(model.isTrustedMode ? Color.green : Color.blue)
                VStack(alignment: .leading, spacing: 3) {
                    Text(model.identitySummary)
                        .font(.callout.weight(.semibold))
                    Text("\(model.baseURLString) · project \(model.projectID)")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                    Text(identityDetail)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 8)
                if model.isTrustedMode {
                    if model.isSignedIn {
                        Button("Forget session") {
                            model.forgetSession()
                        }
                        .font(.caption)
                    } else {
                        Button("Sign in") {
                            model.beginLogin()
                        }
                        .buttonStyle(.borderedProminent)
                        .font(.caption)
                    }
                }
            }
        }
    }

    private var identityDetail: String {
        let refresh: String
        if let config = model.activeConfiguration {
            refresh = config.autoRefreshEnabled ? "auto-refresh \(config.refreshSeconds)s" : "auto-refresh off"
        } else {
            refresh = "configuration invalid"
        }
        let updated = "tasks updated \(ViewFormatting.time(model.tasksUpdatedAt))"
        if model.isTrustedMode {
            return model.isSignedIn
                ? "API calls send the edge session cookie; X-Actor is never sent. \(refresh) · \(updated)"
                : "Sign in through the Caddy/oauth2-proxy edge in the web view. \(refresh)"
        }
        return "Dev mode sends X-Actor only to the web client proxy. \(refresh) · \(updated)"
    }

    private func signInPromptCard(_ message: String) -> some View {
        Card {
            VStack(alignment: .leading, spacing: 8) {
                SectionTitle(title: "Web sign-in required", systemImage: "lock.shield")
                Text(message)
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                Text("The app opens the configured edge login in a WKWebView. After the IdP sign-in, it reads the edge session cookie for the API client; no IdP client secrets are embedded and cookies are never logged.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                Button {
                    model.beginLogin()
                } label: {
                    Label("Sign in through web login", systemImage: "safari")
                }
                .buttonStyle(.borderedProminent)
                .disabled(!model.canSignIn)
            }
        }
    }

    private var configurationProblemCard: some View {
        Card {
            VStack(alignment: .leading, spacing: 8) {
                SectionTitle(title: "Configuration needs attention", systemImage: "exclamationmark.triangle")
                ForEach(model.configurationIssues) { issue in
                    Text("• \(issue.message)")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Button {
                    showSettings = true
                } label: {
                    Label("Open Settings", systemImage: "gearshape")
                }
            }
        }
    }

    @ViewBuilder
    private var taskSection: some View {
        if model.isLoadingTasks, model.tasks.isEmpty {
            HStack(spacing: 8) {
                ProgressView()
                Text("Loading tasks…")
                    .font(.callout)
                    .foregroundStyle(.secondary)
            }
            .padding(.vertical, 24)
            .frame(maxWidth: .infinity)
        } else if model.tasks.isEmpty {
            Card {
                if model.isTrustedMode, !model.isSignedIn {
                    EmptyStateView(
                        systemImage: "lock",
                        title: "Sign in to view tasks",
                        message: "Tasks are shown for the subject and project claims of the signed-in edge session."
                    )
                } else {
                    EmptyStateView(
                        systemImage: "tray",
                        title: "No tasks yet",
                        message: "Create a task for project \(model.projectID), or check the project filter and identity."
                    )
                    HStack {
                        Spacer()
                        Button {
                            showCreate = true
                        } label: {
                            Label("Create Task", systemImage: "plus")
                        }
                        .buttonStyle(.borderedProminent)
                        .disabled(!model.canUseAPI)
                        Spacer()
                    }
                }
            }
        } else {
            ForEach(model.tasks) { item in
                NavigationLink(value: item.taskId) {
                    TaskRow(item: item)
                }
                .buttonStyle(.plain)
            }
        }
    }
}

private struct TaskRow: View {
    let item: TaskListItem

    var body: some View {
        Card {
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 8) {
                    Text(item.taskId)
                        .font(.callout.weight(.semibold))
                        .lineLimit(1)
                    PhaseBadge(phase: item.phase)
                    Spacer(minLength: 4)
                    Image(systemName: "chevron.right")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.tertiary)
                }
                Text("\(item.summary.projectId) · goal v\(item.summary.goalVersion) · rev \(item.rev) · \(item.summary.clientTaskId)")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                HStack(spacing: 6) {
                    Image(systemName: pendingTone.systemImage)
                        .font(.caption)
                        .foregroundStyle(pendingTone.color)
                    Text(TaskPresentation.taskListPendingText(for: item))
                        .font(.caption.weight(item.hasActionableApproval ? .semibold : .regular))
                        .foregroundStyle(item.hasActionableApproval ? Color.orange : Color.secondary)
                }
            }
        }
        .contentShape(Rectangle())
    }

    private var pendingTone: PresentationTone {
        if item.pendingApprovals == nil {
            return .warning
        }
        if item.hasActionableApproval {
            return .pending
        }
        return .neutral
    }
}
