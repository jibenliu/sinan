import Foundation

/// Availability and guidance for P4 task controls on a loaded task snapshot.
/// Mirrors the web client's gating:
/// - normal `REQUEST_STOP` / `CANCEL_RUN` require a current run and one of the
///   stoppable phases, no in-flight control, and a known run epoch;
/// - `REQUEST_REPLAN` requires `HOLDING` / `WAITING_DECISION` for the same
///   conditions;
/// - `STOPPING` retry is available only when the task has a current run/epoch,
///   no control is in flight (`PENDING`/`DELIVERED`/`ACCEPTED`), and the latest
///   control is absent or in a degraded terminal state
///   (`UNSUPPORTED`/`REJECTED`/`UNKNOWN`/`EXPIRED`);
/// - a control request never claims cancellation; only a node `APPLIED`
///   receipt (seen after refresh) moves the task to `CANCELLED`.
public struct TaskControlAvailability: Equatable, Sendable {
    public let phase: String
    public let runId: String?
    public let epoch: String?
    public let expectedRev: String
    public let latestControl: ControlCommand?
    public let busyControl: ControlCommand?
    public let retryControl: ControlCommand?
    public let defaultRetryKind: String?
    public let stopAllowed: Bool
    public let cancelAllowed: Bool
    public let replanAllowed: Bool
    public let retryAllowed: Bool
    public let stateTone: PresentationTone
    public let stateText: String
    public let hint: String

    public init(
        phase: String,
        runId: String?,
        epoch: String?,
        expectedRev: String,
        latestControl: ControlCommand?,
        busyControl: ControlCommand?,
        retryControl: ControlCommand?,
        defaultRetryKind: String?,
        stopAllowed: Bool,
        cancelAllowed: Bool,
        replanAllowed: Bool,
        retryAllowed: Bool,
        stateTone: PresentationTone,
        stateText: String,
        hint: String
    ) {
        self.phase = phase
        self.runId = runId
        self.epoch = epoch
        self.expectedRev = expectedRev
        self.latestControl = latestControl
        self.busyControl = busyControl
        self.retryControl = retryControl
        self.defaultRetryKind = defaultRetryKind
        self.stopAllowed = stopAllowed
        self.cancelAllowed = cancelAllowed
        self.replanAllowed = replanAllowed
        self.retryAllowed = retryAllowed
        self.stateTone = stateTone
        self.stateText = stateText
        self.hint = hint
    }

    public var hasNormalActions: Bool { stopAllowed || cancelAllowed || replanAllowed }
    public var hasAnyAction: Bool { hasNormalActions || retryAllowed }
    public var retryStopAllowed: Bool { retryAllowed }
    public var retryCancelAllowed: Bool { retryAllowed }
}

public struct TaskControlConfirmation: Equatable, Sendable {
    public let title: String
    public let message: String
    public let confirmLabel: String
    public let isDestructive: Bool
    public let kind: String
    public let retry: Bool
    public let runId: String
    public let epoch: String
    public let expectedRev: String
    public let reason: String
    public let previousControl: ControlCommand?

    public init(
        title: String,
        message: String,
        confirmLabel: String,
        isDestructive: Bool,
        kind: String,
        retry: Bool,
        runId: String,
        epoch: String,
        expectedRev: String,
        reason: String,
        previousControl: ControlCommand?
    ) {
        self.title = title
        self.message = message
        self.confirmLabel = confirmLabel
        self.isDestructive = isDestructive
        self.kind = kind
        self.retry = retry
        self.runId = runId
        self.epoch = epoch
        self.expectedRev = expectedRev
        self.reason = reason
        self.previousControl = previousControl
    }
}

public struct TaskControlPreparation: Equatable, Sendable {
    public let taskID: String
    public let kind: String
    public let retry: Bool
    public let runId: String
    public let epoch: String
    public let request: TaskControlRequest
    public let idempotencyKey: String
    public let confirmation: TaskControlConfirmation
    public let previousControl: ControlCommand?

    public init(
        taskID: String,
        kind: String,
        retry: Bool,
        runId: String,
        epoch: String,
        request: TaskControlRequest,
        idempotencyKey: String,
        confirmation: TaskControlConfirmation,
        previousControl: ControlCommand?
    ) {
        self.taskID = taskID
        self.kind = kind
        self.retry = retry
        self.runId = runId
        self.epoch = epoch
        self.request = request
        self.idempotencyKey = idempotencyKey
        self.confirmation = confirmation
        self.previousControl = previousControl
    }
}

