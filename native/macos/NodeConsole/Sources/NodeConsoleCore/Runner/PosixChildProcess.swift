import Foundation
import Darwin

public struct ProcessExit: Equatable, Sendable {
    public let exitCode: Int32?
    public let terminationSignal: Int32?
    public let rawStatus: Int32

    public init(exitCode: Int32? = nil, terminationSignal: Int32? = nil, rawStatus: Int32 = 0) {
        self.exitCode = exitCode
        self.terminationSignal = terminationSignal
        self.rawStatus = rawStatus
    }

    public var wasSignaled: Bool {
        exitCode == nil && terminationSignal != nil
    }

    public var summary: String {
        if let exitCode {
            return "exit code \(exitCode)"
        }
        if let terminationSignal {
            return "signal \(terminationSignal) (\(Self.signalName(terminationSignal)))"
        }
        return "unknown status \(rawStatus)"
    }

    static func fromWaitStatus(_ status: Int32) -> ProcessExit {
        let low = status & 0x7F
        if low == 0 {
            return ProcessExit(exitCode: (status >> 8) & 0xFF, terminationSignal: nil, rawStatus: status)
        }
        if low != 0x7F {
            return ProcessExit(exitCode: nil, terminationSignal: low, rawStatus: status)
        }
        // Stopped process; record the stop signal for completeness.
        return ProcessExit(exitCode: nil, terminationSignal: (status >> 8) & 0xFF, rawStatus: status)
    }

    static func signalName(_ signal: Int32) -> String {
        switch signal {
        case SIGHUP: return "SIGHUP"
        case SIGINT: return "SIGINT"
        case SIGQUIT: return "SIGQUIT"
        case SIGKILL: return "SIGKILL"
        case SIGSEGV: return "SIGSEGV"
        case SIGPIPE: return "SIGPIPE"
        case SIGABRT: return "SIGABRT"
        case SIGTERM: return "SIGTERM"
        default: return "signal \(signal)"
        }
    }
}

public enum ChildProcessEvent: Sendable {
    case stdout(Data)
    case stderr(Data)
    case exited(ProcessExit)
}

public enum ChildProcessError: Error, Equatable, LocalizedError, Sendable {
    case invalidExecutable(String)
    case invalidWorkingDirectory(String)
    case spawnFailed(code: Int32, message: String)

    public var errorDescription: String? {
        switch self {
        case .invalidExecutable(let path):
            return "Executable not found or not executable: \(path)"
        case .invalidWorkingDirectory(let path):
            return "Working directory does not exist: \(path)"
        case .spawnFailed(let code, let message):
            return "Could not start child process (error \(code): \(message))."
        }
    }
}

public struct StopResult: Equatable, Sendable {
    public enum Outcome: String, Equatable, Sendable {
        case alreadyExited
        case terminatedGracefully
        case forcedKill
        case failedToStop
    }

    public let pid: Int32
    public let exit: ProcessExit?
    public let sentTerminate: Bool
    public let sentForceKill: Bool
    public let outcome: Outcome

    public init(
        pid: Int32,
        exit: ProcessExit?,
        sentTerminate: Bool,
        sentForceKill: Bool,
        outcome: Outcome
    ) {
        self.pid = pid
        self.exit = exit
        self.sentTerminate = sentTerminate
        self.sentForceKill = sentForceKill
        self.outcome = outcome
    }
}

public protocol ChildProcessHandle: Sendable {
    var processID: Int32 { get }
    var isRunning: Bool { get }
    /// Signal the child's whole process group (SIGTERM), wait up to
    /// `gracePeriod`, then escalate to SIGKILL. Safe to call when the child
    /// already exited.
    func stop(gracePeriod: TimeInterval) -> StopResult
    func waitUntilExit(timeout: TimeInterval) -> ProcessExit?
}

/// Spawns and supervises the node runner as a POSIX child process.
///
/// The child is placed in its own process group (`POSIX_SPAWN_SETPGROUP`), so
/// stop sends SIGTERM/SIGKILL to the runner *and* any harness child processes
/// it spawned (for example a Codex app-server or Claude CLI process). stdin is
/// `/dev/null`; stdout and stderr are captured separately and delivered as raw
/// chunks; exit is reported after the pipes drain (bounded to two seconds so a
/// stray descriptor in a grandchild cannot hang completion forever).
public final class PosixChildProcess: ChildProcessHandle, @unchecked Sendable {
    public let processID: Int32

    private enum PipeKind {
        case stdout
        case stderr
    }

    private let stateCondition = NSCondition()
    private var exited: ProcessExit?
    private let stdoutRead: Int32
    private let stderrRead: Int32
    private let onEvent: @Sendable (ChildProcessEvent) -> Void

    private init(
        pid: pid_t,
        stdoutRead: Int32,
        stderrRead: Int32,
        onEvent: @escaping @Sendable (ChildProcessEvent) -> Void
    ) {
        self.processID = pid
        self.stdoutRead = stdoutRead
        self.stderrRead = stderrRead
        self.onEvent = onEvent
    }

