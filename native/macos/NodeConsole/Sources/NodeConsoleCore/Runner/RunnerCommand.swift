import Foundation

/// A fully resolved child-process launch description for the Python node
/// runner.
///
/// The node token is passed to the child only through the `AC_NODE_TOKEN`
/// environment variable. It never appears in `arguments`, the working
/// directory, or `preview`. `description` and `debugDescription` are redacted
/// as well so an accidental log statement cannot leak it.
public struct RunnerCommand: Equatable, Sendable, CustomStringConvertible, CustomDebugStringConvertible {
    public let executableURL: URL
    public let arguments: [String]
    public let workingDirectory: URL
    public let environment: [String: String]
    public let token: NodeToken?

    public init(
        executableURL: URL,
        arguments: [String],
        workingDirectory: URL,
        environment: [String: String],
        token: NodeToken?
    ) {
        self.executableURL = executableURL
        self.arguments = arguments
        self.workingDirectory = workingDirectory
        self.environment = environment
        self.token = token
    }

    public var argv: [String] {
        [executableURL.path] + arguments
    }

    /// Human-readable command preview for the UI and diagnostic output.
    /// Shows a `AC_NODE_TOKEN=***` indicator when a token will be supplied,
    /// but never the token value.
    public var preview: String {
        var parts: [String] = []
        if token != nil {
            parts.append("AC_NODE_TOKEN=\(NodeToken.redactionPlaceholder)")
        }
        parts.append(Self.shellQuoted(executableURL.path))
        parts.append(contentsOf: arguments.map(Self.shellQuoted))
        return "cd \(Self.shellQuoted(workingDirectory.path)) && " + parts.joined(separator: " ")
    }

    public var description: String { preview }
    public var debugDescription: String { preview }

    /// Return a copy with additional arguments appended (used by diagnostics
    /// such as `--run-once`; the console itself never appends `--once`).
    public func appending(arguments extraArguments: [String]) -> RunnerCommand {
        RunnerCommand(
            executableURL: executableURL,
            arguments: arguments + extraArguments,
            workingDirectory: workingDirectory,
            environment: environment,
            token: token
        )
    }

    static func shellQuoted(_ value: String) -> String {
        let safe = CharacterSet(charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_@%+=:,./-")
        if !value.isEmpty, value.unicodeScalars.allSatisfy({ safe.contains($0) }) {
            return value
        }
        return "'" + value.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }
}
