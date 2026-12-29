import NodeClientCore
import SwiftUI

struct TaskDetailView: View {
    @ObservedObject var model: AppModel
    let taskID: String

    @State private var showReviseGoal = false

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 12) {
                if let detail = model.taskDetail, detail.taskId == taskID {
                    detailContent(detail)
                } else if model.isLoadingDetail {
                    HStack(spacing: 8) {
                        ProgressView()
                        Text("Loading task \(taskID)…")
                            .font(.callout)
                            .foregroundStyle(.secondary)
                    }
                    .padding(.vertical, 32)
                    .frame(maxWidth: .infinity)
                } else if let error = model.detailError {
                    errorCard(error)
                } else {
                    ProgressView()
                        .padding(.vertical, 32)
                        .frame(maxWidth: .infinity)
                }
            }
            .padding(16)
        }
        .background(Color.appBackground)
        .navigationTitle(taskID)
        .refreshable {
            await model.refreshDetail(taskID: taskID)
        }
        .task(id: taskID) {
            await model.loadTaskDetail(taskID: taskID)
        }
        .sheet(isPresented: $showReviseGoal) {
            ReviseGoalView(model: model, taskID: taskID)
        }
        .toolbar {
            ToolbarItemGroup(placement: .primaryAction) {
                Button {
                    Task { await model.refreshDetail(taskID: taskID) }
                } label: {
                    Label("Refresh", systemImage: "arrow.clockwise")
                }
                .accessibilityLabel("Refresh task")
                Button {
                    model.openTaskWebClient(
                        taskID: taskID,
                        projectID: model.taskDetail?.taskId == taskID ? model.taskDetail?.projectId : nil,
                        tab: .evidence
                    )
                } label: {
                    Label("Evidence & SOP in Web", systemImage: "doc.text.magnifyingglass")
                }
                .accessibilityLabel("Open task evidence, SOP and outputs in web client")
                Button {
                    model.openWebClient()
                } label: {
                    Label("Open Web Client", systemImage: "safari")
                }
                .accessibilityLabel("Open web client")
            }
        }
    }

    // MARK: - Content

    @ViewBuilder
    private func detailContent(_ detail: TaskDetail) -> some View {
        headerCard(detail)

        if let error = model.detailError {
            NoticeBanner(text: error, tone: .warning)
        }

        guidanceBanner(for: detail)
        if let output = TaskPresentation.outputGuidance(for: detail) {
            Card {
                SectionTitle(title: output.title, systemImage: output.tone.systemImage)
                Text(output.message)
                    .font(.callout)
                    .fixedSize(horizontal: false, vertical: true)
                Button("Check output in Web") {
                    model.openTaskWebClient(taskID: taskID, projectID: detail.projectId, tab: .overview)
                }
                .buttonStyle(.bordered)
            }
        }
        if let apply = OutputApplyPresentation.guidance(for: detail) {
            Card {
                SectionTitle(title: apply.title, systemImage: apply.tone.systemImage)
                Text(apply.message)
                    .font(.callout)
                    .fixedSize(horizontal: false, vertical: true)
                if apply.retryAvailable {
                    Button("Retry apply") {
                        Task { await model.retryOutputApply(taskID: taskID) }
                    }
                    .buttonStyle(.bordered)
                    .disabled(model.outputApplyRetryInFlight)
                }
            }
        }

        if let outcome = model.decisionBanner {
            decisionBanner(outcome)
        }
        if let outcome = model.goalBanner {
            NoticeBanner(
                text: "\(outcome.title): \(outcome.message)",
                tone: outcome.tone,
                onDismiss: { model.dismissGoalBanner() }
            )
        }
        if let outcome = model.controlBanner {
            NoticeBanner(
                text: "\(outcome.title): \(outcome.message)",
                tone: outcome.tone,
                onDismiss: { model.dismissControlBanner() }
            )
        }
        if let error = model.actionError {
            actionErrorBanner(error)
        }
        if let notice = model.notice {
            NoticeBanner(text: notice.message, tone: notice.tone, onDismiss: { model.dismissNotice() })
        }

        // Prior-run advisory handoff (Q1 latestHandoff); hidden when absent.
        RunHandoffCard(task: detail)
        TaskControlCard(model: model, task: detail)
        SteerCard(model: model, task: detail)
        TakeoverCard(model: model, task: detail)
        controlSection(detail)
        approvalsSection(detail)
        goalSection(detail)
        ContextAuditSection(model: model, taskID: taskID)
        webClientNote(detail)
    }

    private func headerCard(_ detail: TaskDetail) -> some View {
        Card {
            VStack(alignment: .leading, spacing: 8) {
                HStack(alignment: .center, spacing: 8) {
                    Text(detail.taskId)
                        .font(.headline)
                        .textSelection(.enabled)
                    PhaseBadge(phase: detail.phase)
                    Spacer(minLength: 4)
                    Text("goal v\(detail.goalVersion) · rev \(detail.rev)")
                        .font(.caption.weight(.medium))
                        .foregroundStyle(.secondary)
                }
                Text("Updated \(ViewFormatting.time(model.detailUpdatedAt))")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                VStack(alignment: .leading, spacing: 4) {
                    InfoRow(label: "Project", value: detail.projectId)
                    InfoRow(label: "Creator", value: detail.creator.isEmpty ? "—" : detail.creator)
                    InfoRow(label: "Client task id", value: detail.clientTaskId.isEmpty ? "—" : detail.clientTaskId, monospaced: true)
                    InfoRow(label: "Phase", value: detail.phase)
                    InfoRow(label: "Goal version", value: detail.goalVersion)
                    InfoRow(label: "Task rev", value: detail.rev)
                    InfoRow(label: "Current run", value: detail.currentRunId ?? "none")
                    InfoRow(label: "Run epoch", value: detail.currentRunEpoch ?? "—")
                    InfoRow(label: "Current run node", value: detail.currentRunNodeId ?? "—")
                    InfoRow(label: "Delivery", value: TaskPresentation.deliveryText(detail.deliveryType))
                    InfoRow(label: "Workspace", value: TaskPresentation.workspaceText(detail.workspaceMode))
                    InfoRow(label: "Session", value: TaskPresentation.sessionText(detail.developmentSession), monospaced: true)
                }
            }
        }
    }

    private func guidanceBanner(for detail: TaskDetail) -> some View {
        let guidance = TaskPresentation.guidance(for: detail)
        return NoticeBanner(
            text: "\(guidance.title): \(guidance.message)",
            tone: guidance.tone
        )
    }

    private func decisionBanner(_ outcome: DecisionOutcome) -> some View {
        NoticeBanner(
            text: "\(outcome.title): \(outcome.message)",
            tone: outcome.tone,
            onDismiss: { model.dismissDecisionBanner() }
        )
    }

    private func actionErrorBanner(_ error: AppModel.ActionError) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            NoticeBanner(
                text: [error.title, error.message, error.hint].compactMap { $0 }.joined(separator: " — "),
                tone: .error,
                onDismiss: { model.dismissActionError() }
            )
        }
    }

    private func errorCard(_ message: String) -> some View {
        Card {
            VStack(alignment: .leading, spacing: 8) {
                SectionTitle(title: "Could not load task", systemImage: "exclamationmark.triangle")
                Text(message)
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                Button {
                    Task { await model.loadTaskDetail(taskID: taskID) }
                } label: {
                    Label("Retry", systemImage: "arrow.clockwise")
                }
                .buttonStyle(.borderedProminent)
            }
        }
    }

    // MARK: - Latest control

    private func controlSection(_ detail: TaskDetail) -> some View {
        Card {
            SectionTitle(title: "Latest control", systemImage: "stop.circle")
            if let control = detail.latestControlCommand {
                if let summary = TaskPresentation.controlSummary(for: detail) {
                    HStack(alignment: .top, spacing: 8) {
                        Image(systemName: summary.tone.systemImage)
                            .foregroundStyle(summary.tone.color)
                        VStack(alignment: .leading, spacing: 3) {
                            Text(summary.headline)
                                .font(.callout.weight(.semibold))
                                .foregroundStyle(summary.tone.color)
                            if let text = summary.detail {
                                Text(text)
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                        }
                    }
                    .padding(10)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .fill(summary.tone.color.opacity(0.10))
                    )
                }
                VStack(alignment: .leading, spacing: 4) {
                    InfoRow(label: "Command", value: control.commandId, monospaced: true)
                    InfoRow(label: "Kind", value: "\(control.kind) (\(TaskPresentation.controlKindLabel(control.kind)))")
                    if control.kind == SteerPlanner.kind,
                       let display = SteerPlanner.boundedInstructionDisplay(control.instruction, maxCharacters: 240) {
                        InfoRow(
                            label: "Instruction",
                            value: display.text + (display.truncated ? " (\(display.originalLength) characters total; bounded)" : "")
                        )
                    }
                    InfoRow(label: "Status", value: control.status)
                    InfoRow(label: "Expected phase", value: control.expectedPhase ?? "—")
                    InfoRow(label: "Run / epoch", value: "\(control.runId ?? "—") / \(control.epoch ?? "—")")
                    InfoRow(label: "Target node", value: control.targetNodeId ?? "—")
                    InfoRow(label: "Claimed by", value: control.claimedBy ?? "—")
                    if let receipt = control.nativeReceipt {
                        InfoRow(label: "Receipt", value: TaskPresentation.controlReceiptText(receipt).isEmpty ? "—" : TaskPresentation.controlReceiptText(receipt))
                        if let reason = receipt.reason, !reason.isEmpty {
                            InfoRow(label: "Receipt reason", value: reason)
                        }
                    }
                    InfoRow(label: "Created", value: control.createdAt ?? "—", monospaced: true)
                    InfoRow(label: "Updated", value: control.updatedAt ?? "—", monospaced: true)
                }
            } else {
                Text("No control command for this task. Stop/cancel/replan controls are issued from the web client.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Text("HTTP 202 only queues a control. STOPPING becomes CANCELLED only after the node returns an APPLIED receipt; UNSUPPORTED/REJECTED/UNKNOWN leave the task STOPPING.")
                .font(.caption2)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    // MARK: - Approvals

    private func approvalsSection(_ detail: TaskDetail) -> some View {
        Card {
            HStack {
                SectionTitle(title: "Approvals", systemImage: "checklist")
                Spacer()
                let pending = TaskPresentation.pendingApprovals(in: detail.approvals)
                if !pending.isEmpty {
                    ToneBadge(text: "\(pending.count) pending", tone: pending.contains(where: \.isExecutable) ? .pending : .warning)
                }
            }
            if detail.approvals.isEmpty {
                Text("No approvals for this task yet. CORRECTION and FINAL approvals appear here when the node requests a human decision.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(sortedApprovals(detail.approvals)) { approval in
                        ApprovalCardView(model: model, approval: approval, taskRev: detail.rev)
                    }
                }
            }
        }
    }

    private func sortedApprovals(_ approvals: [Approval]) -> [Approval] {
        approvals.sorted { lhs, rhs in
            if lhs.isPending != rhs.isPending {
                return lhs.isPending
            }
            if lhs.isExecutable != rhs.isExecutable {
                return lhs.isExecutable
            }
            let leftPriority = TaskPresentation.approvalKindPriority(lhs.kind)
            let rightPriority = TaskPresentation.approvalKindPriority(rhs.kind)
            if leftPriority != rightPriority {
                return leftPriority < rightPriority
            }
            return (lhs.remainingSeconds ?? Int.max) < (rhs.remainingSeconds ?? Int.max)
        }
    }

    // MARK: - Goal

    private func goalSection(_ detail: TaskDetail) -> some View {
        let goal = detail.goal
        let canRevise = GoalRevisionPlanner.canRevise(task: detail)
        return Card {
            HStack(spacing: 8) {
                SectionTitle(title: "Goal", systemImage: "target")
                Spacer()
                if canRevise {
                    Button {
                        showReviseGoal = true
                    } label: {
                        Label("Revise Goal (P3)", systemImage: "square.and.pencil")
                            .font(.caption.weight(.semibold))
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(model.goalRevisionInFlight || model.controlInFlight != nil || model.decisionInFlight != nil)
                    .accessibilityHint("Opens the P3 goal revision editor for this HOLDING or WAITING_DECISION task")
                }
            }
            if !canRevise {
                Text("Goal revision (P3) is available in HOLDING or WAITING_DECISION (current phase \(detail.phase)).")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let goal {
                VStack(alignment: .leading, spacing: 8) {
                    Text(goal.instructionRef)
                        .font(.callout)
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                    InfoRow(label: "Acceptance", value: goal.acceptanceRefs.isEmpty ? "—" : goal.acceptanceRefs.joined(separator: ", "))
                    InfoRow(label: "Source refs", value: goal.sourceRefs.map { ref in ref.locator.map { "\(ref.ref)#\($0)" } ?? ref.ref }.joined(separator: ", "))
                    if let sopRef = goal.sopRef, !sopRef.isEmpty {
                        InfoRow(label: "SOP ref", value: sopRef)
                    }
                    if let digest = goal.digest, !digest.isEmpty {
                        InfoRow(label: "Digest", value: ViewFormatting.shortDigest(digest), monospaced: true)
                    }
                    if !goal.allow.isEmpty {
                        clauseGroup(title: "Allow", clauses: goal.allow, color: .green)
                    }
                    if !goal.deny.isEmpty {
                        clauseGroup(title: "Deny", clauses: goal.deny, color: .red)
                    }
                }
            } else {
                Text("The task detail did not include a goal.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
    }

    private func clauseGroup(title: String, clauses: [GoalClause], color: Color) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("\(title) clauses (\(clauses.count))")
                .font(.caption.weight(.semibold))
                .foregroundStyle(color)
            ForEach(Array(clauses.enumerated()), id: \.offset) { _, clause in
                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: 6) {
                        Text(clause.clauseId)
                            .font(.caption.weight(.semibold))
                        Text("\(clause.action) \(clause.objectRef)")
                            .font(.system(.caption, design: .monospaced))
                            .lineLimit(2)
                    }
                    Text("\(clause.subject) · \(clause.polarity)\(clause.phase.map { " · \($0)" } ?? "")\(clause.verification.map { " · \($0)" } ?? "")")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                    if !clause.conditions.isEmpty {
                        Text("Conditions: \(clause.conditions.joined(separator: "; "))")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                    }
                    if !clause.exceptions.isEmpty {
                        Text("Exceptions: \(clause.exceptions.joined(separator: "; "))")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                    }
                }
                .padding(8)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .fill(color.opacity(0.06))
                )
            }
        }
    }

    private func webClientNote(_ detail: TaskDetail) -> some View {
        Card {
            VStack(alignment: .leading, spacing: 8) {
                SectionTitle(title: "Still web-only", systemImage: "safari")
                Text("Full Q9/Q10/Q13 evidence views (Evidence & SOP), outputs/landing, the scenario-pack wizard, Hold (P5), pairing/device management, task/run event timelines, raw evidence inspection and raw context-manifest contents remain in the web client. Project write-back status, bounded conflict paths and explicit Retry apply are shown above. The button below opens this task directly on the Evidence & SOP tab (?project=…&task=…&tab=evidence) at \(model.baseURLString); Open Web Client opens the web client root. Approval workspace previews, run handoff summaries (Q1 latestHandoff), same-node AND cross-node takeover (P6: online target-node picker, workspace bundle relay progress via Q1 latestTakeover), P3 goal revision, P4 stop/cancel/replan (including STOPPING retry), active-turn steer (STEER_RUN), Q6 context audit summaries and delivery/workspace/session metadata are available here. Cross-node takeover never displays bundle/archive bytes or workspace contents; handoff context appears after the target node claims the new run.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                Button {
                    model.openTaskWebClient(taskID: taskID, projectID: detail.projectId, tab: .evidence)
                } label: {
                    Label("Open Evidence & SOP in Web", systemImage: "doc.text.magnifyingglass")
                }
                .buttonStyle(.borderedProminent)
                .accessibilityLabel("Open task evidence, SOP and outputs in web client")
                Button {
                    model.openWebClient()
                } label: {
                    Label("Open Web Client", systemImage: "safari")
                }
            }
        }
    }
}
