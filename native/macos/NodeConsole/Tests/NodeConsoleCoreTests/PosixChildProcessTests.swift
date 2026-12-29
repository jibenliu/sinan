import Darwin
import Foundation
import XCTest
@testable import NodeConsoleCore

final class PosixChildProcessTests: NodeConsoleTestCase {
    private let shellEnvironment = ["PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": NSHomeDirectory()]

    private func launchShell(
        _ script: String,
        workingDirectory: URL? = nil,
        environment: [String: String]? = nil,
        events: EventCollector<ChildProcessEvent>
    ) throws -> PosixChildProcess {
        try PosixChildProcess.launch(
            executable: URL(fileURLWithPath: "/bin/sh"),
            arguments: ["-c", script],
            workingDirectory: workingDirectory ?? makeTempDirectory(prefix: "nodeconsole-shell"),
            environment: environment ?? shellEnvironment,
            onEvent: { events.append($0) }
        )
    }

    private func joined(_ kind: String, from events: EventCollector<ChildProcessEvent>) -> String {
        events.snapshot.compactMap { event -> String? in
            switch (kind, event) {
            case ("stdout", .stdout(let data)): return String(decoding: data, as: UTF8.self)
            case ("stderr", .stderr(let data)): return String(decoding: data, as: UTF8.self)
            default: return nil
            }
        }.joined()
    }

    private func waitForOutput(_ needle: String, kind: String = "stdout", events: EventCollector<ChildProcessEvent>) -> Bool {
        waitUntil(timeout: 5) { self.joined(kind, from: events).contains(needle) }
    }

    func testCapturesStdoutStderrAndExitCode() throws {
        let events = EventCollector<ChildProcessEvent>()
        let process = try launchShell("printf 'line1\\nline2\\n'; printf 'err1\\n' >&2; exit 7", events: events)
        let exit = process.waitUntilExit(timeout: 5)
        XCTAssertEqual(exit?.exitCode, 7)
        XCTAssertNil(exit?.terminationSignal)
        XCTAssertFalse(exit?.wasSignaled ?? true)
        XCTAssertEqual(exit?.summary, "exit code 7")
        XCTAssertEqual(joined("stdout", from: events), "line1\nline2\n")
        XCTAssertEqual(joined("stderr", from: events), "err1\n")
        XCTAssertTrue(waitUntil(timeout: 2) {
            events.snapshot.contains { event in
                if case .exited(let emitted) = event { return emitted == exit }
                return false
            }
        })
        XCTAssertFalse(process.isRunning)
    }

    func testRunsInWorkingDirectoryWithEnvironmentAndDevNullStdin() throws {
        let workingDirectory = makeTempDirectory(prefix: "nodeconsole-cwd")
        let events = EventCollector<ChildProcessEvent>()
        var environment = shellEnvironment
        environment["NC_TEST_VAR"] = "value-with space"
        let script = "pwd; touch .cwd-marker; printf 'VAR=%s\\n' \"$NC_TEST_VAR\"; cat; echo stdin-eof"
        let process = try launchShell(script, workingDirectory: workingDirectory, environment: environment, events: events)
        let exit = process.waitUntilExit(timeout: 5)
        XCTAssertEqual(exit?.exitCode, 0)
        let stdout = joined("stdout", from: events)
        XCTAssertTrue(FileManager.default.fileExists(atPath: workingDirectory.appendingPathComponent(".cwd-marker").path), "child must run in the provided working directory")
        XCTAssertTrue(stdout.contains(workingDirectory.lastPathComponent), "stdout was: \(stdout)")
        XCTAssertTrue(stdout.contains("VAR=value-with space"))
        XCTAssertTrue(stdout.contains("stdin-eof"), "stdin must be /dev/null so cat returns immediately")
    }

    func testSignalTerminationIsReported() throws {
        let events = EventCollector<ChildProcessEvent>()
        let process = try launchShell("kill -TERM $$", events: events)
        let exit = process.waitUntilExit(timeout: 5)
        XCTAssertNil(exit?.exitCode)
        XCTAssertEqual(exit?.terminationSignal, SIGTERM)
        XCTAssertTrue(exit?.wasSignaled ?? false)
        XCTAssertEqual(exit?.summary, "signal 15 (SIGTERM)")
    }

    func testStopSendsSigtermAndWaitsForGracefulExit() throws {
        let events = EventCollector<ChildProcessEvent>()
        let script = "trap 'echo GRACEFUL; exit 0' TERM; echo READY; while true; do sleep 0.1; done"
        let process = try launchShell(script, events: events)
        XCTAssertTrue(waitForOutput("READY", events: events))
        let result = process.stop(gracePeriod: 3.0)
        XCTAssertEqual(result.outcome, .terminatedGracefully)
        XCTAssertTrue(result.sentTerminate)
        XCTAssertFalse(result.sentForceKill)
        XCTAssertEqual(result.exit?.exitCode, 0)
        XCTAssertTrue(waitUntil(timeout: 2) { self.joined("stdout", from: events).contains("GRACEFUL") })
        XCTAssertEqual(process.waitUntilExit(timeout: 1)?.exitCode, 0)
    }

