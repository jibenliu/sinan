import Foundation
import XCTest
@testable import NodeConsoleCore

final class RunnerCommandBuilderTests: NodeConsoleTestCase {
    private let secret = "command-builder-secret-token"

    private func resolvedConfiguration(for fixture: RepoFixture, mutate: (inout NodeConsoleConfiguration) -> Void = { _ in }) -> ResolvedRunnerConfiguration {
        var raw = makeRawConfiguration(for: fixture)
        mutate(&raw)
        let resolution = makeResolver(for: fixture).resolve(raw)
        XCTAssertTrue(resolution.isValid, "issues: \(resolution.issues)")
        return resolution.configuration!
    }

    func testBuildsExactCodexCommandAndKeepsTokenOutOfArguments() throws {
        let fixture = makeRepoFixture()
        let configuration = resolvedConfiguration(for: fixture)
        let token = try NodeToken(validating: secret)
        let builder = RunnerCommandBuilder(
            uvExecutable: fixture.uv,
            baseEnvironment: ["HOME": fixture.home.path, "PATH": "\(fixture.bin.path):/usr/bin:/bin", "CUSTOM": "kept"],
            homeDirectory: fixture.home.path
        )
        let command = try builder.build(configuration: configuration, token: token)

        XCTAssertEqual(command.executableURL.path, fixture.uv.path)
        XCTAssertEqual(command.workingDirectory.path, fixture.root.path)
        XCTAssertEqual(command.arguments, [
            "run", "python", "-m", "node.runner",
            "--coordinator", "http://127.0.0.1:8080",
            "--node-id", "N3",
            "--project-id", "P9",
            "--capability-ref", "K1",
            "--source", fixture.source.path,
            "--workspace-root", fixture.root.appendingPathComponent(".agentconsistency/workspaces").path,
            "--store", fixture.root.appendingPathComponent(".agentconsistency/node.sqlite3").path,
            "--harness", "codex",
            "--assertion-pack", fixture.pack.path,
            "--poll-seconds", "2",
            "--codex-sandbox", "workspace-write",
            "--codex-approval-policy", "never",
        ])

        XCTAssertFalse(command.argv.contains(secret), "token must never be an argument")
        XCTAssertFalse(command.argv.joined(separator: " ").contains(secret))
        XCTAssertFalse(command.preview.contains(secret))
        XCTAssertFalse(String(describing: command).contains(secret))
        XCTAssertFalse(String(reflecting: command).contains(secret))
        XCTAssertTrue(command.preview.contains("AC_NODE_TOKEN=***"))
        XCTAssertTrue(command.preview.contains("node.runner"))
        XCTAssertFalse(command.preview.contains("AC_NODE_TOKEN=\(secret)"))

        token.withRawValue { raw in
            XCTAssertEqual(command.environment["AC_NODE_TOKEN"], raw)
        }
        XCTAssertEqual(command.environment["PYTHONUNBUFFERED"], "1")
        XCTAssertEqual(command.environment["CUSTOM"], "kept")
        XCTAssertEqual(command.token, token)
        XCTAssertTrue(command.environment["PATH"]?.contains(fixture.bin.path) == true)
        XCTAssertTrue(command.environment["PATH"]?.contains("/opt/homebrew/bin") == true)
    }

    func testClaudeHarnessUsesAcceptEditsFlags() throws {
        let fixture = makeRepoFixture()
        let configuration = resolvedConfiguration(for: fixture) { $0.harness = .claude }
        let builder = RunnerCommandBuilder(uvExecutable: fixture.uv, baseEnvironment: fixture.environment, homeDirectory: fixture.home.path)
        let command = try builder.build(configuration: configuration, token: nil)

        XCTAssertTrue(command.arguments.contains("--claude-permission-mode"))
        let modeIndex = command.arguments.firstIndex(of: "--claude-permission-mode")!
        XCTAssertEqual(command.arguments[modeIndex + 1], "acceptEdits")
        XCTAssertFalse(command.arguments.contains("--codex-sandbox"))
        XCTAssertFalse(command.arguments.contains("--codex-approval-policy"))
        XCTAssertTrue(command.arguments.contains("--harness"))
        let harnessIndex = command.arguments.firstIndex(of: "--harness")!
        XCTAssertEqual(command.arguments[harnessIndex + 1], "claude")
    }

    func testMultipleAssertionPacksArePassedRepeatedlyInOrder() throws {
        let fixture = makeRepoFixture()
        let configuration = resolvedConfiguration(for: fixture) {
            $0.assertionPacks = ["examples/demo/ac02.json", "examples/demo/ac01.json"]
        }
        let builder = RunnerCommandBuilder(uvExecutable: fixture.uv, baseEnvironment: fixture.environment, homeDirectory: fixture.home.path)
        let command = try builder.build(configuration: configuration, token: nil)
        let indices = command.arguments.indices.filter { command.arguments[$0] == "--assertion-pack" }
        XCTAssertEqual(indices.count, 2)
        XCTAssertEqual(command.arguments[indices[0] + 1], fixture.pack2.path)
        XCTAssertEqual(command.arguments[indices[1] + 1], fixture.pack.path)
    }

