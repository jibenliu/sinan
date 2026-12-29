import NodeClientCore
import SwiftUI

struct CreateTaskView: View {
    @ObservedObject var model: AppModel
    @Environment(\.dismiss) private var dismiss

    @State private var draft = TaskCreateDraft()
    @State private var initialized = false
    @State private var issues: [String] = []
    @State private var errorMessage: String?
    @State private var submitting = false

    private let modeOptions = ["MANAGED_WRITE", "IMPLEMENT", "READ_ONLY"]

    private var trimmedProjectID: String {
        draft.projectId.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var trimmedDevelopmentSession: String {
        draft.developmentSession.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var trimmedNodeID: String {
        draft.nodeId.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var nodesBelongToDraftProject: Bool {
        guard let loaded = model.nodesProjectID, !trimmedProjectID.isEmpty else { return false }
        return loaded == trimmedProjectID
    }

    private var selectedTool: ProjectTool? {
        guard nodesBelongToDraftProject, !model.isLoadingNodes, model.nodesError == nil else { return nil }
        let matches = model.nodes.filter { $0.nodeId == trimmedNodeID }
        guard matches.count == 1 else { return nil }
        return ProjectTool(projectID: trimmedProjectID, node: matches[0])
    }

    private var targetedDraft: TaskCreateDraft {
        var copy = draft
        copy.executionTool = selectedTool
        return copy
    }

    private var targetReady: Bool {
        guard let tool = selectedTool, tool.harness == draft.harness,
              tool.capabilityRef == draft.capabilityRef, tool.supports(draft.mode) else { return false }
        if draft.mode == "READ_ONLY" {
            return (try? GoalText.parse(draft.goalText).allow.isEmpty) == true
        }
        return true
    }

    var body: some View {
        NavigationStack {
            Form {
                if let errorMessage {
                    Section {
                        NoticeBanner(text: errorMessage, tone: .error)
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

                Section("Task identity") {
                    TextField("clientTaskId", text: $draft.clientTaskId)
                        .font(.system(.callout, design: .monospaced))
                    Button {
                        draft.clientTaskId = ClientTaskID.make()
                    } label: {
                        Label("New client task id", systemImage: "arrow.triangle.2.circlepath")
                    }
                    .font(.caption)
                    Text("clientTaskId is the P2 idempotency identity. Retrying with the same id and same payload replays the original response; a different payload returns KEY_REUSED, so generate a new id to create another task.")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }

                projectSection

                Section("Node & execution tool") {
                    TextField("nodeId", text: $draft.nodeId)
                    Button {
                        Task { await model.loadNodes(projectID: draft.projectId) }
                    } label: {
                        Label(model.isLoadingNodes ? "Loading nodes…" : "Load project nodes", systemImage: "arrow.clockwise")
                    }
                    .disabled(model.isLoadingNodes || trimmedProjectID.isEmpty)
                    .accessibilityLabel("Load nodes for project \(trimmedProjectID.isEmpty ? "draft project" : trimmedProjectID)")
                    if let nodesError = model.nodesError {
                        Text(nodesError)
                            .font(.caption)
                            .foregroundStyle(.red)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    if nodesBelongToDraftProject, !model.nodes.isEmpty {
                        Text("Nodes for project \(trimmedProjectID)")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                        ForEach(model.nodes) { node in
                            let tool = ProjectTool(projectID: trimmedProjectID, node: node)
                            Button {
                                draft.selectNode(node)
                            } label: {
                                HStack(alignment: .center, spacing: 8) {
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text(node.nodeId)
                                            .font(.callout.weight(.medium))
                                        Text(tool.map { "\($0.harness) · \($0.canWrite ? "Can edit" : "Read only")" }
                                             ?? (node.online == true ? "Tool capabilities unavailable" : "Offline"))
                                            .font(.caption2)
                                            .foregroundStyle(.secondary)
                                            .lineLimit(2)
                                    }
                                    Spacer(minLength: 4)
                                    if selectedTool?.nodeID == node.nodeId {
                                        Image(systemName: "checkmark.circle.fill")
                                            .foregroundStyle(.green)
                                    }
                                }
                            }
                            .buttonStyle(.plain)
                            .disabled(tool == nil || model.isLoadingNodes)
                            .accessibilityLabel("Use node \(node.nodeId)")
                        }
                    } else if nodesBelongToDraftProject, !model.isLoadingNodes, model.nodesError == nil {
                        Text("No nodes reported for project \(trimmedProjectID). Check the project id or node registration, or load nodes again.")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    } else if !nodesBelongToDraftProject, !model.isLoadingNodes, model.nodesError == nil {
                        Text("Load project nodes for \(trimmedProjectID.isEmpty ? "the draft project" : trimmedProjectID) to pick a node.")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    if nodesBelongToDraftProject, !model.isLoadingNodes, !model.nodes.isEmpty,
                       !model.nodes.contains(where: { $0.nodeId == trimmedNodeID }) {
                        Text("nodeId \(trimmedNodeID.isEmpty ? "—" : trimmedNodeID) is not in the loaded nodes for project \(trimmedProjectID). Pick a node above or edit nodeId.")
                            .font(.caption2)
                            .foregroundStyle(.orange)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    Picker("Execution tool", selection: $draft.harness) {
                        Text("Choose a tool…").tag("")
                        if let tool = selectedTool {
                            Text(tool.harness).tag(tool.harness)
                        }
                    }
                    .disabled(selectedTool == nil)
                    if let tool = selectedTool {
                        if !tool.canWrite || draft.mode == "READ_ONLY" {
                            Text("Select READ_ONLY and leave goal.allow empty. This mode cannot change files.")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        if draft.capabilityRef != tool.capabilityRef {
                            Text("Select the node again to refresh its capability reference.")
                                .font(.caption)
                                .foregroundStyle(.orange)
                        } else if !tool.supports(draft.mode) && tool.canWrite {
                            Text("Choose a mode supported by this node.")
                                .font(.caption)
                                .foregroundStyle(.orange)
                        }
                    } else {
                        Text("Select an online node with a reported execution tool.")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    Picker("Mode", selection: $draft.mode) {
                        ForEach(modeOptions, id: \.self) { mode in
                            Text(mode).tag(mode)
                        }
                    }
                    TextField("capabilityRef", text: $draft.capabilityRef)
                    TextField("sopRef", text: $draft.sopRef)
                }

                executionSection

                Section("Goal (JSON)") {
                    TextEditor(text: $draft.goalText)
                        .font(.system(.caption, design: .monospaced))
                        .frame(minHeight: 220)
                        .padding(4)
                        .overlay(
                            RoundedRectangle(cornerRadius: 8, style: .continuous)
                                .strokeBorder(Color.appSeparator.opacity(0.6), lineWidth: 1)
                        )
                    HStack {
                        let readOnlySample = draft.mode == "READ_ONLY" || selectedTool?.canWrite == false
                        Button {
                            var goal = GoalText.sample()
                            if readOnlySample { goal.allow = [] }
                            draft.goalText = GoalText.prettyJSON(goal)
                            issues = []
                        } label: {
                            Label(readOnlySample ? "Read-only sample" : "Sample goal", systemImage: "doc.text")
                        }
                        Spacer()
                        Button {
                            validate()
                        } label: {
                            Label("Validate", systemImage: "checkmark.circle")
                        }
                    }
                    .font(.caption)
                    Text("Required fields: instructionRef, allow, deny, acceptanceRefs, sourceRefs. The client validates the goal shape before sending; the coordinator remains authoritative.")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .disabled(submitting)
            .navigationTitle("New Task")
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
                        Button("Create Task") {
                            Task { await submit() }
                        }
                        .disabled(model.isCreating || !model.canUseAPI || !targetReady)
                    }
                }
            }
        }
        .task {
            guard !initialized else { return }
            initialized = true
            draft = TaskCreateDraft.sample(projectID: model.projectID)
            await model.loadProjects()
            await model.loadNodes(projectID: draft.projectId)
        }
        .onChange(of: selectedTool) { _, _ in
            draft.harness = ""
            issues = []
        }
        .onChange(of: draft.projectId) { _, newValue in
            let trimmed = newValue.trimmingCharacters(in: .whitespacesAndNewlines)
            if let loaded = model.nodesProjectID, loaded != trimmed {
                model.clearNodes()
            }
        }
        .onChange(of: draft.makerChecker) { _, isOn in
            if !isOn {
                draft.requiredApprovals = TaskCreateDraft.defaultRequiredApprovals
            }
        }
    }

    // MARK: - Project selection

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
            return "Sign in and apply a valid configuration to list accessible projects. You can still enter a projectId manually below."
        }
        if model.projectsError != nil {
            return "Projects could not be loaded. Enter a projectId manually below and tap Load project nodes; creation still uses the draft projectId."
        }
        return "No accessible projects were returned for this identity. Enter a projectId manually below and tap Load project nodes."
    }

    private var projectSection: some View {
        Section("Project") {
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
            TextField("projectId", text: $draft.projectId)
                .font(.system(.callout, design: .monospaced))
            Text("Selecting a project updates the draft projectId, clears stale nodes and loads nodes for that project. You can still edit projectId manually and tap Load project nodes to fetch nodes for the edited id.")
                .font(.caption2)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func projectRow(_ project: ProjectSummary) -> some View {
        let selected = trimmedProjectID == project.projectId
        return Button {
            selectProject(project)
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

    private func selectProject(_ project: ProjectSummary) {
        draft.projectId = project.projectId
        issues = []
        errorMessage = nil
        model.clearNodes()
        Task { await model.loadNodes(projectID: project.projectId) }
    }

    // MARK: - Execution & approval policy

    private var executionSection: some View {
        Section("Execution & approval policy") {
            Picker("Delivery", selection: $draft.deliveryType) {
                ForEach(TaskCreateDraft.deliveryTypeOptions, id: \.self) { value in
                    Text(TaskCreateDraft.deliveryTypeLabel(value)).tag(value)
                }
            }
            .accessibilityLabel("Delivery type")
            Picker("Workspace", selection: $draft.workspaceMode) {
                ForEach(TaskCreateDraft.workspaceModeOptions, id: \.self) { value in
                    Text(TaskCreateDraft.workspaceModeLabel(value)).tag(value)
                }
            }
            .accessibilityLabel("Workspace mode")
            TextField("developmentSession (optional)", text: $draft.developmentSession)
                .font(.system(.callout, design: .monospaced))
                .accessibilityLabel("Development session")
            Text("developmentSession is optional (1–64 letters, digits, '.', '_' or '-', starting with a letter or digit). It is sent only when non-empty and requires code delivery without isolated_copy. Defaults (code / auto / no session / maker-checker off) keep the legacy request shape.")
                .font(.caption2)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            if !trimmedDevelopmentSession.isEmpty,
               draft.deliveryType == "analysis" || draft.workspaceMode == "isolated_copy" {
                Text("Local validation: developmentSession cannot be used with analysis delivery or isolated_copy.")
                    .font(.caption2)
                    .foregroundStyle(.orange)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Toggle("Maker-checker approval", isOn: $draft.makerChecker)
                .accessibilityLabel("Maker-checker approval policy")
            Stepper(value: $draft.requiredApprovals, in: TaskCreateDraft.requiredApprovalsRange) {
                Text("Required approvals: \(draft.requiredApprovals)")
            }
            .disabled(!draft.makerChecker)
            .accessibilityLabel("Required approvals \(draft.requiredApprovals)")
            Text("Maker-checker requires a different authorized approver. Required approvals (1–5) is the positive-decision quorum and applies only while maker-checker is on; turning maker-checker off resets it to 1 and omits approvalPolicy from the request.")
                .font(.caption2)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    // MARK: - Actions

    private func validate() {
        errorMessage = nil
        issues = TaskCreatePlanner.validate(targetedDraft)
        if selectedTool == nil { issues.append(TaskCreatePlanner.targetChanged) }
    }

    private func submit() async {
        errorMessage = nil
        guard !submitting, targetReady else { return }
        let requestDraft = targetedDraft
        let localIssues = TaskCreatePlanner.validate(requestDraft)
        guard localIssues.isEmpty else {
            issues = localIssues
            return
        }
        issues = []
        submitting = true
        defer { submitting = false }
        let result = await model.createTask(requestDraft)
        switch result {
        case .success:
            dismiss()
        case .failure(let message, let goalIssues, let code):
            errorMessage = message
            issues = goalIssues
            if code == "KEY_REUSED" {
                errorMessage = message + " Tap “New client task id”, then create again."
            }
        }
    }
}
