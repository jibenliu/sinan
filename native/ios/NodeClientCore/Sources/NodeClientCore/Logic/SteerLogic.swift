import Foundation

/// Availability for the soft active-turn `STEER_RUN` control.
///
/// Mirrors the web client:
/// - allowed only in active-turn phases (`PREPARING`, `CORRECTING`, `RUNNING`);
/// - requires a current run/epoch;
/// - disabled while a steer for the run is in flight
///   (`PENDING`/`DELIVERED`/`ACCEPTED`) or while a hard control
///   (`REQUEST_STOP`/`CANCEL_RUN`/`REQUEST_REPLAN`) is in flight;
/// - does NOT block hard controls: stop/cancel remain available while a steer
///   is pending;
/// - after a terminal steer receipt a new steer may be sent (new attempt key).
public struct SteerAvailability: Equatable, Sendable {
    public let phase: String
    public let runId: String?
    public let epoch: String?
    public let expectedRev: String
    public let activePhase: Bool
    public let hardBusy: ControlCommand?
    public let steerLatest: ControlCommand?
    public let steerBusy: ControlCommand?
    public let canSend: Bool
    public let stateTone: PresentationTone
    public let stateText: String
    public let note: String

    public init(
        phase: String,
        runId: String?,
        epoch: String?,
        expectedRev: String,
        activePhase: Bool,
        hardBusy: ControlCommand?,
        steerLatest: ControlCommand?,
        steerBusy: ControlCommand?,
        canSend: Bool,
        stateTone: PresentationTone,
        stateText: String,
        note: String
    ) {
        self.phase = phase
        self.runId = runId
        self.epoch = epoch
        self.expectedRev = expectedRev
        self.activePhase = activePhase
        self.hardBusy = hardBusy
        self.steerLatest = steerLatest
        self.steerBusy = steerBusy
        self.canSend = canSend
        self.stateTone = stateTone
        self.stateText = stateText
        self.note = note
    }

    /// The card is shown while the task is in an active-turn phase (so the
    /// editor is available) or while the latest control projection is a steer
    /// (so the last outcome stays visible after the turn ends).
    public var isVisible: Bool {
        activePhase || steerLatest != nil
    }
}

public struct SteerInstructionDisplay: Equatable, Sendable {
    public let text: String
    public let truncated: Bool
    public let originalLength: Int

    public init(text: String, truncated: Bool, originalLength: Int) {
        self.text = text
        self.truncated = truncated
        self.originalLength = originalLength
    }
}

public struct SteerPreparation: Equatable, Sendable {
    public let taskID: String
    public let request: TaskControlRequest
    public let idempotencyKey: String
    public let instruction: String
    public let runId: String
    public let epoch: String
    public let expectedRev: String

    public init(
        taskID: String,
        request: TaskControlRequest,
        idempotencyKey: String,
        instruction: String,
        runId: String,
        epoch: String,
        expectedRev: String
    ) {
        self.taskID = taskID
        self.request = request
        self.idempotencyKey = idempotencyKey
        self.instruction = instruction
        self.runId = runId
        self.epoch = epoch
        self.expectedRev = expectedRev
    }
}

public struct SteerOutcome: Equatable, Sendable {
    public let tone: PresentationTone
    public let title: String
    public let message: String
    public let accepted: TaskCommandAccepted
    public let instruction: String
    public let runId: String
    public let epoch: String

    public init(
        tone: PresentationTone,
        title: String,
        message: String,
        accepted: TaskCommandAccepted,
        instruction: String,
        runId: String,
        epoch: String
    ) {
        self.tone = tone
        self.title = title
        self.message = message
        self.accepted = accepted
        self.instruction = instruction
        self.runId = runId
        self.epoch = epoch
    }
}

public struct SteerStatusInfo: Equatable, Sendable {
    public let tone: PresentationTone
    public let title: String
    public let message: String
    public let status: String
    public let commandId: String
    public let receiptReason: String?
    public let nativeRef: String?
    public let queuedAt: String?
    public let instructionDisplay: SteerInstructionDisplay?

    public init(
        tone: PresentationTone,
        title: String,
        message: String,
        status: String,
        commandId: String,
        receiptReason: String?,
        nativeRef: String?,
        queuedAt: String?,
        instructionDisplay: SteerInstructionDisplay?
    ) {
        self.tone = tone
        self.title = title
        self.message = message
        self.status = status
        self.commandId = commandId
        self.receiptReason = receiptReason
        self.nativeRef = nativeRef
        self.queuedAt = queuedAt
        self.instructionDisplay = instructionDisplay
    }
}