public struct TaskControlOutcome: Equatable, Sendable {
    public let tone: PresentationTone
    public let title: String
    public let message: String
    public let accepted: TaskCommandAccepted
    public let kind: String
    public let retry: Bool
    public let previousControl: ControlCommand?

    public init(
        tone: PresentationTone,
        title: String,
        message: String,
        accepted: TaskCommandAccepted,
        kind: String,
        retry: Bool,
        previousControl: ControlCommand?
    ) {
        self.tone = tone
        self.title = title
        self.message = message
        self.accepted = accepted
        self.kind = kind
        self.retry = retry
        self.previousControl = previousControl
    }
}

public enum TaskControlPlanner {
    public static let stoppablePhases: Set<String> = [
        "PREPARING", "RUNNING", "HOLDING", "WAITING_DECISION",
        "CORRECTING", "VERIFYING", "AWAITING_ACCEPTANCE",
    ]
    public static let replanPhases: Set<String> = ["HOLDING", "WAITING_DECISION"]
    public static let visiblePhases: Set<String> = stoppablePhases.union([
        "STOPPING", "CANCELLED", "BLOCKED",
    ])
    public static let activeStatuses: Set<String> = ["PENDING", "DELIVERED", "ACCEPTED"]
    public static let degradedStatuses: Set<String> = ["UNSUPPORTED", "REJECTED", "UNKNOWN", "EXPIRED"]
    public static let stopOrCancelKinds: Set<String> = ["REQUEST_STOP", "CANCEL_RUN"]
    /// Hard controls follow the STOPPING/WAITING_DECISION confirmation path.
    /// `STEER_RUN` is soft active-turn guidance and is deliberately ignored by
    /// hard-control in-flight/retry checks (1.1 contract).
    public static let hardKinds: Set<String> = ["REQUEST_STOP", "CANCEL_RUN", "REQUEST_REPLAN"]

    // MARK: - Epoch / latest control helpers

    /// Resolve the current run epoch from Q1 (`currentRunEpoch`), falling back
    /// to the latest control command (same run) and approval bound facts for
    /// older projections. Mirrors the web client without an events lookup.
    public static func runEpoch(for task: TaskDetail) -> String? {
        if let epoch = MutationSupport.trimmed(task.currentRunEpoch ?? "").nilIfEmpty {
            return epoch
        }
        if let runId = MutationSupport.trimmed(task.currentRunId ?? "").nilIfEmpty,
           let control = task.latestControlCommand,
           control.runId == runId,
           let epoch = MutationSupport.trimmed(control.epoch ?? "").nilIfEmpty {
            return epoch
        }
        if let runId = MutationSupport.trimmed(task.currentRunId ?? "").nilIfEmpty {
            for approval in task.approvals {
                guard let facts = approval.boundFacts,
                      let factRun = facts["runId"]?.stringValue,
                      factRun == runId,
                      let epoch = MutationSupport.trimmed(facts["epoch"]?.stringValue ?? "").nilIfEmpty
                else { continue }
                return epoch
            }
        }
        return nil
    }

    /// Latest Q1 control command when it is a hard control
    /// (`REQUEST_STOP`/`CANCEL_RUN`/`REQUEST_REPLAN`). A `STEER_RUN` in
    /// `latestControlCommand` is soft guidance and does not block or satisfy
    /// hard-control/retry checks.
    public static func latestHardControl(for task: TaskDetail) -> ControlCommand? {
        guard let control = task.latestControlCommand, hardKinds.contains(control.kind) else {
            return nil
        }
        return control
    }

    /// Latest Q1 control command when it is a `STEER_RUN`.
    public static func latestSteerControl(for task: TaskDetail) -> ControlCommand? {
        guard let control = task.latestControlCommand, control.kind == SteerPlanner.kind else {
            return nil
        }
        return control
    }

    /// Any active control (including `STEER_RUN`); kept for callers that want
    /// the raw latest-command view. Hard-control gating uses
    /// `hardActiveControl`.
    public static func activeControl(for task: TaskDetail) -> ControlCommand? {
        guard let control = task.latestControlCommand, activeStatuses.contains(control.status) else {
            return nil
        }
        return control
    }

    public static func hardActiveControl(for task: TaskDetail) -> ControlCommand? {
        guard let control = latestHardControl(for: task), activeStatuses.contains(control.status) else {
            return nil
        }
        return control
    }

    /// Latest hard control command when it is terminal degraded (retryable).
    public static func retryableControl(for task: TaskDetail) -> ControlCommand? {
        guard let control = latestHardControl(for: task), degradedStatuses.contains(control.status) else {
            return nil
        }
        return control
    }