    func testPathsWithSpacesRemainSingleArgumentsAndPreviewIsQuoted() throws {
        let fixture = makeRepoFixture()
        writeFile("examples/demo repo with spaces/README.md", in: fixture.root, contents: "x")
        writeFile("examples/demo packs/ac 01.json", in: fixture.root, contents: "{}")
        let configuration = resolvedConfiguration(for: fixture) {
            $0.sourceRepository = "examples/demo repo with spaces"
            $0.assertionPacks = ["examples/demo packs/ac 01.json"]
        }
        let builder = RunnerCommandBuilder(uvExecutable: fixture.uv, baseEnvironment: fixture.environment, homeDirectory: fixture.home.path)
        let command = try builder.build(configuration: configuration, token: nil)
        let sourceIndex = command.arguments.firstIndex(of: "--source")!
        XCTAssertEqual(command.arguments[sourceIndex + 1], fixture.root.appendingPathComponent("examples/demo repo with spaces").path)
        XCTAssertTrue(command.preview.contains("'\(fixture.root.appendingPathComponent("examples/demo repo with spaces").path)'"))
        XCTAssertEqual(RunnerCommand.shellQuoted("plain/path"), "plain/path")
        XCTAssertEqual(RunnerCommand.shellQuoted("it's here"), "'it'\\''s here'")
    }

    func testNoTokenRemovesAmbientNodeTokenFromChildEnvironment() throws {
        let fixture = makeRepoFixture()
        let configuration = resolvedConfiguration(for: fixture)
        let builder = RunnerCommandBuilder(
            uvExecutable: fixture.uv,
            baseEnvironment: [
                "HOME": fixture.home.path,
                "PATH": "\(fixture.bin.path):/usr/bin:/bin",
                "AC_NODE_TOKEN": "ambient-token-that-must-not-leak",
            ],
            homeDirectory: fixture.home.path
        )
        let command = try builder.build(configuration: configuration, token: nil)
        XCTAssertNil(command.environment["AC_NODE_TOKEN"])
        XCTAssertNil(command.token)
        XCTAssertFalse(command.preview.contains("AC_NODE_TOKEN="))
        XCTAssertFalse(command.preview.contains("ambient-token-that-must-not-leak"))
    }

    func testResolvedTokenReplacesAmbientNodeToken() throws {
        let fixture = makeRepoFixture()
        let configuration = resolvedConfiguration(for: fixture)
        let token = try NodeToken(validating: secret)
        let builder = RunnerCommandBuilder(
            uvExecutable: fixture.uv,
            baseEnvironment: ["HOME": fixture.home.path, "PATH": "/usr/bin:/bin", "AC_NODE_TOKEN": "ambient"],
            homeDirectory: fixture.home.path
        )
        let command = try builder.build(configuration: configuration, token: token)
        token.withRawValue { raw in
            XCTAssertEqual(command.environment["AC_NODE_TOKEN"], raw)
        }
        XCTAssertFalse(command.environment["AC_NODE_TOKEN"] == "ambient")
    }

    func testEnvironmentFillsHomeWhenBaseEnvironmentIsEmpty() {
        let builder = RunnerCommandBuilder(uvExecutable: URL(fileURLWithPath: "/usr/bin/true"), baseEnvironment: [:], homeDirectory: "/fixtures/operator")
        let environment = builder.environment(token: nil)
        XCTAssertEqual(environment["HOME"], "/fixtures/operator")
        XCTAssertEqual(environment["PYTHONUNBUFFERED"], "1")
        XCTAssertTrue(environment["PATH"]?.contains("/fixtures/operator/.local/bin") == true)
        XCTAssertNil(environment["AC_NODE_TOKEN"])
    }

    func testBuilderRejectsMissingAssertionPacks() throws {
        let fixture = makeRepoFixture()
        let configuration = resolvedConfiguration(for: fixture)
        let broken = ResolvedRunnerConfiguration(
            coordinator: configuration.coordinator,
            webClient: configuration.webClient,
            repositoryRoot: configuration.repositoryRoot,
            nodeID: configuration.nodeID,
            projectID: configuration.projectID,
            capabilityRef: configuration.capabilityRef,
            sourceRepository: configuration.sourceRepository,
            assertionPacks: [],
            harness: configuration.harness,
            workspaceRoot: configuration.workspaceRoot,
            nodeStoreLocation: configuration.nodeStoreLocation,
            pollSeconds: configuration.pollSeconds,
            uvExecutable: configuration.uvExecutable
        )
        let builder = RunnerCommandBuilder(uvExecutable: fixture.uv, baseEnvironment: fixture.environment, homeDirectory: fixture.home.path)
        XCTAssertThrowsError(try builder.build(configuration: broken, token: nil)) { error in
            XCTAssertEqual(error as? RunnerCommandBuilderError, .missingAssertionPacks)
        }
    }

    func testAppendingArgumentsPreservesOtherFields() throws {
        let fixture = makeRepoFixture()
        let configuration = resolvedConfiguration(for: fixture)
        let token = try NodeToken(validating: secret)
        let builder = RunnerCommandBuilder(uvExecutable: fixture.uv, baseEnvironment: fixture.environment, homeDirectory: fixture.home.path)
        let command = try builder.build(configuration: configuration, token: token)
        let once = command.appending(arguments: ["--once"])
        XCTAssertEqual(once.arguments, command.arguments + ["--once"])
        XCTAssertEqual(once.environment, command.environment)
        XCTAssertEqual(once.workingDirectory, command.workingDirectory)
        XCTAssertEqual(once.token, token)
        XCTAssertFalse(once.preview.contains(secret))
    }
}