/// Pure planning, validation, idempotency, status and failure mapping for the
/// soft active-turn `STEER_RUN` control.
///
/// Semantics (1.1 / F10, mirrored from the web client):
/// - advisory soft guidance only: never expands permissions, task scope,
///   allow/deny policy or P0 boundaries; hard guards/P0 still enforce;
/// - allowed only while `PREPARING`, `CORRECTING` or `RUNNING`, with matching
///   currentRunId/epoch/rev; queueing changes no task phase/rev/run/lease or
///   approval and emits no TaskPhaseChanged/RunStopRequested;
/// - HTTP 202 is NOT delivery: delivery is shown only after the node's D4
///   `APPLIED` receipt is visible on `latestControlCommand`;
/// - stale steers (no active turn, ended/changed turn, F10 createdAt before the
///   turn started) are rejected by the node with `REJECTED`; non-steer
///   harnesses report `UNSUPPORTED`; never auto-inject into a later turn;
/// - stop/cancel remain available while a steer is pending; steer is disabled
///   while a hard control is in flight.
public enum SteerPlanner {
    public static let kind = "STEER_RUN"
    public static let maxInstructionChars = 4000
    public static let maxInstructionDisplayChars = 1000
    public static let activePhases: Set<String> = ["PREPARING", "CORRECTING", "RUNNING"]
    public static let activeStatuses: Set<String> = ["PENDING", "DELIVERED", "ACCEPTED"]
    public static let defaultReason = "native client: steer active turn"
    public static let note =
        "Soft guidance for the active turn only. Steer cannot expand permissions or override the goal, hard guard, P0 or deny rules; the node may reject a stale or unsupported steer (F10: steers arriving after the turn ended or changed are rejected). Delivery is shown only after an APPLIED control receipt — a queued 202 is not delivery."

    // MARK: - Control helpers

    public static func hardControl(for task: TaskDetail) -> ControlCommand? {
        guard let control = task.latestControlCommand,
              TaskControlKind.hardKinds.contains(where: { $0.rawValue == control.kind })
        else { return nil }
        return control
    }

    public static func steerControl(for task: TaskDetail) -> ControlCommand? {
        guard let control = task.latestControlCommand, control.kind == kind else { return nil }
        return control
    }

    public static func busy(_ control: ControlCommand?) -> ControlCommand? {
        guard let control, activeStatuses.contains(control.status) else { return nil }
        return control
    }

    public static func runEpoch(for task: TaskDetail) -> String? {
        TaskControlPlanner.runEpoch(for: task)
    }

    // MARK: - Availability

    public static func availability(for task: TaskDetail) -> SteerAvailability {
        let phase = task.phase
        let trimmedRunId = trimmed(task.currentRunId ?? "")
        let runId: String? = trimmedRunId.isEmpty ? nil : trimmedRunId
        let epoch = runEpoch(for: task)
        let activePhase = activePhases.contains(phase)
        let hard = hardControl(for: task)
        let steerLatest = steerControl(for: task)
        let hardBusy = busy(hard)
        let steerBusy = busy(steerLatest)
        let canSend = activePhase
            && runId != nil
            && epoch != nil
            && hardBusy == nil
            && steerBusy == nil
        let state: (tone: PresentationTone, text: String)
        if !activePhase {
            state = (
                .neutral,
                "Task is \(phase); steer is only available during PREPARING, CORRECTING or RUNNING. Showing the latest steer outcome."
            )
        } else if runId == nil || epoch == nil {
            state = (
                .warning,
                "Steer unavailable: current run or epoch is not known yet; auto-refresh will enable it when available."
            )
        } else if let steerBusy {
            let suffix = hardBusy == nil ? " Request stop / Cancel run remain available." : ""
            state = (
                .pending,
                "Steer command \(steerBusy.commandId) is \(steerBusy.status) — awaiting node confirmation; steer input is disabled until a terminal steer receipt.\(suffix)"
            )
        } else if let hardBusy {
            state = (
                .pending,
                "Steer is disabled while \(TaskPresentation.controlKindLabel(hardBusy.kind)) command \(hardBusy.commandId) (\(hardBusy.status)) is in flight."
            )
        } else {
            state = (
                .neutral,
                "Active turn (\(phase)) — steer is available as soft guidance. Request stop / Cancel run remain available independently."
            )
        }
        return SteerAvailability(
            phase: phase,
            runId: runId,
            epoch: epoch,
            expectedRev: task.rev,
            activePhase: activePhase,
            hardBusy: hardBusy,
            steerLatest: steerLatest,
            steerBusy: steerBusy,
            canSend: canSend,
            stateTone: state.tone,
            stateText: state.text,
            note: note
        )
    }