    /// `STOPPING` retry context: current run/epoch, no in-flight hard control,
    /// and the latest hard control is absent or terminal degraded. `STEER_RUN`
    /// commands are ignored for both checks (1.1 contract).
    public static func retryContext(for task: TaskDetail) -> (control: ControlCommand?, epoch: String)? {
        guard task.phase == "STOPPING" else { return nil }
        guard MutationSupport.trimmed(task.currentRunId ?? "").nilIfEmpty != nil,
              let epoch = runEpoch(for: task)
        else { return nil }
        let latest = latestHardControl(for: task)
        if let latest, activeStatuses.contains(latest.status) { return nil }
        if let latest, !degradedStatuses.contains(latest.status) { return nil }
        return (latest, epoch)
    }

    // MARK: - Availability

    public static func availability(for task: TaskDetail) -> TaskControlAvailability {
        let phase = task.phase
        let runId = MutationSupport.trimmed(task.currentRunId ?? "").nilIfEmpty
        let epoch = runEpoch(for: task)
        let latest = latestHardControl(for: task)
        let busy = hardActiveControl(for: task)
        let steer = latestSteerControl(for: task)
        let retry = retryContext(for: task)
        let retryControl = retry?.control
        let defaultRetryKind: String? = {
            guard let kind = retryControl?.kind, stopOrCancelKinds.contains(kind) else { return nil }
            return kind
        }()
        let stopAllowed = runId != nil && stoppablePhases.contains(phase)
        let replanAllowed = runId != nil && replanPhases.contains(phase)
        let retryAllowed = retry != nil
        let state = stateInfo(
            task: task,
            control: latest,
            busy: busy,
            retry: retry,
            runId: runId,
            epoch: epoch
        )
        let hint = hintText(
            task: task,
            control: latest,
            stopAllowed: stopAllowed,
            replanAllowed: replanAllowed,
            epoch: epoch,
            busy: busy,
            retry: retry,
            defaultRetryKind: defaultRetryKind,
            steerControl: steer
        )
        return TaskControlAvailability(
            phase: phase,
            runId: runId,
            epoch: epoch,
            expectedRev: task.rev,
            latestControl: latest,
            busyControl: busy,
            retryControl: retryControl,
            defaultRetryKind: defaultRetryKind,
            stopAllowed: stopAllowed,
            cancelAllowed: stopAllowed,
            replanAllowed: replanAllowed,
            retryAllowed: retryAllowed,
            stateTone: state.tone,
            stateText: state.text,
            hint: hint
        )
    }

    private static func stateInfo(
        task: TaskDetail,
        control: ControlCommand?,
        busy: ControlCommand?,
        retry: (control: ControlCommand?, epoch: String)?,
        runId: String?,
        epoch: String?
    ) -> (tone: PresentationTone, text: String) {
        let phase = task.phase
        let runLabel: String = {
            guard let runId else { return "no active run" }
            if let epoch { return "run \(runId) (epoch \(epoch))" }
            return "run \(runId)"
        }()

        if phase == "STOPPING" {
            if let control, degradedStatuses.contains(control.status) {
                return (
                    control.status == "REJECTED" ? .error : .warning,
                    "STOPPING — the node reported \(control.status); stop is unconfirmed and the task is not cancelled. Retry stop/cancel is available below."
                )
            }
            if retry != nil {
                return (
                    .pending,
                    "STOPPING — stop/cancel was requested; waiting for the node to confirm. The task is not cancelled yet. Retry stop/cancel is available below."
                )
            }
            if let busy {
                return (
                    .pending,
                    "STOPPING — waiting for the node to confirm control command \(busy.commandId) (\(TaskPresentation.controlKindLabel(busy.kind)) \(busy.status)). The task is not cancelled yet."
                )
            }
            return (
                .pending,
                "STOPPING — stop/cancel was requested; waiting for the node to confirm. The task is not cancelled yet."
            )
        }
        if phase == "CANCELLED" {
            return (
                .success,
                "CANCELLED — the node confirmed cancellation; no further control actions are available."
            )
        }
        if phase == "BLOCKED" {
            return (.error, "BLOCKED — the task cannot proceed; control actions are unavailable.")
        }
        if phase == "FAILED" {
            return (.error, "FAILED — the task failed; control actions are unavailable.")
        }
        if phase == "DONE" {
            return (.success, "DONE — control actions are unavailable.")
        }
        if phase == "QUEUED" {
            return (.neutral, "QUEUED — no active run yet; stop/cancel/replan are unavailable.")
        }
        if phase == "WAITING_DECISION", let control, control.kind == "REQUEST_REPLAN" {
            if activeStatuses.contains(control.status) {
                return (
                    .pending,
                    "WAITING_DECISION — replan command queued; waiting for the node to confirm. Pending approvals were superseded."
                )
            }
            if control.status == "APPLIED" {
                return (
                    .success,
                    "WAITING_DECISION — replan command APPLIED; revise the goal (P3) to queue a new run."
                )
            }
            if degradedStatuses.contains(control.status) {
                return (
                    control.status == "REJECTED" ? .error : .warning,
                    "WAITING_DECISION — replan \(control.status); the task remains WAITING_DECISION. Revise the goal (P3) or retry Replan."
                )
            }
        }
        if phase == "HOLDING" || phase == "WAITING_DECISION" {
            return (
                .neutral,
                "\(phase) — \(runLabel); request stop/cancel/replan or revise the goal (P3). Control requests are queued for the node and require confirmation."
            )
        }
        if stoppablePhases.contains(phase) {
            return (
                .neutral,
                "\(phase) — \(runLabel); control requests are queued for the node and require confirmation."
            )
        }
        return (.neutral, "Phase \(phase) — no control actions are available.")
    }

