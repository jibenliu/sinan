import Foundation
import XCTest
@testable import NodeConsoleCore

final class NodeRunnerProcessTests: NodeConsoleTestCase {
    private let secret = "process-secret-token-123456"

    private func makeStub(_ body: String) -> URL {
        let dir = makeTempDirectory(prefix: "nodeconsole-stub")
        let script = dir.appendingPathComponent("stub-uv")
        try! body.write(to: script, atomically: true, encoding: .utf8)
        try! FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: script.path)
        return script
    }

    private func makeCommand(
        executable: URL,
        arguments: [String] = ["run", "python", "-m", "node.runner"],
        workingDirectory: URL? = nil,
        environment: [String: String]? = nil,
        token: NodeToken? = nil
    ) -> RunnerCommand {
        var childEnvironment = environment ?? [
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": NSHomeDirectory(),
        ]
        if let token {
            // Mirror RunnerCommandBuilder: the token reaches the child only
            // through AC_NODE_TOKEN in its environment.
            token.withRawValue { childEnvironment["AC_NODE_TOKEN"] = $0 }
        }
        return RunnerCommand(
            executableURL: executable,
            arguments: arguments,
            workingDirectory: workingDirectory ?? makeTempDirectory(prefix: "nodeconsole-runner"),
            environment: childEnvironment,
            token: token
        )
    }

    private func waitForExit(_ process: NodeRunnerProcess, timeout: TimeInterval = 8) -> Bool {
        waitUntil(timeout: timeout) {
            if case .exited = process.currentState { return true }
            return false
        }
    }

    func testStartStreamsLogsAndExitCode() throws {
        let stub = makeStub("""
        #!/bin/sh
        echo "args:$*"
        echo "cwd:$(pwd)"
        touch .cwd-marker
        if [ "$AC_NODE_TOKEN" = "\(secret)" ]; then echo "token:match"; else echo "token:mismatch"; fi
        echo "err-line" >&2
        printf 'partial-tail'
        sleep 0.05
        exit 7
        """)
        let token = try NodeToken(validating: secret)
        let logStore = RunnerLogStore(capacity: 200)
        let process = NodeRunnerProcess(logStore: logStore)
        let states = EventCollector<RunnerProcessState>()
        process.onStateChange = { states.append($0) }

        let workingDirectory = makeTempDirectory(prefix: "nodeconsole-work")
        let command = makeCommand(
            executable: stub,
            arguments: ["run", "python", "-m", "node.runner", "--node-id", "N3"],
            workingDirectory: workingDirectory,
            token: token
        )
        try process.start(command: command)
        XCTAssertTrue(waitForExit(process), "runner did not exit; state=\(process.currentState)")

        guard case .exited(let exit) = process.currentState else {
            XCTFail("expected exited state, got \(process.currentState)")
            return
        }
        XCTAssertEqual(exit.exitCode, 7)

        let logs = logStore.snapshot()
        let text = logs.map(\.text).joined(separator: "\n")
        XCTAssertTrue(text.contains("Starting node runner: cd "), "logs: \(text)")
        XCTAssertTrue(text.contains("Node runner started (pid "), "logs: \(text)")
        XCTAssertTrue(text.contains("args:run python -m node.runner --node-id N3"), "logs: \(text)")
        XCTAssertTrue(FileManager.default.fileExists(atPath: workingDirectory.appendingPathComponent(".cwd-marker").path), "child must run in the repository working directory")
        XCTAssertTrue(text.contains("cwd:"), "logs: \(text)")
        XCTAssertTrue(text.contains("token:match"), "runner must receive AC_NODE_TOKEN in its environment")
        XCTAssertTrue(text.contains("err-line"))
        XCTAssertTrue(text.contains("partial-tail"), "unterminated final line must be flushed on exit")
        XCTAssertTrue(text.contains("Node runner exited: exit code 7."))
        XCTAssertTrue(logs.contains { $0.stream == .stderr && $0.text == "err-line" })
        XCTAssertFalse(text.contains(secret), "the node token must never appear in logs")
        XCTAssertFalse(command.preview.contains(secret))
        XCTAssertTrue(command.preview.contains("AC_NODE_TOKEN=***"))

        XCTAssertTrue(waitUntil(timeout: 2) {
            states.snapshot.contains { if case .exited = $0 { return true }; return false }
        })
        let observed = states.snapshot
        XCTAssertTrue(observed.contains { if case .running(let pid) = $0 { return pid > 0 }; return false })
        XCTAssertEqual(observed.last, .exited(exit))
    }

    func testStopTerminatesRunnerGroupGracefullyAndRecordsCleanupOutput() throws {
        let stub = makeStub("""
        #!/bin/sh
        trap 'echo child-cleanup; exit 0' TERM
        echo READY
        while true; do sleep 0.1; done
        """)
        let logStore = RunnerLogStore(capacity: 200)
        let process = NodeRunnerProcess(logStore: logStore)
        let command = makeCommand(executable: stub)
        try process.start(command: command)
        XCTAssertTrue(waitUntil(timeout: 5) { logStore.snapshot().contains { $0.text == "READY" } })

        let result = process.stop(gracePeriod: 3.0)
        XCTAssertEqual(result.outcome, .terminatedGracefully)
        XCTAssertTrue(result.sentTerminate)
        XCTAssertFalse(result.sentForceKill)

        guard case .exited(let exit) = process.currentState else {
            XCTFail("expected exited state after stop, got \(process.currentState)")
            return
        }
        XCTAssertEqual(exit.exitCode, 0)
        let text = logStore.snapshot().map(\.text).joined(separator: "\n")
        XCTAssertTrue(text.contains("child-cleanup"), "logs: \(text)")
        XCTAssertTrue(text.contains("Node runner exited: exit code 0."))
    }

    func testSecondStartWhileRunningIsRejected() throws {
        let stub = makeStub("""
        #!/bin/sh
        echo READY
        sleep 5
        """)
        let logStore = RunnerLogStore(capacity: 100)
        let process = NodeRunnerProcess(logStore: logStore)
        let command = makeCommand(executable: stub)
        try process.start(command: command)
        XCTAssertTrue(waitUntil(timeout: 3) {
            if case .running = process.currentState { return true }
            return false
        })

        XCTAssertThrowsError(try process.start(command: command)) { error in
            XCTAssertEqual(error as? NodeRunnerProcessError, .alreadyRunning)
        }
        let result = process.stop(gracePeriod: 2.0)
        XCTAssertNotEqual(result.outcome, .failedToStop)
        XCTAssertTrue(waitForExit(process))
    }

    func testLaunchFailureMarksStateFailedAndLogsReason() throws {
        let missing = makeTempDirectory(prefix: "nodeconsole-missing").appendingPathComponent("missing-uv")
        let logStore = RunnerLogStore(capacity: 100)
        let process = NodeRunnerProcess(logStore: logStore)
        let states = EventCollector<RunnerProcessState>()
        process.onStateChange = { states.append($0) }
        let command = makeCommand(executable: missing)

        XCTAssertThrowsError(try process.start(command: command)) { error in
            guard case .launchFailed(let message)? = error as? NodeRunnerProcessError else {
                XCTFail("unexpected error: \(error)")
                return
            }
            XCTAssertTrue(message.contains("Executable not found"))
        }
        guard case .failed(let message) = process.currentState else {
            XCTFail("expected failed state, got \(process.currentState)")
            return
        }
        XCTAssertTrue(message.contains("Executable not found"))
        let text = logStore.snapshot().map(\.text).joined(separator: "\n")
        XCTAssertTrue(text.contains("Failed to start node runner:"))
        XCTAssertTrue(waitUntil(timeout: 2) {
            states.snapshot.contains { if case .failed = $0 { return true }; return false }
        })
        XCTAssertEqual(process.stop(gracePeriod: 0.1).outcome, .alreadyExited)
        XCTAssertNil(process.shutdownIfRunning())
    }

    func testRestartAfterExitIsAllowed() throws {
        let stub = makeStub("""
        #!/bin/sh
        echo "run:$1"
        exit 0
        """)
        let logStore = RunnerLogStore(capacity: 200)
        let process = NodeRunnerProcess(logStore: logStore)
        let states = EventCollector<RunnerProcessState>()
        process.onStateChange = { states.append($0) }

        try process.start(command: makeCommand(executable: stub, arguments: ["first"]))
        XCTAssertTrue(waitForExit(process))
        try process.start(command: makeCommand(executable: stub, arguments: ["second"]))
        XCTAssertTrue(waitUntil(timeout: 8) {
            states.snapshot.filter { if case .exited = $0 { return true }; return false }.count == 2
        })
        let text = logStore.snapshot().map(\.text).joined(separator: "\n")
        XCTAssertTrue(text.contains("run:first"))
        XCTAssertTrue(text.contains("run:second"))
        XCTAssertEqual(states.snapshot.filter { if case .exited = $0 { return true }; return false }.count, 2)
    }

    func testChildEchoedTokenIsRedactedInBothStreams() throws {
        let stub = makeStub("""
        #!/bin/sh
        echo "stdout-token:$AC_NODE_TOKEN"
        echo "stderr-token:$AC_NODE_TOKEN" >&2
        exit 0
        """)
        let token = try NodeToken(validating: secret)
        let logStore = RunnerLogStore(capacity: 200)
        let process = NodeRunnerProcess(logStore: logStore)
        try process.start(command: makeCommand(executable: stub, token: token))
        XCTAssertTrue(waitForExit(process))
        let logs = logStore.snapshot()
        let text = logs.map(\.text).joined(separator: "\n")
        XCTAssertFalse(text.contains(secret), "token leaked into logs: \(text)")
        XCTAssertTrue(text.contains("stdout-token:***"))
        XCTAssertTrue(text.contains("stderr-token:***"))
        XCTAssertTrue(logs.contains { $0.stream == .stderr && $0.text == "stderr-token:***" })
    }

    func testStopWhenIdleReturnsAlreadyExited() {
        let process = NodeRunnerProcess(logStore: RunnerLogStore(capacity: 10))
        let result = process.stop(gracePeriod: 0.1)
        XCTAssertEqual(result.outcome, .alreadyExited)
        XCTAssertNil(result.exit)
        XCTAssertNil(process.shutdownIfRunning())
    }
}
