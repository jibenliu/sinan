import Foundation

/// User-facing failure for a task mutation (P3 goal revision, P4 control,
/// Q6 audit read). `shouldRefresh` tells the caller to re-fetch task detail and
/// list after a conflict/stale-state rejection, without fabricating success.
public struct MutationFailure: Equatable, Sendable {
    public let title: String
    public let message: String
    public let hint: String?
    public let code: String?
    public let shouldRefresh: Bool

    public init(
        title: String,
        message: String,
        hint: String? = nil,
        code: String? = nil,
        shouldRefresh: Bool = false
    ) {
        self.title = title
        self.message = message
        self.hint = hint
        self.code = code
        self.shouldRefresh = shouldRefresh
    }

    /// Single-line form used in banners and CLI diagnostics.
    public var combinedText: String {
        [title, message, hint].compactMap { value in
            guard let value, !value.isEmpty else { return nil }
            return value
        }.joined(separator: " — ")
    }
}

enum MutationSupport {
    /// Stable 64-bit FNV-1a hex digest used only to keep goal-revision
    /// idempotency keys compact and deterministic for an identical payload.
    static func fnv1a64Hex(_ text: String) -> String {
        var hash: UInt64 = 0xcbf29ce484222325
        for byte in text.utf8 {
            hash ^= UInt64(byte)
            hash = hash &* 0x100000001b3
        }
        let hex = String(hash, radix: 16)
        return String(repeating: "0", count: max(0, 16 - hex.count)) + hex
    }

    /// Canonical compact JSON for a goal-revision payload; used only for the
    /// client-side idempotency key, never sent or logged.
    static func canonicalJSON<T: Encodable>(_ value: T) -> String {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys, .withoutEscapingSlashes]
        guard let data = try? encoder.encode(value), let text = String(data: data, encoding: .utf8) else {
            return ""
        }
        return text
    }

    static func trimmed(_ value: String) -> String {
        value.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    static func containsControlCharacters(_ value: String, allowNewlines: Bool = false) -> Bool {
        value.unicodeScalars.contains { scalar in
            if allowNewlines && (scalar == "\n" || scalar == "\t") { return false }
            return scalar.value < 0x20 || scalar.value == 0x7F
        }
    }

    static func isNonNegativeInteger(_ value: String) -> Bool {
        let trimmed = trimmed(value)
        guard !trimmed.isEmpty else { return false }
        return trimmed.unicodeScalars.allSatisfy { $0.value >= 48 && $0.value <= 57 }
    }
}