    private static func hintText(
        task: TaskDetail,
        control: ControlCommand?,
        stopAllowed: Bool,
        replanAllowed: Bool,
        epoch: String?,
        busy: ControlCommand?,
        retry: (control: ControlCommand?, epoch: String)?,
        defaultRetryKind: String?,
        steerControl: ControlCommand?
    ) -> String {
        if task.phase == "STOPPING" {
            if let retry {
                var parts: [String] = []
                if let degraded = retry.control {
                    let label = TaskPresentation.controlKindLabel(degraded.kind)
                    if let defaultRetryKind {
                        parts.append("The latest control command \(degraded.commandId) (\(label) \(degraded.status)) was not confirmed. Default retry: \(retryLabel(defaultRetryKind)) (matching the degraded \(label) command).")
                    } else {
                        parts.append("The latest control command \(degraded.commandId) (\(label) \(degraded.status)) was not confirmed. Choose Retry stop or Retry cancel.")
                    }
                } else {
                    parts.append("Stop/cancel is not confirmed and no latest control command details are available; choose Retry stop or Retry cancel.")
                }
                parts.append("A retry queues a new P4 stop/cancel command for the same run and epoch, keeps the task in STOPPING, and is not cancelled until the node returns an APPLIED control receipt. A non-native node may report UNSUPPORTED again.")
                parts.append("Retry does not extend the node lease; if the lease has expired the node claim fails with LEASE_EXPIRED. There is no automatic retry.")
                parts.append("HTTP 202 only queues the command; stop/cancel never cancel immediately.")
                return parts.joined(separator: " ")
            }
            if let busy {
                return "Waiting for the node to confirm control command \(busy.commandId) (\(TaskPresentation.controlKindLabel(busy.kind)) \(busy.status)). Retry is disabled until the control ends in a degraded terminal receipt; HTTP 202 is not cancellation."
            }
            return "STOPPING — no retry is available while the latest control command is not in a degraded terminal state or the run epoch is unavailable."
        }
        if !stopAllowed && !replanAllowed {
            switch task.phase {
            case "CANCELLED":
                return "The task is cancelled; no control actions are available."
            case "BLOCKED":
                return "The task is blocked; no control actions are available."
            case "QUEUED":
                return "No active run yet; stop/cancel/replan are unavailable."
            default:
                return "No task-control actions are available in phase \(task.phase)."
            }
        }
        var parts: [String] = []
        if let busy {
            parts.append("Control command \(busy.commandId) (\(TaskPresentation.controlKindLabel(busy.kind)) \(busy.status)) is already in progress; waiting for the node receipt before another control can be sent.")
        }
        if let steerControl, activeStatuses.contains(steerControl.status), busy == nil {
            parts.append("Steer command \(steerControl.commandId) (\(steerControl.status)) is awaiting node delivery; Request stop / Cancel run remain available independently.")
        }
        if epoch == nil {
            parts.append("Run epoch is not available yet; auto-refresh will enable controls when it is known.")
        }
        if busy == nil && epoch != nil {
            if stopAllowed {
                parts.append("Request stop asks the node to stop the current turn; Cancel run requests cancellation of the active run. Both queue a command, move the task to STOPPING, and are confirmed only by a node APPLIED receipt (CANCELLED); an UNSUPPORTED/rejected receipt leaves it STOPPING.")
            }
            if replanAllowed {
                parts.append("Replan keeps the task in WAITING_DECISION and supersedes pending approvals; revise the goal (P3) afterwards to queue a new run.")
            }
        }
        parts.append("HTTP 202 only queues the command; stop/cancel never cancel immediately.")
        return parts.joined(separator: " ")
    }

