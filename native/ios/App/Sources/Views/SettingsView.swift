import NodeClientCore
import SwiftUI

struct SettingsView: View {
    @ObservedObject var model: AppModel
    @Environment(\.dismiss) private var dismiss

    @State private var draft = ClientConfiguration.default
    @State private var initialized = false
    @State private var applyIssues: [ClientConfigurationIssue] = []

    private let resolver = ClientConfigurationResolver()

    private var resolution: ClientConfigurationResolution {
        resolver.resolve(draft)
    }

    var body: some View {
        NavigationStack {
            Form {
                if !applyIssues.isEmpty {
                    Section {
                        ForEach(applyIssues) { issue in
                            Text("• \(issue.message)")
                                .font(.caption)
                                .foregroundStyle(.red)
                        }
                    }
                }

                Section("Connection") {
                    TextField("Base URL", text: $draft.baseURL)
                        .font(.system(.callout, design: .monospaced))
                    Picker("Identity mode", selection: $draft.identityMode) {
                        ForEach(IdentityMode.allCases) { mode in
                            Text(mode.displayName).tag(mode)
                        }
                    }
                    Text(draft.identityMode.explanation)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    if draft.identityMode == .dev {
                        TextField("Dev actor (X-Actor)", text: $draft.devActor)
                            .font(.system(.callout, design: .monospaced))
                        Text("Local development only: the web client must run with AC_IDENTITY_MODE=dev. Never use dev mode in a pilot or production deployment.")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    } else {
                        TextField("Login path", text: $draft.loginPath)
                            .font(.system(.callout, design: .monospaced))
                        Text("Trusted mode loads {base}{loginPath} in a WKWebView. Caddy redirects to the oauth2-proxy/OIDC login; after login, /identity returns the trusted subject and project claims. The edge session cookie is handed to /api/v1/* and X-Actor is never sent.")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    TextField("Project id", text: $draft.projectID)
                    Text("Manual fallback: edit the Project id directly when the accessible project list is empty or does not include the project. Base URL is the web client (dev, e.g. http://127.0.0.1:8081) or the Caddy edge (trusted, https://…). The app uses /api/v1/* and /identity only; it never talks to the coordinator directly.")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }

                accessibleProjectsSection

                Section("Auto-refresh") {
                    Stepper(value: $draft.refreshSeconds, in: 0...ClientConfiguration.Defaults.maxRefreshSeconds) {
                        Text(draft.refreshSeconds == 0 ? "Off" : "Every \(draft.refreshSeconds)s")
                    }
                    Text("0 disables automatic refresh. Pull-to-refresh and the Refresh button always re-fetch task list and the open task detail.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }

                Section("Identity & session") {
                    HStack(alignment: .top) {
                        Text("Status")
                            .foregroundStyle(.secondary)
                        Spacer()
                        Text(model.identitySummary)
                            .multilineTextAlignment(.trailing)
                            .foregroundStyle(.secondary)
                    }
                    if draft.identityMode == .trusted {
                        if model.isSignedIn {
                            Button(role: .destructive) {
                                model.forgetSession()
                            } label: {
                                Label("Forget local session", systemImage: "rectangle.portrait.and.arrow.right")
                            }
                        } else {
                            Button {
                                dismiss()
                                Task { @MainActor in
                                    try? await Task.sleep(for: .milliseconds(350))
                                    model.beginLogin()
                                }
                            } label: {
                                Label("Sign in through web login", systemImage: "lock.shield")
                            }
                            .disabled(draft.identityMode != .trusted)
                        }
                    }
                    Button {
                        model.openWebClient()
                    } label: {
                        Label("Open Web Client", systemImage: "safari")
                    }
                }

                if !resolution.issues.isEmpty {
                    Section("Configuration issues") {
                        ForEach(resolution.issues) { issue in
                            Text("• \(issue.message)")
                                .font(.caption)
                                .foregroundStyle(.red)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                } else {
                    Section {
                        Label("Configuration valid", systemImage: "checkmark.circle.fill")
                            .font(.callout)
                            .foregroundStyle(.green)
                    }
                }

                Section("About this client") {
                    Text("Sinan native iOS client: task list/detail with delivery, workspace and session metadata, worker output receipts, project write-back conflict paths with explicit RETRY_OUTPUT_APPLY retry, P2 task creation (accessible project picker with manual Project id fallback, delivery/workspace/session fields and maker-checker approval policy), A3 CORRECTION/FINAL approval decisions with advisory workspace previews, run handoff summaries, P6 same-node and cross-node run takeover (online target-node picker + bundle-relay progress), P3 goal revision, P4 stop/cancel/replan including STOPPING retry, soft active-turn steer (STEER_RUN), and Q6 context-manifest audit summaries. Full Q9/Q10/Q13 evidence views, outputs/landing, the scenario-pack wizard, Hold (P5), pairing/device management, task/run event timelines, raw evidence inspection and raw manifest contents remain outside this client; the task detail deep-links to the web console's Evidence & SOP tab for those views. Android/Windows remain separate tracks.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    Text("No IdP client secrets are embedded. Trusted-mode cookies are held in memory for API calls and by WebKit's cookie store; they are not written to settings or logs. Dev mode sends X-Actor for loopback testing only.")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }

                Section {
                    Button("Reset to defaults", role: .destructive) {
                        draft = .default
                        applyIssues = []
                    }
                }
            }
            .navigationTitle("Settings")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") {
                        dismiss()
                    }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Apply") {
                        Task { await apply() }
                    }
                    .disabled(!resolution.isValid)
                }
            }
        }
        .task {
            if !initialized {
                initialized = true
                draft = model.configuration
            }
            await model.loadProjects()
        }
    }

    // MARK: - Accessible projects

    private var trimmedDraftProjectID: String {
        draft.projectID.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var projectsStatusText: String {
        if model.isLoadingProjects {
            return "Loading accessible projects…"
        }
        if let updated = model.projectsUpdatedAt {
            return "Updated \(ViewFormatting.time(updated)) · \(model.projects.count) accessible"
        }
        return model.projects.isEmpty ? "Not loaded" : "\(model.projects.count) accessible"
    }

    private var emptyProjectsText: String {
        if !model.canUseAPI {
            return "Sign in and apply a valid configuration to list accessible projects. You can still enter a Project id manually above."
        }
        if model.projectsError != nil {
            return "Projects could not be loaded. Enter a Project id manually above; Apply still saves it."
        }
        return "No accessible projects were returned for this identity. Enter a Project id manually above."
    }

    private var accessibleProjectsSection: some View {
        Section {
            HStack(spacing: 8) {
                if model.isLoadingProjects {
                    ProgressView()
                        .controlSize(.small)
                }
                Text(projectsStatusText)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Spacer(minLength: 4)
                Button {
                    Task { await model.loadProjects() }
                } label: {
                    Label("Refresh", systemImage: "arrow.clockwise")
                }
                .disabled(model.isLoadingProjects || !model.canUseAPI)
                .accessibilityLabel("Refresh accessible projects")
            }
            if let error = model.projectsError {
                NoticeBanner(text: error, tone: .warning)
            }
            if model.projects.isEmpty {
                if !model.isLoadingProjects {
                    Text(emptyProjectsText)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            } else {
                ForEach(model.projects) { project in
                    projectRow(project)
                }
            }
            Text("Selecting a project sets the draft Project id; tap Apply to save it and reload tasks. The manual Project id field above remains available as a fallback for projects not listed here.")
                .font(.caption2)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        } header: {
            Text("Accessible projects")
        }
    }

    private func projectRow(_ project: ProjectSummary) -> some View {
        let selected = trimmedDraftProjectID == project.projectId
        return Button {
            draft.projectID = project.projectId
            applyIssues = []
        } label: {
            HStack(alignment: .top, spacing: 8) {
                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: 6) {
                        Text(project.resolvedDisplayName)
                            .font(.callout.weight(.medium))
                            .foregroundStyle(.primary)
                        if selected {
                            Image(systemName: "checkmark.circle.fill")
                                .foregroundStyle(.green)
                        }
                    }
                    Text(project.pickerDetailText)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 4)
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(project.selectionAccessibilityLabel)
        .accessibilityValue(selected ? "Selected" : "Not selected")
    }

    private func apply() async {
        let issues = await model.applyConfiguration(draft)
        applyIssues = issues
        if issues.isEmpty {
            dismiss()
        }
    }
}
