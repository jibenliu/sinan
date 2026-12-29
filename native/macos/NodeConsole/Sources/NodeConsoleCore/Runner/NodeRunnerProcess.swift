import Foundation

public enum RunnerProcessState: Equatable, Sendable {
    case idle
    case running(pid: Int32)
    case stopping(pid: Int32)
    case exited(ProcessExit)
    case failed(message: String)

    public var isRunning: Bool {
        if case .running = self { return true }
        return false
    }

    /// True while a child process is running or being stopped; the console
    /// uses this to disable Start, enable Stop and block duplicate launches.
    public var isActive: Bool {
        switch self {
        case .running, .stopping: return true
        case .idle, .exited, .failed: return false
        }
    }

    public var processID: Int32? {
        switch self {
        case .running(let pid), .stopping(let pid): return pid
        case .idle, .exited, .failed: return nil
        }
    }

    public var summary: String {
        switch self {
        case .idle:
            return "Stopped"
        case .running(let pid):
            return "Running (pid \(pid))"
        case .stopping(let pid):
            return "Stopping (pid \(pid))…"
        case .exited(let exit):
            return "Exited (\(exit.summary))"
        case .failed(let message):
            return "Failed: \(message)"
        }
    }
}

public enum NodeRunnerProcessError: Error, Equatable, LocalizedError, Sendable {
    case alreadyRunning
    case launchFailed(String)

    public var errorDescription: String? {
        switch self {
        case .alreadyRunning:
            return "The node runner is already running."
        case .launchFailed(let message):
            return "Could not start the node runner: \(message)"
        }
    }
}

/// Owns the lifetime of one node runner child process and streams its logs
/// into a bounded, redacted `RunnerLogStore`.
///
/// - `start` spawns `uv run python -m node.runner ...` from a `RunnerCommand`.
/// - stdout/stderr are decoded line-by-line and appended to the log store;
///   the log store redacts the resolved node token before storing anything.
/// - `stop` sends SIGTERM to the child's process group, waits for a graceful
///   exit, then escalates to SIGKILL.
/// - state callbacks are delivered in order on a private serial queue.
public final class NodeRunnerProcess: @unchecked Sendable {
    public typealias ProcessLauncher = @Sendable (
        RunnerCommand,
        @escaping @Sendable (ChildProcessEvent) -> Void
    ) throws -> any ChildProcessHandle

    private let lock = NSLock()
    private let stopLock = NSLock()
    private let notifications = DispatchQueue(label: "com.agentconsistency.nodeconsole.runner-state")
    private let logStore: RunnerLogStore
    private let launcher: ProcessLauncher
    private var handle: (any ChildProcessHandle)?
    private var state: RunnerProcessState = .idle
    private var generation: UInt64 = 0
    private var decoders: [LogStream: LineDecoder] = [:]
    private var stateObserver: (@Sendable (RunnerProcessState) -> Void)?

    public init(
        logStore: RunnerLogStore = RunnerLogStore(),
        launcher: @escaping ProcessLauncher = NodeRunnerProcess.defaultLauncher
    ) {
        self.logStore = logStore
        self.launcher = launcher
    }

    public static let defaultLauncher: ProcessLauncher = { command, onEvent in
        try PosixChildProcess.launch(
            executable: command.executableURL,
            arguments: command.arguments,
            workingDirectory: command.workingDirectory,
            environment: command.environment,
            onEvent: onEvent
        )
    }

    public var onStateChange: (@Sendable (RunnerProcessState) -> Void)? {
        get {
            lock.lock()
            defer { lock.unlock() }
            return stateObserver
        }
        set {
            lock.lock()
            stateObserver = newValue
            lock.unlock()
        }
    }

    public var currentState: RunnerProcessState {
        lock.lock()
        defer { lock.unlock() }
        return state
    }

    public var isRunning: Bool {
        currentState.isRunning
    }

    public var isActive: Bool {
        currentState.isActive
    }

    /// The log store backing this runner (useful for diagnostics and tests).
    public var logs: RunnerLogStore { logStore }