    // MARK: - Planning

    /// Validate and build a P4 control request, confirmation text and
    /// deterministic idempotency key from the loaded task snapshot.
    public static func prepare(
        task: TaskDetail,
        kind: String,
        retry: Bool,
        reason: String? = nil
    ) throws -> TaskControlPreparation {
        guard let controlKind = TaskControlKind(rawValue: kind) else {
            throw ClientError(
                kind: .invalidRequest,
                message: "Unsupported control kind '\(kind)'. Use REQUEST_STOP, CANCEL_RUN, REQUEST_REPLAN or STEER_RUN."
            )
        }
        guard controlKind != .steerRun else {
            throw ClientError(
                kind: .invalidRequest,
                message: "STEER_RUN is planned by the steer planner; use the steer action."
            )
        }
        let availability = availability(for: task)
        let expectedRev = MutationSupport.trimmed(task.rev)
        guard MutationSupport.isNonNegativeInteger(expectedRev) else {
            throw ClientError(kind: .invalidRequest, message: "The loaded task revision is not a non-negative integer; refresh the task.")
        }
        let runId = MutationSupport.trimmed(task.currentRunId ?? "")
        guard !runId.isEmpty, let epoch = availability.epoch else {
            throw ClientError(kind: .invalidRequest, message: "Cannot send \(controlKind.label): the task has no current run epoch. Refresh the task and retry when a run is active.")
        }

        let resolvedReason: String
        if let reason {
            let trimmed = MutationSupport.trimmed(reason)
            guard !trimmed.isEmpty else {
                throw ClientError(kind: .invalidRequest, message: "Control reason must not be empty.")
            }
            guard !MutationSupport.containsControlCharacters(trimmed, allowNewlines: true) else {
                throw ClientError(kind: .invalidRequest, message: "Control reason must not contain control characters.")
            }
            resolvedReason = trimmed
        } else {
            resolvedReason = controlKind.defaultReason
        }

        if retry {
            guard controlKind.isStopOrCancel else {
                throw ClientError(kind: .invalidRequest, message: "Retry is only available for REQUEST_STOP or CANCEL_RUN, not \(kind).")
            }
            guard task.phase == "STOPPING" else {
                throw ClientError(kind: .invalidRequest, message: "Cannot retry \(controlKind.label.lowercased()): retry is only available for stop/cancel while the task is STOPPING. Refresh the task and retry.")
            }
            guard let retryContext = retryContext(for: task) else {
                if let busy = availability.busyControl {
                    throw ClientError(kind: .invalidRequest, message: "Cannot retry \(controlKind.label.lowercased()): control command \(busy.commandId) is already \(busy.status); wait for the node receipt.")
                }
                throw ClientError(kind: .invalidRequest, message: "Cannot retry \(controlKind.label.lowercased()): retry requires phase STOPPING, no in-flight control, and a degraded (or absent) latest control command. Refresh the task and retry.")
            }
            let previous = retryContext.control
            let reasonText = retryReason(kind: controlKind, previous: previous)
            let request = TaskControlRequest(
                expectedTaskRev: expectedRev,
                runId: runId,
                epoch: epoch,
                kind: controlKind.rawValue,
                reason: resolvedReason == controlKind.defaultReason ? reasonText : resolvedReason
            )
            let key = idempotencyKey(
                taskID: task.taskId,
                kind: controlKind,
                expectedRev: expectedRev,
                runId: runId,
                epoch: epoch,
                retry: true,
                previousControl: previous
            )
            let confirmation = retryConfirmation(
                task: task,
                kind: controlKind,
                runId: runId,
                epoch: epoch,
                request: request,
                previous: previous
            )
            return TaskControlPreparation(
                taskID: task.taskId,
                kind: controlKind.rawValue,
                retry: true,
                runId: runId,
                epoch: epoch,
                request: request,
                idempotencyKey: key,
                confirmation: confirmation,
                previousControl: previous
            )
        }

        if let busy = availability.busyControl {
            throw ClientError(
                kind: .invalidRequest,
                message: "Cannot send \(controlKind.label): control command \(busy.commandId) is already \(busy.status); wait for the node receipt."
            )
        }
        switch controlKind {
        case .requestStop, .cancelRun:
            guard availability.stopAllowed else {
                throw ClientError(kind: .invalidRequest, message: "Cannot send \(controlKind.label): the task phase (\(task.phase)) is not eligible for this control action. Refresh the task and retry.")
            }
        case .requestReplan:
            guard availability.replanAllowed else {
                throw ClientError(kind: .invalidRequest, message: "Cannot send \(controlKind.label): the task phase (\(task.phase)) is not eligible for replan (requires HOLDING or WAITING_DECISION). Refresh the task and retry.")
            }
        case .steerRun:
            throw ClientError(kind: .invalidRequest, message: "STEER_RUN is planned by the steer planner; use the steer action.")
        }

        let request = TaskControlRequest(
            expectedTaskRev: expectedRev,
            runId: runId,
            epoch: epoch,
            kind: controlKind.rawValue,
            reason: resolvedReason
        )
        let key = idempotencyKey(
            taskID: task.taskId,
            kind: controlKind,
            expectedRev: expectedRev,
            runId: runId,
            epoch: epoch,
            retry: false,
            previousControl: nil
        )
        let confirmation = normalConfirmation(
            task: task,
            kind: controlKind,
            runId: runId,
            epoch: epoch
        )
        return TaskControlPreparation(
            taskID: task.taskId,
            kind: controlKind.rawValue,
            retry: false,
            runId: runId,
            epoch: epoch,
            request: request,
            idempotencyKey: key,
            confirmation: confirmation,
            previousControl: nil
        )
    }