    func testStopEscalatesToSigkillWhenTermIsIgnored() throws {
        let events = EventCollector<ChildProcessEvent>()
        let script = "trap '' TERM; echo READY; while true; do sleep 0.1; done"
        let process = try launchShell(script, events: events)
        XCTAssertTrue(waitForOutput("READY", events: events))
        let started = Date()
        let result = process.stop(gracePeriod: 0.5)
        let elapsed = Date().timeIntervalSince(started)
        XCTAssertEqual(result.outcome, .forcedKill)
        XCTAssertTrue(result.sentTerminate)
        XCTAssertTrue(result.sentForceKill)
        XCTAssertEqual(result.exit?.terminationSignal, SIGKILL)
        XCTAssertGreaterThanOrEqual(elapsed, 0.45)
        XCTAssertLessThan(elapsed, 4.0)
    }

    func testStopOnAlreadyExitedProcessReportsAlreadyExited() throws {
        let events = EventCollector<ChildProcessEvent>()
        let process = try launchShell("exit 0", events: events)
        let exit = process.waitUntilExit(timeout: 5)
        XCTAssertEqual(exit?.exitCode, 0)
        let result = process.stop(gracePeriod: 1.0)
        XCTAssertEqual(result.outcome, .alreadyExited)
        XCTAssertFalse(result.sentTerminate)
        XCTAssertFalse(result.sentForceKill)
        XCTAssertEqual(result.exit?.exitCode, 0)
    }

    func testStopKillsGrandchildrenInTheProcessGroup() throws {
        let events = EventCollector<ChildProcessEvent>()
        let process = try launchShell("sleep 30 & echo CHILD:$!; wait", events: events)
        XCTAssertTrue(waitForOutput("CHILD:", events: events))
        let stdout = joined("stdout", from: events)
        guard let range = stdout.range(of: "CHILD:"),
              let newline = stdout[range.upperBound...].firstIndex(where: { $0 == "\n" || $0 == "\r" }) else {
            XCTFail("could not parse grandchild pid from: \(stdout)")
            return
        }
        let pidText = stdout[range.upperBound..<newline].trimmingCharacters(in: .whitespacesAndNewlines)
        guard let childPID = Int32(pidText) else {
            XCTFail("invalid child pid: \(pidText)")
            return
        }
        let result = process.stop(gracePeriod: 2.0)
        XCTAssertNotEqual(result.outcome, .failedToStop)
        let childGone = waitUntil(timeout: 3.0) {
            kill(pid_t(childPID), 0) != 0 && errno == ESRCH
        }
        XCTAssertTrue(childGone, "grandchild \(childPID) should be terminated with the runner process group")
    }

    func testPartialOutputWithoutNewlineIsDelivered() throws {
        let events = EventCollector<ChildProcessEvent>()
        let process = try launchShell("printf 'tail-no-newline'", events: events)
        let exit = process.waitUntilExit(timeout: 5)
        XCTAssertEqual(exit?.exitCode, 0)
        XCTAssertTrue(waitUntil(timeout: 2) { self.joined("stdout", from: events) == "tail-no-newline" })
    }

    func testWaitUntilExitTimesOutWhileProcessIsRunning() throws {
        let events = EventCollector<ChildProcessEvent>()
        let process = try launchShell("sleep 5", events: events)
        XCTAssertNil(process.waitUntilExit(timeout: 0.1))
        XCTAssertTrue(process.isRunning)
        let result = process.stop(gracePeriod: 2.0)
        XCTAssertNotEqual(result.outcome, .failedToStop)
    }

    func testLaunchRejectsInvalidExecutableAndWorkingDirectory() {
        let events = EventCollector<ChildProcessEvent>()
        let missingExecutable = makeTempDirectory(prefix: "nodeconsole-missing").appendingPathComponent("nope")
        XCTAssertThrowsError(try PosixChildProcess.launch(
            executable: missingExecutable,
            arguments: [],
            workingDirectory: makeTempDirectory(prefix: "nodeconsole-wd"),
            environment: shellEnvironment,
            onEvent: { events.append($0) }
        )) { error in
            XCTAssertEqual(error as? ChildProcessError, .invalidExecutable(missingExecutable.standardizedFileURL.path))
        }

        let notExecutable = makeTempDirectory(prefix: "nodeconsole-plain").appendingPathComponent("plain")
        try! "#!/bin/sh\n".write(to: notExecutable, atomically: true, encoding: .utf8)
        XCTAssertThrowsError(try PosixChildProcess.launch(
            executable: notExecutable,
            arguments: [],
            workingDirectory: makeTempDirectory(prefix: "nodeconsole-wd"),
            environment: shellEnvironment,
            onEvent: { events.append($0) }
        )) { error in
            XCTAssertEqual(error as? ChildProcessError, .invalidExecutable(notExecutable.standardizedFileURL.path))
        }

        let missingWorkingDirectory = makeTempDirectory(prefix: "nodeconsole-missing-wd").appendingPathComponent("not-here")
        XCTAssertThrowsError(try PosixChildProcess.launch(
            executable: URL(fileURLWithPath: "/bin/sh"),
            arguments: ["-c", "exit 0"],
            workingDirectory: missingWorkingDirectory,
            environment: shellEnvironment,
            onEvent: { events.append($0) }
        )) { error in
            XCTAssertEqual(error as? ChildProcessError, .invalidWorkingDirectory(missingWorkingDirectory.standardizedFileURL.path))
        }
    }
}
