import Foundation

public enum NodeTokenError: Error, Equatable, LocalizedError, Sendable {
    case empty
    case containsControlCharacters

    public var errorDescription: String? {
        switch self {
        case .empty:
            return "Token must not be empty."
        case .containsControlCharacters:
            return "Token must not contain control characters or line breaks."
        }
    }
}

/// A validated node protocol token (`X-Node-Token`, passed to the runner as
/// `AC_NODE_TOKEN`).
///
/// The raw value is deliberately hidden from descriptions so an accidental
/// `print`, string interpolation or error message cannot reveal it. Callers
/// that must hand the value to the child process use `withRawValue` or the
/// redaction helper.
public struct NodeToken: Equatable, Sendable, CustomStringConvertible, CustomDebugStringConvertible {
    public static let redactionPlaceholder = "***"

    let value: String

    /// Validate and trim a raw token.
    ///
    /// Mirrors the Python runner: surrounding whitespace is stripped, an empty
    /// value is invalid, and CR/LF (or any other control character) is
    /// rejected so the token cannot forge an environment variable or header.
    public init(validating raw: String) throws {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { throw NodeTokenError.empty }
        if trimmed.unicodeScalars.contains(where: { scalar in
            scalar.value < 0x20 || scalar.value == 0x7F
        }) {
            throw NodeTokenError.containsControlCharacters
        }
        self.value = trimmed
    }

    public var description: String { "NodeToken(<redacted>)" }
    public var debugDescription: String { description }

    /// Replace any occurrence of this token in `text` with `***`.
    public func redacting(_ text: String) -> String {
        guard !value.isEmpty else { return text }
        return text.replacingOccurrences(of: value, with: Self.redactionPlaceholder)
    }

    /// Hand the raw value to a trusted sink without exposing it in
    /// descriptions or logs.
    public func withRawValue<Result>(_ body: (String) throws -> Result) rethrows -> Result {
        try body(value)
    }
}