    // MARK: - Idempotency keys / reasons

    public static func idempotencyKey(
        taskID: String,
        kind: TaskControlKind,
        expectedRev: String,
        runId: String,
        epoch: String,
        retry: Bool,
        previousControl: ControlCommand?
    ) -> String {
        if retry {
            return "nodeclient-control-retry:\(taskID):\(kind.rawValue):\(expectedRev):\(runId):\(epoch):\(previousControl?.commandId ?? "none")"
        }
        return "nodeclient-control:\(taskID):\(kind.rawValue):\(expectedRev):\(runId):\(epoch)"
    }

    public static func retryReason(kind: TaskControlKind, previous: ControlCommand?) -> String {
        let action = kind == .cancelRun ? "cancel run" : "request stop"
        let status: String
        if let previousStatus = previous?.status, !previousStatus.isEmpty {
            status = " after \(previousStatus)"
        } else {
            status = ""
        }
        return "native client: retry \(action)\(status)"
    }

    public static func retryLabel(_ kind: String) -> String {
        switch kind {
        case "REQUEST_STOP": return "Retry stop"
        case "CANCEL_RUN": return "Retry cancel"
        default: return "Retry"
        }
    }

    // MARK: - Confirmation texts

    private static func normalConfirmation(
        task: TaskDetail,
        kind: TaskControlKind,
        runId: String,
        epoch: String
    ) -> TaskControlConfirmation {
        let title: String
        let message: String
        let confirmLabel: String
        let destructive: Bool
        switch kind {
        case .requestStop:
            title = "Request stop for task \(task.taskId)?"
            message = "The task moves to STOPPING and the node is asked to stop the current turn (run \(runId), epoch \(epoch)). Cancellation is NOT confirmed yet: the task becomes CANCELLED only after the node returns an APPLIED control receipt. If the node/harness lacks native cancellation it reports UNSUPPORTED and the task remains STOPPING. HTTP 202 only queues the command. Submit Request stop?"
            confirmLabel = "Request stop"
            destructive = false
        case .cancelRun:
            title = "Cancel run for task \(task.taskId)?"
            message = "This requests cancellation of the active run (run \(runId), epoch \(epoch)). The task moves to STOPPING and is NOT cancelled immediately: CANCELLED is shown only after the node confirms with an APPLIED control receipt. If native cancellation is unavailable the node reports UNSUPPORTED and the task remains STOPPING. HTTP 202 only queues the command. Submit Cancel run?"
            confirmLabel = "Cancel run"
            destructive = true
        case .requestReplan:
            title = "Request replan for task \(task.taskId)?"
            message = "The task stays in WAITING_DECISION (run \(runId), epoch \(epoch)), pending approvals are superseded, and the node is asked to process a replan command. Revise the goal (P3) afterwards to queue a new run. HTTP 202 only queues the command. Submit Replan?"
            confirmLabel = "Request replan"
            destructive = false
        case .steerRun:
            // Unreachable through TaskControlPlanner (steer uses SteerPlanner);
            // kept for exhaustiveness.
            title = "Steer active turn for task \(task.taskId)?"
            message = "Soft guidance for the active turn only; STEER_RUN is handled by the steer planner."
            confirmLabel = "Send steer"
            destructive = false
        }
        return TaskControlConfirmation(
            title: title,
            message: message,
            confirmLabel: confirmLabel,
            isDestructive: destructive,
            kind: kind.rawValue,
            retry: false,
            runId: runId,
            epoch: epoch,
            expectedRev: task.rev,
            reason: kind.defaultReason,
            previousControl: nil
        )
    }

