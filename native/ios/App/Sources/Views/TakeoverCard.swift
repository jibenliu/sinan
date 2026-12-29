import NodeClientCore
import SwiftUI

/// P6 explicit run takeover card: same-node workspace fork or cross-node
/// workspace-bundle relay via the coordinator.
///
/// - Target picker: "Same node — fork workspace" (default) plus other project
///   nodes from `GET /projects/{project}/nodes`, excluding the current run
///   node (`currentRunNodeId`, falling back to `latestTakeover.sourceNodeId`),
///   with online/lastSeen status; offline nodes are disabled. A nodes fetch
///   failure keeps same-node takeover usable and offers Refresh nodes; no
///   other nodes / current-only states are explained.
/// - Cross-node requests include `targetNodeId`; same-node requests keep the
///   original 4-field body and key. The confirmation text adapts to the
///   selected target and explains export → relay → import, EXPORT_PENDING →
///   READY → CLAIMED progress, and fail-closed BLOCKED.
/// - Progress comes from Q1 `latestTakeover` (or the local 202 tracker until
///   Q1 reports the same takeoverId). EXPORT_PENDING/READY/CLAIMED are never
///   task completion; FAILED+BLOCKED is read-only; archive bytes are never
///   requested or rendered.
struct TakeoverCard: View {
    @ObservedObject var model: AppModel
    let task: TaskDetail

    @State private var selectedTargetID = ""
    @State private var confirmOpen = false
    @State private var confirmed = false
    @State private var reason = ""
    @State private var localError: String?
    @State private var pendingSnapshot: PendingSnapshot?

    private struct PendingSnapshot: Equatable {
        let rev: String
        let runID: String
        let epoch: String
        let phase: String
        let sourceNodeID: String
        let targetNodeID: String?
        let targetNode: TakeoverTargetNode?
    }

    var body: some View {
        let availability = TakeoverPlanner.availability(for: task)
        let tracker = model.trackedTakeover?.taskID == task.taskId ? model.trackedTakeover : nil
        let latest = availability.latestTakeover
        let malformedReason = malformedReason(availability.latestTakeoverResult)
        if availability.isVisible || tracker != nil || model.takeoverError != nil {
            card(
                availability: availability,
                tracker: tracker,
                latest: latest,
                malformedReason: malformedReason
            )
            .task(id: nodeLoadKey(availability: availability)) {
                if availability.safePhase || availability.hasLatestTakeover {
                    await model.ensureTakeoverNodes(projectID: projectID)
                }
            }
            .onChange(of: task.rev) { _, _ in invalidateConfirmationIfNeeded() }
            .onChange(of: task.phase) { _, _ in invalidateConfirmationIfNeeded() }
            .onChange(of: task.currentRunId) { _, _ in invalidateConfirmationIfNeeded() }
            .onChange(of: task.currentRunEpoch) { _, _ in invalidateConfirmationIfNeeded() }
            .onChange(of: model.takeoverError) { _, error in
                if error?.code == "TARGET_NODE_UNAVAILABLE" {
                    selectedTargetID = ""
                    confirmOpen = false
                    pendingSnapshot = nil
                    confirmed = false
                    localError = nil
                }
            }
            .onChange(of: directorySignature) { _, _ in
                let directory = model.takeoverDirectory(for: task)
                if !selectedTargetID.isEmpty, directory.normalizedSelection(selectedTargetID) == nil {
                    selectedTargetID = ""
                    if confirmOpen {
                        confirmOpen = false
                        pendingSnapshot = nil
                        confirmed = false
                        localError = "The selected target node is no longer available (offline or removed). Reopen takeover and retry."
                    }
                }
            }
        }
    }

    // MARK: - Card