    // MARK: - Instruction validation / display

    /// Validate and trim a steer instruction. Mirrors coordinator validation:
    /// outer whitespace trimmed, 1..4000 Unicode code points, no NUL; empty or
    /// whitespace-only is rejected locally.
    public static func validateInstruction(_ raw: String) -> (instruction: String, error: String?) {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            return (trimmed, "Enter a non-empty steer instruction; whitespace-only instructions are not sent.")
        }
        if raw.unicodeScalars.contains(where: { $0.value == 0 }) || trimmed.unicodeScalars.contains(where: { $0.value == 0 }) {
            return (trimmed, "Steer instruction must not contain NUL characters.")
        }
        let length = trimmed.unicodeScalars.count
        if length > maxInstructionChars {
            return (trimmed, "Steer instruction is too long: \(length) characters after trimming (max \(maxInstructionChars)).")
        }
        return (trimmed, nil)
    }

    /// Bounded, control-character-safe display form of a stored instruction.
    /// Literal markup (e.g. `<script>`) is preserved as plain text; SwiftUI
    /// `Text` never interprets it as markup.
    public static func boundedInstructionDisplay(
        _ raw: String?,
        maxCharacters: Int = maxInstructionDisplayChars
    ) -> SteerInstructionDisplay? {
        guard let raw else { return nil }
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        let sanitized = SafeDisplayText.sanitize(
            trimmed,
            maxCharacters: max(maxCharacters, 1),
            allowNewlines: true,
            appendEllipsis: true
        )
        return SteerInstructionDisplay(
            text: sanitized.text,
            truncated: sanitized.truncated,
            originalLength: sanitized.originalLength
        )
    }

    // MARK: - Preparation

    /// Validate and build a STEER_RUN request + deterministic idempotency key.
    ///
    /// Key shape:
    /// `nodeclient-steer:<taskId>:<expectedRev>:<runId>:<epoch>:<length>:<hash>:<attemptToken>`
    /// where `hash` covers the trimmed instruction and audit reason.
    /// where `attemptToken` is the latest steer command id when Q1 shows a
    /// steer command (terminal → next attempt; in-flight → blocked locally),
    /// otherwise `none`. Retrying the same attempt while no steer was recorded
    /// (for example a network failure) reuses the same key/payload; a new
    /// attempt after a terminal steer or after a run/rev change gets a new key.
    public static func prepare(
        task: TaskDetail,
        instruction: String,
        reason: String? = nil
    ) throws -> SteerPreparation {
        let availability = availability(for: task)
        let validation = validateInstruction(instruction)
        if let error = validation.error {
            throw ClientError(kind: .invalidRequest, message: error)
        }
        let trimmedInstruction = validation.instruction
        let expectedRev = trimmed(task.rev)
        guard MutationSupport.isNonNegativeInteger(expectedRev) else {
            throw ClientError(kind: .invalidRequest, message: "The loaded task revision is not a non-negative integer; refresh the task.")
        }
        guard availability.activePhase else {
            throw ClientError(
                kind: .invalidRequest,
                message: "Cannot send steer: steer is only available in PREPARING, CORRECTING or RUNNING (current phase \(task.phase)). Refresh the task and retry."
            )
        }
        guard let runId = availability.runId, let epoch = availability.epoch else {
            throw ClientError(kind: .invalidRequest, message: "Cannot send steer: the current run or epoch is not known yet. Refresh the task and retry.")
        }
        if let hardBusy = availability.hardBusy {
            throw ClientError(
                kind: .invalidRequest,
                message: "Cannot send steer: \(TaskPresentation.controlKindLabel(hardBusy.kind)) command \(hardBusy.commandId) is \(hardBusy.status); wait for its terminal receipt."
            )
        }
        if let steerBusy = availability.steerBusy {
            throw ClientError(
                kind: .invalidRequest,
                message: "Cannot send steer: steer command \(steerBusy.commandId) is already \(steerBusy.status); wait for its terminal receipt."
            )
        }
        let resolvedReason: String
        if let reason {
            let trimmedReason = trimmed(reason)
            guard !trimmedReason.isEmpty else {
                throw ClientError(kind: .invalidRequest, message: "Steer audit reason must not be empty.")
            }
            guard !MutationSupport.containsControlCharacters(trimmedReason, allowNewlines: true) else {
                throw ClientError(kind: .invalidRequest, message: "Steer audit reason must not contain control characters.")
            }
            resolvedReason = trimmedReason
        } else {
            resolvedReason = defaultReason
        }
        let request = TaskControlRequest(
            expectedTaskRev: expectedRev,
            runId: runId,
            epoch: epoch,
            kind: kind,
            reason: resolvedReason,
            instruction: trimmedInstruction
        )
        let key = idempotencyKey(
            taskID: task.taskId,
            expectedRev: expectedRev,
            runID: runId,
            epoch: epoch,
            instruction: trimmedInstruction,
            reason: resolvedReason,
            previousSteer: availability.steerLatest
        )
        return SteerPreparation(
            taskID: task.taskId,
            request: request,
            idempotencyKey: key,
            instruction: trimmedInstruction,
            runId: runId,
            epoch: epoch,
            expectedRev: expectedRev
        )
    }

    /// Deterministic key per attempt/state. See `prepare` for the shape.
    public static func idempotencyKey(
        taskID: String,
        expectedRev: String,
        runID: String,
        epoch: String,
        instruction: String,
        reason: String = SteerPlanner.defaultReason,
        previousSteer: ControlCommand?
    ) -> String {
        // The coordinator's idempotency request digest includes `reason`, so
        // the client key hashes both instruction and audit reason to keep
        // same-attempt retries identical and avoid KEY_REUSED on reason edits.
        let hash = MutationSupport.fnv1a64Hex(instruction + "\u{1F}" + reason)
        let token: String
        if let previous = previousSteer?.commandId, !trimmed(previous).isEmpty {
            token = trimmed(previous)
        } else {
            token = "none"
        }
        return "nodeclient-steer:\(taskID):\(expectedRev):\(runID):\(epoch):\(SafeDisplayText.scalarCount(instruction)):\(hash):\(token)"
    }

    // MARK: - Outcome (202)

    /// Interpret the 202 response. A queued 202 is never delivery: the outcome
    /// says queued/PENDING and waits for refresh to show the node receipt.
    public static func outcome(
        for accepted: TaskCommandAccepted,
        instruction: String,
        originalTask: TaskDetail
    ) -> SteerOutcome {
        let runId = trimmed(originalTask.currentRunId ?? "")
        let epoch = runEpoch(for: originalTask) ?? "?"
        let runLabel = runId.isEmpty ? "the current run" : "run \(runId) (epoch \(epoch))"
        let status = accepted.status.isEmpty ? "PENDING" : accepted.status
        let message = "Steer command \(accepted.commandId) is \(status) for \(runLabel); the task phase remains \(accepted.phase) and taskRev \(accepted.taskRev). It is NOT delivered yet; delivery is confirmed only after the node returns an APPLIED control receipt. F10: stale/ended/changed turns are rejected; non-steer harnesses report UNSUPPORTED. Request stop / Cancel run remain available while this steer is pending."
        return SteerOutcome(
            tone: .pending,
            title: "Steer queued — awaiting node delivery",
            message: message,
            accepted: accepted,
            instruction: instruction,
            runId: runId,
            epoch: epoch
        )
    }

    // MARK: - Latest steer status

    /// Status/outcome for a `latestControlCommand` with kind `STEER_RUN`.
    public static func status(for control: ControlCommand) -> SteerStatusInfo {
        let status = control.status.isEmpty ? "UNKNOWN" : control.status
        let commandID = control.commandId
        let receipt = control.nativeReceipt
        let detail = receiptDetail(receipt)
        let queuedAt = control.createdAt.flatMap { value -> String? in
            let safe = SafeDisplayText.sanitize(value, maxCharacters: 64).text
            return safe.isEmpty ? nil : safe
        }
        let tone: PresentationTone
        let title: String
        let message: String
        switch status {
        case "PENDING":
            tone = .pending
            title = "Steer queued — awaiting node delivery"
            message = "Steer queued — command \(commandID) is PENDING; awaiting node delivery. It is NOT delivered yet."
        case "DELIVERED", "ACCEPTED":
            tone = .pending
            title = "Steer awaiting node receipt"
            message = "Steer command \(commandID) is \(status) — awaiting node receipt; delivery is not confirmed yet."
        case "APPLIED":
            tone = .success
            title = "Steer delivered (APPLIED)"
            message = "Steer delivered — command \(commandID) APPLIED\(detail). The node delivered the soft instruction to the active turn; this is not goal approval or execution proof."
        case "REJECTED":
            tone = .error
            title = "Steer rejected (stale/ended turn)"
            message = "Steer rejected — command \(commandID) REJECTED\(detail). The instruction was not applied to the active turn (stale/ended/changed turn or F10 guard)."
        case "UNSUPPORTED":
            tone = .warning
            title = "Steer unsupported"
            message = "Steer unsupported — command \(commandID) UNSUPPORTED\(detail). This node/harness does not support native active-turn steering; no instruction was delivered."
        case "UNKNOWN":
            tone = .warning
            title = "Steer outcome unknown"
            message = "Steer outcome unknown — command \(commandID) UNKNOWN\(detail); delivery is not confirmed."
        case "EXPIRED":
            tone = .warning
            title = "Steer expired"
            message = "Steer expired — command \(commandID) EXPIRED\(detail); delivery is not confirmed."
        default:
            tone = .warning
            title = "Steer status \(status)"
            message = "Steer command \(commandID): \(status)\(detail)."
        }
        let fullMessage = queuedAt.map { "\(message) Queued at \($0)." } ?? message
        let reason = receipt?.reason.flatMap { value -> String? in
            let safe = SafeDisplayText.sanitize(value, maxCharacters: 512).text
            return safe.isEmpty ? nil : safe
        }
        let nativeRef = receipt?.nativeRef.flatMap { value -> String? in
            let safe = SafeDisplayText.sanitize(value, maxCharacters: 128).text
            return safe.isEmpty ? nil : safe
        }
        return SteerStatusInfo(
            tone: tone,
            title: title,
            message: fullMessage,
            status: status,
            commandId: commandID,
            receiptReason: reason,
            nativeRef: nativeRef,
            queuedAt: queuedAt,
            instructionDisplay: boundedInstructionDisplay(control.instruction)
        )
    }

    private static func receiptDetail(_ receipt: ControlReceipt?) -> String {
        guard let receipt else { return "" }
        var parts: [String] = []
        if let status = receipt.status.flatMap({ nonEmpty($0) }) {
            parts.append("receipt \(SafeDisplayText.sanitize(status, maxCharacters: 64).text)")
        }
        if let reason = receipt.reason.flatMap({ nonEmpty($0) }) {
            parts.append("reason: \(SafeDisplayText.sanitize(reason, maxCharacters: 512).text)")
        }
        if let ref = receipt.nativeRef.flatMap({ nonEmpty($0) }) {
            parts.append("nativeRef: \(SafeDisplayText.sanitize(ref, maxCharacters: 128).text)")
        }
        guard !parts.isEmpty else { return "" }
        return " (" + parts.joined(separator: "; ") + ")"
    }

    // MARK: - Failure mapping

    /// Map STEER_RUN / server errors to explicit notices. Conflict/stale codes
    /// request a refresh; `FORBIDDEN` does not.
    public static func failure(for error: ClientError) -> MutationFailure {
        let code = error.code ?? ""
        let title = "Steer not sent"
        func refreshFailure(_ message: String) -> MutationFailure {
            MutationFailure(title: title, message: message, hint: nil, code: code, shouldRefresh: true)
        }
        switch code {
        case "STEER_IN_PROGRESS":
            return refreshFailure("Steer not sent (STEER_IN_PROGRESS): another steer command is already in flight for this run. The task has been refreshed; wait for its terminal receipt.")
        case "CONTROL_IN_PROGRESS":
            return refreshFailure("Steer not sent (CONTROL_IN_PROGRESS): another control command is already in flight. The task has been refreshed; wait for its terminal receipt.")
        case "INVALID_TASK_STATE":
            return refreshFailure("Steer is not allowed in the current task state (INVALID_TASK_STATE). Steer is only available in PREPARING, CORRECTING or RUNNING. The task has been refreshed.")
        case "REV_CONFLICT":
            return refreshFailure("Conflict (REV_CONFLICT): the task revision changed. The task has been refreshed; review the instruction/state and retry.")
        case "RUN_CONFLICT":
            return refreshFailure("Steer failed: runId does not match the current run (RUN_CONFLICT). The task has been refreshed; retry.")
        case "EPOCH_STALE":
            return refreshFailure("Steer failed: the run epoch is stale (EPOCH_STALE). The task has been refreshed; retry.")
        case "KEY_REUSED":
            return refreshFailure("Conflict (KEY_REUSED): the steer idempotency key was reused with a different payload. The task has been refreshed; retry.")
        case "NO_ACTIVE_RUN":
            return refreshFailure("Steer failed: the task has no active run (NO_ACTIVE_RUN). The task has been refreshed.")
        case "FORBIDDEN":
            return MutationFailure(
                title: title,
                message: "Not authorized to steer this task (FORBIDDEN): \(error.message)",
                hint: error.recoverySuggestion,
                code: code,
                shouldRefresh: false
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

private func trimmed(_ value: String) -> String {
    value.trimmingCharacters(in: .whitespacesAndNewlines)
}

private func nonEmpty(_ value: String) -> String? {
    let result = trimmed(value)
    return result.isEmpty ? nil : result
}