    private static func retryConfirmation(
        task: TaskDetail,
        kind: TaskControlKind,
        runId: String,
        epoch: String,
        request: TaskControlRequest,
        previous: ControlCommand?
    ) -> TaskControlConfirmation {
        let label = kind == .cancelRun ? "Retry cancel" : "Retry stop"
        let kindLabel = TaskPresentation.controlKindLabel(kind.rawValue)
        let summary: String
        if let previous {
            summary = "Latest control command \(previous.commandId) (\(TaskPresentation.controlKindLabel(previous.kind)) \(previous.status)) is not confirmed. "
        } else {
            summary = "No latest control command details are exposed by the task projection. "
        }
        let title = "\(label) for task \(task.taskId)?"
        let message = summary
            + "A new P4 \(kindLabel) command will be queued for run \(runId) (epoch \(epoch)); the task stays STOPPING and is NOT cancelled immediately. CANCELLED appears only after the node confirms with an APPLIED control receipt. If the node/harness still lacks native cancellation it may report UNSUPPORTED again. Retry does not extend the node lease. Submit \(label)?"
        return TaskControlConfirmation(
            title: title,
            message: message,
            confirmLabel: label,
            isDestructive: kind == .cancelRun,
            kind: kind.rawValue,
            retry: true,
            runId: runId,
            epoch: epoch,
            expectedRev: task.rev,
            reason: request.reason,
            previousControl: previous
        )
    }

    // MARK: - Outcome

    /// Interpret the P4 202 response. HTTP 202 only queues the command: the
    /// outcome never claims the task is cancelled unless the server itself
    /// reported `CANCELLED` (which normal stop/cancel requests do not). The
    /// caller refreshes detail/list and shows the authoritative phase.
    public static func outcome(
        for accepted: TaskCommandAccepted,
        originalTask: TaskDetail,
        kind: String,
        retry: Bool,
        previousControl: ControlCommand?
    ) -> TaskControlOutcome {
        let kindLabel = TaskPresentation.controlKindLabel(accepted.kind.isEmpty ? kind : accepted.kind)
        let runId = MutationSupport.trimmed(originalTask.currentRunId ?? "")
        let epoch = runEpoch(for: originalTask) ?? "?"
        let runLabel = runId.isEmpty ? "the current run" : "run \(runId) (epoch \(epoch))"
        let phase = accepted.phase

        if phase == "CANCELLED" {
            return TaskControlOutcome(
                tone: .success,
                title: "Cancellation reported by server",
                message: "Control command \(accepted.commandId) (\(kindLabel)) is \(accepted.status). The server reports task phase CANCELLED; refresh to confirm the node receipt and final state.",
                accepted: accepted,
                kind: kind,
                retry: retry,
                previousControl: previousControl
            )
        }

        if retry {
            let previousText = previousControl.map {
                "Previous command \($0.commandId) (\(TaskPresentation.controlKindLabel($0.kind)) \($0.status)) was not confirmed. "
            } ?? ""
            let title = phase == "STOPPING" ? "Retry queued — task remains STOPPING" : "Retry queued — server phase \(phase)"
            let message = previousText
                + "Control command \(accepted.commandId) (\(kindLabel)) is \(accepted.status) for \(runLabel). The task is \(phase); it is NOT cancelled until the node returns an APPLIED control receipt. If the node/harness still lacks native cancellation it may report UNSUPPORTED again; retry becomes available after a degraded receipt. Retry does not extend the node lease. HTTP 202 only queued the command."
            return TaskControlOutcome(
                tone: .pending,
                title: title,
                message: message,
                accepted: accepted,
                kind: kind,
                retry: true,
                previousControl: previousControl
            )
        }

        if kind == TaskControlKind.requestReplan.rawValue {
            let message = "Control command \(accepted.commandId) (Replan) is \(accepted.status) for \(runLabel). The task is \(phase); pending approvals were superseded. Revise the goal (P3) to queue a new run; the task does not restart until P3 accepts and the node claims the new START_RUN command. HTTP 202 only queued the command."
            return TaskControlOutcome(
                tone: .pending,
                title: "Replan requested — waiting for node confirmation",
                message: message,
                accepted: accepted,
                kind: kind,
                retry: false,
                previousControl: nil
            )
        }

        let title = kind == TaskControlKind.cancelRun.rawValue
            ? "Cancel requested — not cancelled yet"
            : "Stop requested — awaiting node confirmation"
        let message = "Control command \(accepted.commandId) (\(kindLabel)) is \(accepted.status) for \(runLabel). The task is \(phase); it is NOT cancelled until the node returns an APPLIED control receipt. If the node/harness cannot cancel, it reports UNSUPPORTED and the task remains STOPPING; retry stop/cancel becomes available after a degraded receipt. HTTP 202 only queued the command."
        return TaskControlOutcome(
            tone: .pending,
            title: title,
            message: message,
            accepted: accepted,
            kind: kind,
            retry: false,
            previousControl: nil
        )
    }