    public func start(command: RunnerCommand) throws {
        lock.lock()
        switch state {
        case .running, .stopping:
            lock.unlock()
            throw NodeRunnerProcessError.alreadyRunning
        case .idle, .exited, .failed:
            break
        }
        generation &+= 1
        let runGeneration = generation
        handle = nil
        decoders = [:]
        state = .idle
        lock.unlock()

        logStore.setRedactionToken(command.token)
        logStore.appendSystem("Starting node runner: \(command.preview)")

        let onEvent: @Sendable (ChildProcessEvent) -> Void = { [weak self] event in
            self?.handle(event: event, generation: runGeneration)
        }

        let launched: any ChildProcessHandle
        do {
            launched = try launcher(command, onEvent)
        } catch {
            let message = (error as? LocalizedError)?.errorDescription ?? String(describing: error)
            logStore.appendSystem("Failed to start node runner: \(message)")
            lock.lock()
            if generation == runGeneration {
                state = .failed(message: message)
                let observer = stateObserver
                notifications.async { observer?(.failed(message: message)) }
            }
            lock.unlock()
            throw NodeRunnerProcessError.launchFailed(message)
        }

        lock.lock()
        if generation == runGeneration {
            handle = launched
            if case .idle = state {
                logStore.appendSystem("Node runner started (pid \(launched.processID)).")
                state = .running(pid: launched.processID)
                let observer = stateObserver
                notifications.async { observer?(.running(pid: launched.processID)) }
            } else {
                logStore.appendSystem("Node runner started (pid \(launched.processID)) and already exited.")
            }
        }
        lock.unlock()
    }

    /// Stop the running node runner. Blocks the calling thread until the child
    /// has exited (or the kill timeout elapses), so call it off the main actor.
    public func stop(gracePeriod: TimeInterval = 5.0) -> StopResult {
        stopLock.lock()
        defer { stopLock.unlock() }

        lock.lock()
        guard let activeHandle = handle else {
            let current = state
            lock.unlock()
            if case .exited(let exit) = current {
                return StopResult(pid: 0, exit: exit, sentTerminate: false, sentForceKill: false, outcome: .alreadyExited)
            }
            return StopResult(pid: 0, exit: nil, sentTerminate: false, sentForceKill: false, outcome: .alreadyExited)
        }
        if case .exited(let exit) = state {
            lock.unlock()
            return StopResult(pid: activeHandle.processID, exit: exit, sentTerminate: false, sentForceKill: false, outcome: .alreadyExited)
        }
        let runGeneration = generation
        let pid = activeHandle.processID
        state = .stopping(pid: pid)
        let observer = stateObserver
        notifications.async { observer?(.stopping(pid: pid)) }
        lock.unlock()

        let result = activeHandle.stop(gracePeriod: gracePeriod)

        // The exit event and this return can race; make the state transition
        // idempotent so the caller always observes the final state.
        if let exit = result.exit {
            finishExit(exit, generation: runGeneration)
        }

        var failedToStop = false
        lock.lock()
        if generation == runGeneration, result.outcome == .failedToStop {
            failedToStop = true
            if case .stopping = state {
                state = .running(pid: pid)
                let currentObserver = stateObserver
                notifications.async { currentObserver?(.running(pid: pid)) }
            }
        }
        lock.unlock()

        if failedToStop {
            logStore.appendSystem("Warning: node runner (pid \(pid)) did not exit after SIGKILL.")
        }
        return result
    }

    /// Stop the runner only when it is currently running or stopping.
    @discardableResult
    public func shutdownIfRunning(gracePeriod: TimeInterval = 5.0) -> StopResult? {
        if isActive {
            return stop(gracePeriod: gracePeriod)
        }
        return nil
    }

    // MARK: - Child events

    private func handle(event: ChildProcessEvent, generation runGeneration: UInt64) {
        switch event {
        case .stdout(let data):
            handleData(data, stream: .stdout, generation: runGeneration)
        case .stderr(let data):
            handleData(data, stream: .stderr, generation: runGeneration)
        case .exited(let exit):
            finishExit(exit, generation: runGeneration)
        }
    }

    private func handleData(_ data: Data, stream: LogStream, generation runGeneration: UInt64) {
        lock.lock()
        guard runGeneration == generation else {
            lock.unlock()
            return
        }
        var decoder = decoders[stream] ?? LineDecoder()
        let lines = decoder.append(data)
        decoders[stream] = decoder
        lock.unlock()
        for line in lines {
            logStore.appendLine(line, stream: stream)
        }
    }

    private func finishExit(_ exit: ProcessExit, generation runGeneration: UInt64) {
        lock.lock()
        guard runGeneration == generation else {
            lock.unlock()
            return
        }
        if case .exited = state {
            lock.unlock()
            return
        }
        var trailing: [(LogStream, String)] = []
        for stream in [LogStream.stdout, .stderr] {
            if var decoder = decoders[stream] {
                for line in decoder.finish() {
                    trailing.append((stream, line))
                }
                decoders[stream] = nil
            }
        }
        for (stream, line) in trailing {
            logStore.appendLine(line, stream: stream)
        }
        logStore.appendSystem("Node runner exited: \(exit.summary).")
        state = .exited(exit)
        let observer = stateObserver
        notifications.async { observer?(.exited(exit)) }
        lock.unlock()
    }
}