    public var isRunning: Bool {
        stateCondition.lock()
        defer { stateCondition.unlock() }
        return exited == nil
    }

    public func waitUntilExit(timeout: TimeInterval) -> ProcessExit? {
        stateCondition.lock()
        defer { stateCondition.unlock() }
        let deadline = Date().addingTimeInterval(max(0, timeout))
        while exited == nil {
            if !stateCondition.wait(until: deadline) {
                break
            }
        }
        return exited
    }

    public func stop(gracePeriod: TimeInterval = 5.0) -> StopResult {
        let pid = processID
        let grace = max(0, gracePeriod)

        stateCondition.lock()
        if let existing = exited {
            stateCondition.unlock()
            return StopResult(
                pid: pid,
                exit: existing,
                sentTerminate: false,
                sentForceKill: false,
                outcome: .alreadyExited
            )
        }
        stateCondition.unlock()

        let sentTerminate = Self.signalProcessGroup(pid: pid, signal: SIGTERM)
        let deadline = Date().addingTimeInterval(grace)
        var currentExit = waitUntilExit(timeout: grace)

        // Wait for both the group leader and any descendants in the group to
        // exit before escalating.
        while Date() < deadline {
            if currentExit != nil && !Self.processGroupAlive(pid: pid) {
                break
            }
            usleep(25_000)
            if currentExit == nil {
                currentExit = waitUntilExit(timeout: 0)
            }
        }

        var sentForceKill = false
        if currentExit == nil || Self.processGroupAlive(pid: pid) {
            sentForceKill = true
            _ = Self.signalProcessGroup(pid: pid, signal: SIGKILL)
            _ = kill(pid, SIGKILL)
            currentExit = waitUntilExit(timeout: 2.0)
            let killDeadline = Date().addingTimeInterval(2.0)
            while Date() < killDeadline && Self.processGroupAlive(pid: pid) {
                usleep(25_000)
            }
        }

        stateCondition.lock()
        let finalExit = exited ?? currentExit
        stateCondition.unlock()

        let outcome: StopResult.Outcome
        if finalExit != nil {
            if sentForceKill {
                outcome = .forcedKill
            } else if sentTerminate {
                outcome = .terminatedGracefully
            } else {
                outcome = .alreadyExited
            }
        } else {
            outcome = .failedToStop
        }

        return StopResult(
            pid: pid,
            exit: finalExit,
            sentTerminate: sentTerminate,
            sentForceKill: sentForceKill,
            outcome: outcome
        )
    }