    // MARK: - Failure mapping

    /// Map P4/server errors to explicit conflict notices. The refresh-worthy
    /// codes mirror the web client: `REV_CONFLICT`, `INVALID_TASK_STATE`,
    /// `CONTROL_IN_PROGRESS`, `CONTROL_NOT_RETRYABLE`, `NO_ACTIVE_RUN`,
    /// `RUN_CONFLICT`, `EPOCH_STALE`, `KEY_REUSED`.
    public static func failure(for error: ClientError, retry: Bool) -> MutationFailure {
        let code = error.code ?? ""
        let title = retry ? "Retry not queued" : "Control not queued"
        let refresh = true
        switch code {
        case "REV_CONFLICT":
            return MutationFailure(
                title: title,
                message: "Conflict (REV_CONFLICT): the task revision changed. The task has been refreshed; check its phase and retry.",
                hint: nil,
                code: code,
                shouldRefresh: refresh
            )
        case "INVALID_TASK_STATE":
            let message = retry
                ? "Retry is not allowed for the current task state (INVALID_TASK_STATE). The task has been refreshed."
                : "Control action is not allowed in the current task phase (INVALID_TASK_STATE). The task has been refreshed."
            return MutationFailure(title: title, message: message, hint: nil, code: code, shouldRefresh: refresh)
        case "CONTROL_IN_PROGRESS":
            return MutationFailure(
                title: title,
                message: "Control already in progress (CONTROL_IN_PROGRESS): another control command is PENDING/ACCEPTED. The task has been refreshed; wait for the node receipt.",
                hint: nil,
                code: code,
                shouldRefresh: refresh
            )
        case "CONTROL_NOT_RETRYABLE":
            return MutationFailure(
                title: title,
                message: "Control not retryable (CONTROL_NOT_RETRYABLE): the latest control command is not in a degraded terminal state. The task has been refreshed.",
                hint: nil,
                code: code,
                shouldRefresh: refresh
            )
        case "NO_ACTIVE_RUN":
            return MutationFailure(
                title: title,
                message: "Control action failed: the task has no active run (NO_ACTIVE_RUN). The task has been refreshed.",
                hint: nil,
                code: code,
                shouldRefresh: refresh
            )
        case "RUN_CONFLICT":
            return MutationFailure(
                title: title,
                message: "Control action failed: runId does not match the current run (RUN_CONFLICT). The task has been refreshed; retry.",
                hint: nil,
                code: code,
                shouldRefresh: refresh
            )
        case "EPOCH_STALE":
            return MutationFailure(
                title: title,
                message: "Control action failed: the run epoch is stale (EPOCH_STALE). The task has been refreshed; retry.",
                hint: nil,
                code: code,
                shouldRefresh: refresh
            )
        case "KEY_REUSED":
            return MutationFailure(
                title: title,
                message: "Conflict (KEY_REUSED): the control idempotency key was reused with a different payload. The task has been refreshed; retry.",
                hint: nil,
                code: code,
                shouldRefresh: refresh
            )
        case "FORBIDDEN":
            return MutationFailure(
                title: title,
                message: "Not authorized for task control (FORBIDDEN): \(error.message)",
                hint: error.recoverySuggestion,
                code: code,
                shouldRefresh: false
            )
        case "RUN_NOT_FOUND", "NO_NODE_TARGET":
            return MutationFailure(
                title: title,
                message: error.userFacingMessage,
                hint: "The task has been refreshed; check the current run and node.",
                code: code,
                shouldRefresh: refresh
            )
        default:
            return MutationFailure(
                title: title,
                message: error.userFacingMessage,
                hint: error.recoverySuggestion,
                code: error.code,
                shouldRefresh: error.isStaleConflict
            )
        }
    }
}

private extension String {
    var nilIfEmpty: String? {
        let trimmed = trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }
}
