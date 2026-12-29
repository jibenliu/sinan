import Foundation

/// Resolves the `uv` executable used to launch `uv run python -m node.runner`.
///
/// A `.app` launched from Finder receives a minimal `PATH`, so the resolver
/// also searches the common user/tool locations where `uv`, `codex` and
/// `claude` are typically installed. The child process environment gets the
/// same directories appended to `PATH` (see `RunnerCommandBuilder`).
public struct ExecutableResolver: Sendable {
    public let environment: [String: String]
    public let homeDirectory: String

    public init(environment: [String: String] = ProcessInfo.processInfo.environment, homeDirectory: String? = nil) {
        self.environment = environment
        self.homeDirectory = homeDirectory ?? environment["HOME"] ?? NSHomeDirectory()
    }

    public func resolveUV(explicit: String?) -> URL? {
        resolve(executableNamed: "uv", explicit: explicit)
    }

    public func resolve(executableNamed name: String, explicit: String?) -> URL? {
        if let explicit {
            let trimmed = explicit.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty {
                let expanded = PathUtilities.expandTilde(trimmed, homeDirectory: homeDirectory)
                let candidate = URL(fileURLWithPath: expanded, isDirectory: false).standardizedFileURL
                return PathUtilities.isExecutableFile(candidate) ? candidate : nil
            }
        }

        let searchDirectories = Self.searchDirectories(environment: environment, homeDirectory: homeDirectory)
        var seen = Set<String>()
        for directory in searchDirectories where seen.insert(directory).inserted {
            let candidate = URL(fileURLWithPath: directory, isDirectory: true)
                .appendingPathComponent(name, isDirectory: false)
                .standardizedFileURL
            if PathUtilities.isExecutableFile(candidate) {
                return candidate
            }
        }
        return nil
    }

    /// Directories searched for `uv` and other harness CLIs.
    public static func searchDirectories(environment: [String: String], homeDirectory: String) -> [String] {
        var directories: [String] = []
        if let path = environment["PATH"] {
            directories.append(contentsOf: path.split(separator: ":", omittingEmptySubsequences: true).map {
                PathUtilities.expandTilde(String($0), homeDirectory: homeDirectory)
            })
        }
        directories.append(contentsOf: standardDirectories(homeDirectory: homeDirectory))
        return directories
    }

    public static func standardDirectories(homeDirectory: String) -> [String] {
        [
            "\(homeDirectory)/.local/bin",
            "\(homeDirectory)/.cargo/bin",
            "/opt/homebrew/bin",
            "/usr/local/bin",
            "/usr/bin",
            "/bin",
            "/usr/sbin",
            "/sbin",
        ]
    }

    /// Build a `PATH` that preserves the inherited entries and appends the
    /// standard tool directories missing from it. This keeps a Finder-launched
    /// console able to find `uv`, `codex` and `claude` as well as shells and
    /// basic utilities used by the runner.
    public static func enrichedPATH(_ existing: String?, homeDirectory: String) -> String {
        var entries: [String] = []
        var seen = Set<String>()
        func append(_ raw: String) {
            let value = PathUtilities.expandTilde(raw.trimmingCharacters(in: .whitespacesAndNewlines), homeDirectory: homeDirectory)
            guard !value.isEmpty else { return }
            if seen.insert(value).inserted {
                entries.append(value)
            }
        }
        if let existing {
            for entry in existing.split(separator: ":", omittingEmptySubsequences: true) {
                append(String(entry))
            }
        }
        for directory in standardDirectories(homeDirectory: homeDirectory) {
            append(directory)
        }
        return entries.joined(separator: ":")
    }
}
