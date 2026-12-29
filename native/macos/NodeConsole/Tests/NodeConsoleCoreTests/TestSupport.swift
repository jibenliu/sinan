import Foundation
import XCTest
@testable import NodeConsoleCore

class NodeConsoleTestCase: XCTestCase {
    private var tempDirectories: [URL] = []

    override func tearDown() {
        for url in tempDirectories {
            try? FileManager.default.removeItem(at: url)
        }
        tempDirectories.removeAll()
        super.tearDown()
    }

    @discardableResult
    func makeTempDirectory(prefix: String = "nodeconsole-tests") -> URL {
        let url = FileManager.default.temporaryDirectory
            .appendingPathComponent("\(prefix)-\(UUID().uuidString)", isDirectory: true)
        try! FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        let standardized = url.standardizedFileURL
        tempDirectories.append(standardized)
        return standardized
    }

    func writeFile(_ relativePath: String, in root: URL, contents: String = "", executable: Bool = false) {
        let url = root.appendingPathComponent(relativePath)
        try! FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try! contents.write(to: url, atomically: true, encoding: .utf8)
        if executable {
            try! FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: url.path)
        }
    }
}

struct RepoFixture {
    let base: URL
    let root: URL
    let home: URL
    let bin: URL
    let uv: URL
    let source: URL
    let pack: URL
    let pack2: URL
    let environment: [String: String]
}

extension NodeConsoleTestCase {
    /// Build a tiny Sinan-shaped checkout with `pyproject.toml`,
    /// `node/runner/__init__.py`, the demo source and two assertion packs, plus a
    /// fake `uv` executable under `~/.local/bin`.
    func makeRepoFixture() -> RepoFixture {
        let base = makeTempDirectory(prefix: "nodeconsole-repo")
        let root = base.appendingPathComponent("sinan", isDirectory: true)
        let home = base.appendingPathComponent("home", isDirectory: true)
        let bin = home.appendingPathComponent(".local/bin", isDirectory: true)
        try! FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        try! FileManager.default.createDirectory(at: bin, withIntermediateDirectories: true)
        writeFile("pyproject.toml", in: root, contents: "[project]\nname = \"fixture\"\n")
        writeFile("node/runner/__init__.py", in: root, contents: "# fixture node runner\n")
        writeFile("examples/demo/repo/README.md", in: root, contents: "demo source\n")
        writeFile("examples/demo/ac01.json", in: root, contents: "{}\n")
        writeFile("examples/demo/ac02.json", in: root, contents: "{}\n")
        writeFile(".local/bin/uv", in: home, contents: "#!/bin/sh\nexit 0\n", executable: true)
        let uv = bin.appendingPathComponent("uv").standardizedFileURL
        let source = root.appendingPathComponent("examples/demo/repo").standardizedFileURL
        let pack = root.appendingPathComponent("examples/demo/ac01.json").standardizedFileURL
        let pack2 = root.appendingPathComponent("examples/demo/ac02.json").standardizedFileURL
        return RepoFixture(
            base: base,
            root: root.standardizedFileURL,
            home: home.standardizedFileURL,
            bin: bin.standardizedFileURL,
            uv: uv,
            source: source,
            pack: pack,
            pack2: pack2,
            environment: ["HOME": home.path, "PATH": "\(bin.path):/usr/bin:/bin"]
        )
    }

    func makeRawConfiguration(for fixture: RepoFixture) -> NodeConsoleConfiguration {
        var configuration = NodeConsoleConfiguration.default
        configuration.repositoryRoot = fixture.root.path
        configuration.sourceRepository = "examples/demo/repo"
        configuration.assertionPacks = ["examples/demo/ac01.json"]
        // Tests that intend to launch a runner must choose a harness explicitly;
        // production configuration no longer defaults to Codex.
        configuration.harness = .codex
        configuration.workspaceRoot = ".agentconsistency/workspaces"
        configuration.nodeStorePath = ".agentconsistency/node.sqlite3"
        return configuration
    }

    func makeResolver(for fixture: RepoFixture) -> ConfigurationResolver {
        ConfigurationResolver(
            environment: fixture.environment,
            currentDirectory: fixture.root,
            executableURL: fixture.uv
        )
    }
}

func waitUntil(
    timeout: TimeInterval = 5.0,
    interval: TimeInterval = 0.02,
    _ condition: @escaping () -> Bool
) -> Bool {
    let deadline = Date().addingTimeInterval(timeout)
    while Date() < deadline {
        if condition() {
            return true
        }
        Thread.sleep(forTimeInterval: interval)
    }
    return condition()
}

/// Collector for background callbacks in process tests.
final class EventCollector<Value>: @unchecked Sendable {
    private let lock = NSLock()
    private var values: [Value] = []

    func append(_ value: Value) {
        lock.lock()
        values.append(value)
        lock.unlock()
    }

    var snapshot: [Value] {
        lock.lock()
        defer { lock.unlock() }
        return values
    }
}
