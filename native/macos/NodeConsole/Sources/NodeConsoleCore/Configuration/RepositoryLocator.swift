import Foundation

/// Locates the Sinan checkout that hosts the `node/runner` package.
///
/// Discovery order:
/// 1. `AC_REPO_ROOT` (when it points at a valid checkout)
/// 2. the working directory and its ancestors
/// 3. the running executable and its ancestors (covers `swift run` and a
///    `.app` bundle sitting inside the checkout)
public struct RepositoryLocator: Sendable {
    public let environment: [String: String]
    public let currentDirectory: URL
    public let executableURL: URL?

    public init(
        environment: [String: String] = ProcessInfo.processInfo.environment,
        currentDirectory: URL? = nil,
        executableURL: URL? = nil
    ) {
        self.environment = environment
        self.currentDirectory = currentDirectory
            ?? URL(fileURLWithPath: FileManager.default.currentDirectoryPath, isDirectory: true)
        self.executableURL = executableURL ?? Bundle.main.executableURL
    }

    public func locate() -> URL? {
        let homeDirectory = environment["HOME"] ?? NSHomeDirectory()

        if let override = environment["AC_REPO_ROOT"]?.trimmingCharacters(in: .whitespacesAndNewlines),
           !override.isEmpty {
            let candidate = PathUtilities.resolve(override, relativeTo: currentDirectory, homeDirectory: homeDirectory)
            if Self.isRepositoryRoot(candidate) {
                return candidate
            }
        }

        for candidate in Self.ancestors(startingAt: currentDirectory, includeStart: true) {
            if Self.isRepositoryRoot(candidate) {
                return candidate
            }
        }

        if let executableURL {
            let resolved = executableURL.resolvingSymlinksInPath().standardizedFileURL
            for candidate in Self.ancestors(startingAt: resolved, includeStart: false) {
                if Self.isRepositoryRoot(candidate) {
                    return candidate
                }
            }
        }

        return nil
    }

    /// A checkout must have the Python project manifest and the node runner
    /// package entrypoint (legacy checkouts still use a flat `runner.py`);
    /// this avoids treating an arbitrary ancestor as a repo root.
    public static func isRepositoryRoot(_ url: URL) -> Bool {
        PathUtilities.isRegularFile(url.appendingPathComponent("pyproject.toml"))
            && (
                PathUtilities.isRegularFile(url.appendingPathComponent("node/runner/__init__.py"))
                    || PathUtilities.isRegularFile(url.appendingPathComponent("node/runner.py"))
            )
    }

    static func ancestors(startingAt url: URL, includeStart: Bool, maxDepth: Int = 16) -> [URL] {
        var results: [URL] = []
        var current = url.standardizedFileURL
        if !includeStart {
            current = current.deletingLastPathComponent()
        }
        var depth = 0
        while depth < maxDepth {
            results.append(current)
            let parent = current.deletingLastPathComponent()
            if parent.path == current.path || parent.path == "/" && current.path == "/" {
                break
            }
            if parent.path == current.path {
                break
            }
            current = parent
            depth += 1
            if current.path == "/" {
                results.append(current)
                break
            }
        }
        return results
    }
}