    public static func launch(
        executable: URL,
        arguments: [String],
        workingDirectory: URL,
        environment: [String: String],
        onEvent: @escaping @Sendable (ChildProcessEvent) -> Void
    ) throws -> PosixChildProcess {
        let executablePath = executable.standardizedFileURL.path
        guard PathUtilities.isExecutableFile(URL(fileURLWithPath: executablePath)) else {
            throw ChildProcessError.invalidExecutable(executablePath)
        }
        let workingPath = workingDirectory.standardizedFileURL.path
        guard PathUtilities.isDirectory(URL(fileURLWithPath: workingPath)) else {
            throw ChildProcessError.invalidWorkingDirectory(workingPath)
        }

        let stdout = try makePipe()
        let stderr = try makePipe()
        var closeAllOnFailure = true
        defer {
            if closeAllOnFailure {
                close(stdout.read)
                close(stdout.write)
                close(stderr.read)
                close(stderr.write)
            }
        }

        var actions: posix_spawn_file_actions_t?
        guard posix_spawn_file_actions_init(&actions) == 0 else {
            throw ChildProcessError.spawnFailed(code: errno, message: String(cString: strerror(errno)))
        }
        defer { posix_spawn_file_actions_destroy(&actions) }

        var attributes: posix_spawnattr_t?
        guard posix_spawnattr_init(&attributes) == 0 else {
            throw ChildProcessError.spawnFailed(code: errno, message: String(cString: strerror(errno)))
        }
        defer { posix_spawnattr_destroy(&attributes) }

        func check(_ result: Int32, _ step: String) throws {
            guard result == 0 else {
                throw ChildProcessError.spawnFailed(
                    code: result,
                    message: "\(step): \(String(cString: strerror(result)))"
                )
            }
        }

        try check(posix_spawn_file_actions_addopen(&actions, STDIN_FILENO, "/dev/null", O_RDONLY, 0), "stdin")
        try check(posix_spawn_file_actions_adddup2(&actions, stdout.write, STDOUT_FILENO), "stdout")
        try check(posix_spawn_file_actions_adddup2(&actions, stderr.write, STDERR_FILENO), "stderr")
        for descriptor in [stdout.read, stderr.read, stdout.write, stderr.write] where descriptor > 2 {
            try check(posix_spawn_file_actions_addclose(&actions, descriptor), "close")
        }
        try check(posix_spawn_file_actions_addchdir_np(&actions, workingPath), "chdir")

        // CLOEXEC_DEFAULT closes any inherited app descriptors that are not
        // explicitly set up by the file actions below (stdin/stdout/stderr).
        let flags = Int16(
            POSIX_SPAWN_SETPGROUP
                | POSIX_SPAWN_SETSIGDEF
                | POSIX_SPAWN_SETSIGMASK
                | POSIX_SPAWN_CLOEXEC_DEFAULT
        )
        try check(posix_spawnattr_setflags(&attributes, flags), "attributes")
        try check(posix_spawnattr_setpgroup(&attributes, 0), "process group")
        var defaultSignals = sigset_t()
        sigemptyset(&defaultSignals)
        for signalNumber in [SIGINT, SIGTERM, SIGQUIT, SIGHUP, SIGPIPE] {
            sigaddset(&defaultSignals, signalNumber)
        }
        try check(posix_spawnattr_setsigdefault(&attributes, &defaultSignals), "signal defaults")
        var emptyMask = sigset_t()
        sigemptyset(&emptyMask)
        try check(posix_spawnattr_setsigmask(&attributes, &emptyMask), "signal mask")

        let argvStrings = [executablePath] + arguments
        var cArguments: [UnsafeMutablePointer<CChar>?] = argvStrings.map { strdup($0) }
        cArguments.append(nil)
        defer { for pointer in cArguments { free(pointer) } }

        let environmentStrings = environment.keys.sorted().map { key in
            "\(key)=\(environment[key] ?? "")"
        }
        var cEnvironment: [UnsafeMutablePointer<CChar>?] = environmentStrings.map { strdup($0) }
        cEnvironment.append(nil)
        defer { for pointer in cEnvironment { free(pointer) } }

        var pid: pid_t = 0
        let spawnResult = posix_spawn(
            &pid,
            executablePath,
            &actions,
            &attributes,
            &cArguments,
            &cEnvironment
        )
        guard spawnResult == 0 else {
            throw ChildProcessError.spawnFailed(
                code: spawnResult,
                message: String(cString: strerror(spawnResult))
            )
        }

        close(stdout.write)
        close(stderr.write)
        closeAllOnFailure = false

        let process = PosixChildProcess(
            pid: pid,
            stdoutRead: stdout.read,
            stderrRead: stderr.read,
            onEvent: onEvent
        )
        process.startMonitoring()
        return process
    }

    private func startMonitoring() {
        let readers = DispatchGroup()

        readers.enter()
        DispatchQueue.global(qos: .utility).async { [self] in
            readLoop(descriptor: stdoutRead, kind: .stdout)
            readers.leave()
        }

        readers.enter()
        DispatchQueue.global(qos: .utility).async { [self] in
            readLoop(descriptor: stderrRead, kind: .stderr)
            readers.leave()
        }

        DispatchQueue.global(qos: .utility).async { [self] in
            let status = Self.waitForProcess(pid: processID)
            let result = ProcessExit.fromWaitStatus(status)
            _ = readers.wait(timeout: .now() + 2.0)
            stateCondition.lock()
            exited = result
            stateCondition.broadcast()
            stateCondition.unlock()
            onEvent(.exited(result))
        }
    }

    private func readLoop(descriptor: Int32, kind: PipeKind) {
        var buffer = [UInt8](repeating: 0, count: 4096)
        while true {
            let count = buffer.withUnsafeMutableBytes { raw in
                Darwin.read(descriptor, raw.baseAddress, raw.count)
            }
            if count > 0 {
                let data = Data(buffer[0..<count])
                switch kind {
                case .stdout: onEvent(.stdout(data))
                case .stderr: onEvent(.stderr(data))
                }
            } else if count == 0 {
                break
            } else if errno == EINTR {
                continue
            } else {
                break
            }
        }
        close(descriptor)
    }

    private static func waitForProcess(pid: pid_t) -> Int32 {
        var status: Int32 = 0
        while true {
            let result = waitpid(pid, &status, 0)
            if result == pid {
                return status
            }
            if result == -1 && errno == EINTR {
                continue
            }
            return status
        }
    }

    private static func signalProcessGroup(pid: pid_t, signal: Int32) -> Bool {
        if kill(-pid, signal) == 0 {
            return true
        }
        if kill(pid, signal) == 0 {
            return true
        }
        return false
    }

    private static func processGroupAlive(pid: pid_t) -> Bool {
        if kill(-pid, 0) == 0 {
            return true
        }
        return errno == EPERM
    }

    private static func makePipe() throws -> (read: Int32, write: Int32) {
        var descriptors: [Int32] = [0, 0]
        let result = descriptors.withUnsafeMutableBufferPointer { buffer in
            pipe(buffer.baseAddress!)
        }
        guard result == 0 else {
            throw ChildProcessError.spawnFailed(code: errno, message: String(cString: strerror(errno)))
        }
        return (descriptors[0], descriptors[1])
    }
}