    @ViewBuilder
    private func card(
        availability: TakeoverAvailability,
        tracker: TakeoverTracker?,
        latest: LatestTakeoverState?,
        malformedReason: String?
    ) -> some View {
        let directory = model.takeoverDirectory(for: task)
        let effectiveSelection = effectiveSelection(directory)
        let selectedNode = effectiveSelection.isEmpty ? nil : directory.node(for: effectiveSelection)
        let otherActionBusy = model.controlInFlight != nil
            || model.steerInFlight
            || model.goalRevisionInFlight
            || model.decisionInFlight != nil
            || model.isCreating
        let busy = otherActionBusy || model.takeoverInFlight
        // Progress source: Q1 latestTakeover when there is no tracker, or when a
        // cross-node tracker's takeoverId matches Q1. A same-node tracker keeps
        // the queued wording (ignoring historical cross-node progress). A
        // cross-node tracker with no matching Q1 yet shows the queued tracker.
        let displayProgress: LatestTakeoverState? = {
            guard let latest else { return nil }
            if let tracker {
                if tracker.isCrossNode, latest.takeoverID == tracker.takeoverID {
                    return latest
                }
                return nil
            }
            return latest
        }()
        let displayTracker: TakeoverTracker? = {
            guard let tracker else { return nil }
            if displayProgress != nil { return nil }
            return tracker
        }()
        let showMalformed = malformedReason != nil
            && displayProgress == nil
            && (tracker == nil || tracker?.isCrossNode == true)
        let selectionEnabled = availability.safePhase
            && availability.runId != nil
            && availability.epoch != nil
            && !busy
            && !confirmOpen
            && tracker == nil
            && !availability.takeoverInProgress
        let canStart = availability.canTakeover
            && !busy
            && tracker == nil
            && displayTracker == nil
            && !availability.takeoverInProgress
        let state: (tone: PresentationTone, text: String) = {
            if displayProgress != nil {
                return (availability.stateTone, availability.stateText)
            }
            if displayTracker != nil {
                return (.pending, displayTracker?.stateText ?? availability.stateText)
            }
            if model.takeoverInFlight {
                return (.pending, "Submitting takeover — awaiting server response. Not complete until the target/node claims the new run.")
            }
            if otherActionBusy {
                return (.pending, "Takeover is disabled while another task action is in flight; stop/cancel/P3/P4 remain usable.")
            }
            return (availability.stateTone, availability.stateText)
        }()

        Card {
            HStack(spacing: 8) {
                SectionTitle(title: "Takeover (P6, same or cross-node)", systemImage: "arrow.triangle.2.circlepath")
                Spacer(minLength: 4)
                ToneBadge(text: displayProgress != nil ? "cross-node progress" : "target picker", tone: .neutral)
                if model.takeoverInFlight {
                    HStack(spacing: 6) {
                        ProgressView()
                            .controlSize(.small)
                        Text("Submitting…")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
            }

            Text(availability.hint)
                .font(.caption2)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)

            NoticeBanner(text: state.text, tone: state.tone)

            if availability.safePhase {
                targetPicker(
                    availability: availability,
                    directory: directory,
                    effectiveSelection: effectiveSelection,
                    selectedNode: selectedNode,
                    selectionEnabled: selectionEnabled
                )
            } else {
                Text("Takeover target selection and confirmation are only available in HOLDING, WAITING_DECISION or AWAITING_ACCEPTANCE. Stop or cancel an active turn first.")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if let displayProgress {
                takeoverProgressView(displayProgress)
            }
            if let displayTracker {
                trackedTakeoverView(displayTracker)
            }
            if showMalformed, let malformedReason {
                NoticeBanner(
                    text: "Takeover progress unavailable: malformed latestTakeover data (\(malformedReason)). No takeover fields are shown; task and handoff controls are unaffected.",
                    tone: .warning
                )
            }
            if let error = model.takeoverError {
                NoticeBanner(
                    text: [error.title, error.message, error.hint]
                        .compactMap { $0 }
                        .filter { !$0.isEmpty }
                        .joined(separator: " — "),
                    tone: .error,
                    onDismiss: { model.dismissTakeoverError() }
                )
            }
            if let localError {
                NoticeBanner(
                    text: localError,
                    tone: .warning,
                    onDismiss: { self.localError = nil }
                )
            }

            if availability.safePhase {
                if confirmOpen, let snapshot = pendingSnapshot {
                    confirmationView(snapshot: snapshot)
                } else {
                    HStack(spacing: 8) {
                        Button {
                            openConfirmation(availability: availability, directory: directory)
                        } label: {
                            Label(
                                effectiveSelection.isEmpty ? "Take over run (same node)" : "Take over run (cross-node)",
                                systemImage: "arrow.triangle.2.circlepath"
                            )
                            .font(.callout.weight(.semibold))
                        }
                        .buttonStyle(.borderedProminent)
                        .disabled(!canStart || confirmOpen)
                        Spacer(minLength: 0)
                    }
                    if let busyReason = disabledReason(
                        availability: availability,
                        directory: directory,
                        tracker: tracker,
                        displayTracker: displayTracker,
                        busy: busy,
                        otherActionBusy: otherActionBusy
                    ) {
                        Text(busyReason)
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }

            Text("HTTP 202 only queues a new run/thread (same-node fork) or the EXPORT_WORKSPACE relay command (cross-node); the task becomes QUEUED, not done, cancelled or approved. The run handoff card appears after the target/node claims the new run. Cross-node progress moves EXPORT_PENDING → READY → CLAIMED; export/import/claim failures block the task fail-closed. Bundle bytes and archives are never shown.")
                .font(.caption2)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    // MARK: - Target picker

    @ViewBuilder
    private func targetPicker(
        availability: TakeoverAvailability,
        directory: TakeoverNodeDirectory,
        effectiveSelection: String,
        selectedNode: TakeoverTargetNode?,
        selectionEnabled: Bool
    ) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Text("Target node")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)
                if model.isLoadingTakeoverNodes {
                    ProgressView()
                        .controlSize(.small)
                    Text("Loading project nodes…")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
                Spacer(minLength: 4)
                Button {
                    Task { await model.refreshTakeoverNodes(for: task) }
                } label: {
                    Label("Refresh nodes", systemImage: "arrow.clockwise")
                        .font(.caption)
                }
                .buttonStyle(.bordered)
                .disabled(
                    !availability.safePhase
                        || model.isLoadingTakeoverNodes
                        || model.takeoverInFlight
                        || confirmOpen
                )
            }

            if let nodesError = directory.nodesErrorText {
                NoticeBanner(text: nodesError, tone: .warning)
            }

            VStack(alignment: .leading, spacing: 5) {
                targetRow(
                    title: "Same node — fork workspace",
                    subtitle: "Node \(directory.sourceNodeDisplay) forks the workspace via handoff (no workspace bundle relay).",
                    statusText: nil,
                    statusTone: .neutral,
                    selected: effectiveSelection.isEmpty,
                    enabled: selectionEnabled,
                    identifier: "same-node"
                ) {
                    selectTarget("", directory: directory)
                }
                ForEach(directory.otherNodes) { node in
                    targetRow(
                        title: "Target node \(node.nodeID) — workspace bundle transfer",
                        subtitle: "\(node.statusLabel) · last seen \(node.lastSeen)\(node.capabilityRef.isEmpty ? "" : " · capability \(node.capabilityRef)")",
                        statusText: node.online == true ? "online" : (node.online == false ? "offline" : "status unknown"),
                        statusTone: node.online == true ? .success : (node.online == false ? .error : .pending),
                        selected: effectiveSelection == node.nodeID,
                        enabled: selectionEnabled && node.isSelectable,
                        identifier: node.nodeID
                    ) {
                        selectTarget(node.nodeID, directory: directory)
                    }
                }
            }
            .padding(8)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .fill(Color.appBackground.opacity(0.65))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .strokeBorder(Color.appSeparator.opacity(0.35), lineWidth: 1)
            )

            Text(directory.selectionInfo(selectedTargetID: effectiveSelection))
                .font(.caption2)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            if let truncated = directory.truncatedNote {
                Text(truncated)
                    .font(.caption2)
                    .foregroundStyle(.orange)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let selectedNode, effectiveSelection == selectedNode.nodeID, !selectedNode.isSelectable {
                Text("Target node \(selectedNode.nodeID) is offline; choose an online target node or keep the same-node fork.")
                    .font(.caption2)
                    .foregroundStyle(Color.orange)
            }
        }
    }

    @ViewBuilder
    private func targetRow(
        title: String,
        subtitle: String,
        statusText: String?,
        statusTone: PresentationTone,
        selected: Bool,
        enabled: Bool,
        identifier: String,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            HStack(alignment: .top, spacing: 8) {
                Image(systemName: selected ? "largecircle.fill.circle" : "circle")
                    .foregroundStyle(enabled ? (selected ? Color.accentColor : Color.secondary) : Color.secondary.opacity(0.5))
                VStack(alignment: .leading, spacing: 2) {
                    Text(title)
                        .font(.caption.weight(.medium))
                        .foregroundStyle(enabled ? Color.primary : Color.secondary)
                        .multilineTextAlignment(.leading)
                        .fixedSize(horizontal: false, vertical: true)
                    Text(subtitle)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.leading)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 4)
                if let statusText {
                    ToneBadge(text: statusText, tone: statusTone)
                }
            }
            .padding(7)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .fill(selected ? Color.accentColor.opacity(0.08) : Color.clear)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(!enabled)
        .accessibilityIdentifier("takeover-target-\(identifier)")
        .accessibilityLabel("\(title). \(subtitle)")
        .accessibilityAddTraits(selected ? .isSelected : [])
    }

    // MARK: - Progress / tracked state

    @ViewBuilder
    private func takeoverProgressView(_ state: LatestTakeoverState) -> some View {
        let warnings = TakeoverPlanner.progressWarnings(for: state, taskID: task.taskId)
        let progressTone: PresentationTone = state.stateLabel == "FAILED" ? .error : (state.stateKnown ? .pending : .warning)
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                ToneBadge(text: state.stateLabel, tone: progressTone)
                Text(state.title)
                    .font(.callout.weight(.semibold))
                    .foregroundStyle(progressTone.color)
                Spacer(minLength: 4)
                Text("latestTakeover (Q1, read-only)")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
            Text(TakeoverPlanner.progressText(for: state, taskPhase: task.phase))
                .font(.caption)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)
            VStack(alignment: .leading, spacing: 3) {
                InfoRow(label: "takeoverId", value: state.takeoverID, monospaced: true)
                if state.taskID != "—" {
                    InfoRow(label: "taskId", value: state.taskID, monospaced: true)
                }
                InfoRow(label: "state", value: state.stateLabel, monospaced: true)
                InfoRow(label: "fromRun", value: "\(state.fromRunID) (epoch \(state.fromEpoch), goal v\(state.fromGoalVersion))", monospaced: true)
                InfoRow(label: "source → target", value: "\(state.sourceNodeID) → \(state.targetNodeID)", monospaced: true)
                InfoRow(label: "exportCommandId", value: state.exportCommandID, monospaced: true)
                InfoRow(label: "startCommandId", value: state.startCommandID, monospaced: true)
                InfoRow(label: "toRunId", value: state.toRunID, monospaced: true)
                InfoRow(label: "bundleDigest", value: state.bundleDigest, monospaced: true)
                InfoRow(label: "bundleSize", value: state.bundleSizeText, monospaced: true)
                if state.errorText != "—" {
                    InfoRow(label: "error", value: state.errorText)
                }
                if state.reason != "—" {
                    InfoRow(label: "reason", value: state.reason)
                }
                InfoRow(label: "createdAt", value: state.createdAt, monospaced: true)
                InfoRow(label: "updatedAt", value: state.updatedAt, monospaced: true)
            }
            if !warnings.isEmpty {
                VStack(alignment: .leading, spacing: 3) {
                    Text("Takeover progress notices")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(.orange)
                    ForEach(Array(warnings.enumerated()), id: \.offset) { _, warning in
                        Text("• \(warning)")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            Text("Read-only metadata: no archive/bundle bytes, workspace contents or manifests are shown. EXPORT_PENDING/READY/CLAIMED are not task completion or approval; the handoff card appears after the target claims the new run.")
                .font(.caption2)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(9)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 9, style: .continuous)
                .fill(progressTone.color.opacity(0.07))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 9, style: .continuous)
                .strokeBorder(progressTone.color.opacity(0.25), lineWidth: 1)
        )
    }

    @ViewBuilder
    private func trackedTakeoverView(_ tracker: TakeoverTracker) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 6) {
                ToneBadge(text: tracker.stateLabel, tone: .pending)
                Text(tracker.isCrossNode ? "Takeover queued — awaiting workspace relay and target claim" : "Takeover queued — awaiting new run")
                    .font(.callout.weight(.semibold))
                    .foregroundStyle(PresentationTone.pending.color)
                Spacer(minLength: 4)
                Text("not complete")
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(.secondary)
            }
            Text(tracker.queuedMessage)
                .font(.caption)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)
            VStack(alignment: .leading, spacing: 3) {
                InfoRow(label: "fromRunId", value: tracker.fromRunID, monospaced: true)
                if !tracker.fromEpoch.isEmpty {
                    InfoRow(label: "fromEpoch", value: tracker.fromEpoch, monospaced: true)
                }
                if tracker.isCrossNode {
                    InfoRow(label: "sourceNodeId", value: tracker.sourceNodeDisplay, monospaced: true)
                }
                InfoRow(label: tracker.isCrossNode ? "targetNodeId" : "targetNodeId", value: tracker.targetNodeDisplay, monospaced: true)
                InfoRow(label: tracker.isCrossNode ? "exportCommandId" : "commandId", value: tracker.commandID, monospaced: true)
                if let takeoverID = tracker.takeoverID {
                    InfoRow(label: "takeoverId", value: takeoverID, monospaced: true)
                }
                InfoRow(label: "taskRev", value: tracker.taskRev, monospaced: true)
                InfoRow(label: "goalVersion", value: tracker.goalVersion)
                InfoRow(label: "reason", value: tracker.reasonDisplay)
            }
            Text("Tracked from the 202 response; not an optimistic completion. Auto-refresh clears this state when Q1 reports the matching latestTakeover takeoverId, the new run/handoff appears, or the task leaves QUEUED.")
                .font(.caption2)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(9)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 9, style: .continuous)
                .fill(Color.orange.opacity(0.07))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 9, style: .continuous)
                .strokeBorder(Color.orange.opacity(0.25), lineWidth: 1)
        )
    }

    // MARK: - Confirmation

    @ViewBuilder
    private func confirmationView(snapshot: PendingSnapshot) -> some View {
        let confirmationText = TakeoverPlanner.confirmationText(
            task: task,
            runID: snapshot.runID,
            epoch: snapshot.epoch,
            sourceNodeID: snapshot.sourceNodeID,
            targetNodeID: snapshot.targetNodeID,
            targetNode: snapshot.targetNode
        )
        let count = SafeDisplayText.scalarCount(reason)
        let isCross = snapshot.targetNodeID != nil
        VStack(alignment: .leading, spacing: 8) {
            Text(isCross ? "Confirm cross-node takeover" : "Confirm same-node takeover")
                .font(.callout.weight(.semibold))
            Text(confirmationText)
                .font(.caption)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)
                .padding(9)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .fill(Color.appBackground.opacity(0.75))
                )

            Button {
                confirmed.toggle()
                localError = nil
            } label: {
                HStack(alignment: .top, spacing: 8) {
                    Image(systemName: confirmed ? "checkmark.square.fill" : "square")
                        .foregroundStyle(confirmed ? Color.accentColor : Color.secondary)
                    Text(
                        isCross
                            ? "I understand this closes the current run, supersedes pending approvals and expires in-flight controls; a CROSS-NODE workspace bundle relay is queued from the source node to target node \(snapshot.targetNodeID ?? "?") and the task becomes QUEUED (not complete)."
                            : "I understand this closes the current run, supersedes pending approvals and expires in-flight controls; a NEW run/thread is queued on the same node and the task becomes QUEUED (not complete)."
                    )
                    .font(.caption)
                    .multilineTextAlignment(.leading)
                    .fixedSize(horizontal: false, vertical: true)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .buttonStyle(.plain)
            .disabled(model.takeoverInFlight)

            HStack(spacing: 6) {
                Text("Takeover reason")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)
                Spacer()
                Text("\(count) / \(TakeoverPlanner.maxReasonChars)")
                    .font(.caption2.monospacedDigit())
                    .foregroundStyle(count > TakeoverPlanner.maxReasonChars ? Color.red : Color.secondary)
            }
            TextField("Takeover reason (required; 1–1000 characters)", text: $reason, axis: .vertical)
                .lineLimit(2...4)
                .disabled(model.takeoverInFlight)
                .onChange(of: reason) { _, _ in
                    if localError != nil { localError = nil }
                }
            Text("The reason is trimmed and sent as the audit reason (1–1000 code points, no NUL). It is not the goal; the goal and goal version stay unchanged.")
                .font(.caption2)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)

            HStack(spacing: 8) {
                Button("Cancel") {
                    closeConfirmation()
                }
                .buttonStyle(.bordered)
                .disabled(model.takeoverInFlight)
                Button {
                    Task { await send(snapshot: snapshot) }
                } label: {
                    Label(isCross ? "Confirm cross-node takeover" : "Confirm takeover", systemImage: "checkmark.circle")
                        .font(.callout.weight(.semibold))
                }
                .buttonStyle(.borderedProminent)
                .tint(.orange)
                .disabled(model.takeoverInFlight)
                Spacer(minLength: 0)
            }
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(Color.orange.opacity(0.06))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(Color.orange.opacity(0.35), lineWidth: 1)
        )
    }

    // MARK: - Actions

    private func selectTarget(_ nodeID: String, directory: TakeoverNodeDirectory) {
        guard !confirmOpen, !model.takeoverInFlight else { return }
        localError = nil
        if nodeID.isEmpty {
            selectedTargetID = ""
            return
        }
        selectedTargetID = directory.normalizedSelection(nodeID) ?? ""
    }

    private func openConfirmation(availability: TakeoverAvailability, directory: TakeoverNodeDirectory) {
        guard availability.canTakeover, let runID = availability.runId, let epoch = availability.epoch else {
            localError = "Takeover is not available in the current task state. Refresh the task and retry."
            return
        }
        let targetID = effectiveSelection(directory)
        let target = targetID.isEmpty ? nil : directory.node(for: targetID)
        localError = nil
        model.dismissTakeoverError()
        pendingSnapshot = PendingSnapshot(
            rev: availability.expectedRev,
            runID: runID,
            epoch: epoch,
            phase: availability.phase,
            sourceNodeID: availability.sourceNodeID,
            targetNodeID: targetID.isEmpty ? nil : targetID,
            targetNode: target
        )
        selectedTargetID = targetID
        confirmed = false
        reason = ""
        confirmOpen = true
    }

    private func closeConfirmation() {
        confirmOpen = false
        pendingSnapshot = nil
        confirmed = false
        localError = nil
    }

    private func invalidateConfirmationIfNeeded() {
        guard confirmOpen, let snapshot = pendingSnapshot else { return }
        let current = PendingSnapshot(
            rev: task.rev,
            runID: task.currentRunId ?? "",
            epoch: TaskControlPlanner.runEpoch(for: task) ?? "",
            phase: task.phase,
            sourceNodeID: TakeoverPlanner.sourceNodeID(for: task),
            targetNodeID: snapshot.targetNodeID,
            targetNode: snapshot.targetNode
        )
        if current.rev != snapshot.rev
            || current.runID != snapshot.runID
            || current.epoch != snapshot.epoch
            || current.phase != snapshot.phase
            || current.sourceNodeID != snapshot.sourceNodeID {
            confirmOpen = false
            pendingSnapshot = nil
            confirmed = false
            localError = "The task state changed while the takeover confirmation was open. Reopen takeover and retry."
            return
        }
        if let target = snapshot.targetNodeID {
            let directory = model.takeoverDirectory(for: task)
            if directory.normalizedSelection(target) != target {
                confirmOpen = false
                pendingSnapshot = nil
                confirmed = false
                localError = "The selected target node is no longer available (offline or removed). Reopen takeover and retry."
            }
        }
    }

    private func send(snapshot: PendingSnapshot) async {
        localError = nil
        guard confirmed else {
            localError = "Confirm the takeover checkbox before sending; no takeover was queued."
            return
        }
        let validation = TakeoverPlanner.validateReason(reason)
        if let error = validation.error {
            localError = error
            return
        }
        let result = await model.submitTakeover(
            taskID: task.taskId,
            reason: reason,
            confirmed: confirmed,
            targetNodeID: snapshot.targetNodeID,
            targetNode: snapshot.targetNode
        )
        if case .success = result {
            confirmOpen = false
            pendingSnapshot = nil
            confirmed = false
            reason = ""
            localError = nil
        }
    }

    // MARK: - Helpers

    private var projectID: String {
        task.projectId.isEmpty ? (model.activeConfiguration?.projectID ?? "") : task.projectId
    }

    private func nodeLoadKey(availability: TakeoverAvailability) -> String {
        "\(task.taskId)|\(projectID)|\(availability.safePhase)|\(availability.hasLatestTakeover)"
    }

    private var directorySignature: String {
        let directory = model.takeoverDirectory(for: task)
        let nodes = directory.nodes.map { "\($0.nodeID):\($0.online.map { $0 ? "1" : "0" } ?? "?")" }.joined(separator: ",")
        return "\(directory.projectID)|\(directory.sourceNodeID)|\(nodes)|\(directory.loading)|\(directory.error ?? "")"
    }

    private func effectiveSelection(_ directory: TakeoverNodeDirectory) -> String {
        guard !selectedTargetID.isEmpty else { return "" }
        return directory.normalizedSelection(selectedTargetID) ?? ""
    }

    private func disabledReason(
        availability: TakeoverAvailability,
        directory: TakeoverNodeDirectory,
        tracker: TakeoverTracker?,
        displayTracker: TakeoverTracker?,
        busy: Bool,
        otherActionBusy: Bool
    ) -> String? {
        if tracker != nil { return "Takeover already queued; awaiting authoritative progress/new run." }
        if otherActionBusy { return "Another task action is in flight; takeover is disabled until it finishes." }
        if model.takeoverInFlight { return "Takeover request in flight." }
        if availability.takeoverInProgress {
            return "A cross-node takeover is already in progress (\(availability.progressState)); wait for READY/CLAIMED or FAILED."
        }
        if !availability.safePhase { return nil }
        if let busyControl = availability.anyBusyControl {
            return "Takeover is disabled while \(TaskPresentation.controlKindLabel(busyControl.kind)) command \(busyControl.commandId) (\(busyControl.status)) is in flight; stop/cancel/P3/P4 remain usable."
        }
        if availability.runId == nil || availability.epoch == nil {
            return "Takeover unavailable: current run or epoch is not known yet; auto-refresh will enable it when known."
        }
        if !availability.canTakeover {
            return "Takeover is not available in the current task state."
        }
        return nil
    }

    private func malformedReason(_ result: LatestTakeoverStateResult) -> String? {
        if case .malformed(let reason) = result { return reason }
        return nil
    }
}
