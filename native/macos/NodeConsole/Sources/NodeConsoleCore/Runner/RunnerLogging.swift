import Foundation

public enum LogStream: String, Equatable, Sendable {
    case stdout
    case stderr
    case system

    public var label: String {
        switch self {
        case .stdout: return "OUT"
        case .stderr: return "ERR"
        case .system: return "SYS"
        }
    }
}

public struct LogLine: Identifiable, Equatable, Sendable {
    public let id: Int
    public let timestamp: Date
    public let stream: LogStream
    public let text: String

    public init(id: Int, timestamp: Date, stream: LogStream, text: String) {
        self.id = id
        self.timestamp = timestamp
        self.stream = stream
        self.text = text
    }
}

/// Incrementally splits a byte stream into text lines.
///
/// Handles partial lines, CRLF terminators and multi-byte UTF-8 sequences
/// split across pipe reads (bytes are buffered until the newline before
/// decoding). Call `finish()` on EOF to flush a trailing unterminated line.
public struct LineDecoder: Sendable {
    private var buffer: [UInt8] = []

    public init() {}

    public mutating func append(_ data: Data) -> [String] {
        guard !data.isEmpty else { return [] }
        buffer.append(contentsOf: data)
        var lines: [String] = []
        var start = 0
        for index in buffer.indices where buffer[index] == 0x0A {
            var end = index
            if end > start && buffer[end - 1] == 0x0D {
                end -= 1
            }
            lines.append(Self.decode(buffer[start..<end]))
            start = index + 1
        }
        if start > 0 {
            buffer.removeFirst(start)
        }
        return lines
    }

    public mutating func finish() -> [String] {
        guard !buffer.isEmpty else { return [] }
        var end = buffer.count
        if buffer[end - 1] == 0x0D {
            end -= 1
        }
        let line = Self.decode(buffer[0..<end])
        buffer.removeAll(keepingCapacity: false)
        return [line]
    }

    private static func decode(_ bytes: ArraySlice<UInt8>) -> String {
        String(decoding: bytes, as: UTF8.self)
    }
}

/// Thread-safe, bounded ring buffer of runner logs with token redaction.
///
/// Every line is passed through `NodeToken.redacting` before it is stored, so
/// even if the Python runner or a harness echoes the environment, the token
/// value never reaches the UI, copy-to-clipboard or system logs.
public final class RunnerLogStore: @unchecked Sendable {
    public let capacity: Int

    private let lock = NSLock()
    private let notifications = DispatchQueue(label: "com.agentconsistency.nodeconsole.log-notifications")
    private let clock: @Sendable () -> Date
    private var lines: [LogLine] = []
    private var nextID = 1
    private var token: NodeToken?
    private var observer: (@Sendable ([LogLine]) -> Void)?

    public init(
        capacity: Int = 1000,
        token: NodeToken? = nil,
        clock: @escaping @Sendable () -> Date = { Date() }
    ) {
        self.capacity = max(1, capacity)
        self.token = token
        self.clock = clock
    }

    public func setRedactionToken(_ token: NodeToken?) {
        lock.lock()
        self.token = token
        lock.unlock()
    }

    public func setOnChange(_ observer: (@Sendable ([LogLine]) -> Void)?) {
        lock.lock()
        self.observer = observer
        lock.unlock()
    }

    public func append(text: String, stream: LogStream) {
        let parts = text.split(separator: "\n", omittingEmptySubsequences: false)
        lock.lock()
        for part in parts {
            var line = String(part)
            if line.hasSuffix("\r") {
                line.removeLast()
            }
            appendLocked(line, stream: stream)
        }
        let snapshot = lines
        let observer = self.observer
        if let observer {
            notifications.async { observer(snapshot) }
        }
        lock.unlock()
    }

    public func appendLine(_ line: String, stream: LogStream) {
        lock.lock()
        appendLocked(line, stream: stream)
        let snapshot = lines
        let observer = self.observer
        if let observer {
            notifications.async { observer(snapshot) }
        }
        lock.unlock()
    }

    public func appendSystem(_ text: String) {
        append(text: text, stream: .system)
    }

    public func snapshot() -> [LogLine] {
        lock.lock()
        defer { lock.unlock() }
        return lines
    }

    public var lineCount: Int {
        lock.lock()
        defer { lock.unlock() }
        return lines.count
    }

    public func clear() {
        lock.lock()
        lines.removeAll(keepingCapacity: true)
        let snapshot = lines
        let observer = self.observer
        if let observer {
            notifications.async { observer(snapshot) }
        }
        lock.unlock()
    }

    private func appendLocked(_ raw: String, stream: LogStream) {
        let redacted = token?.redacting(raw) ?? raw
        let line = LogLine(id: nextID, timestamp: clock(), stream: stream, text: redacted)
        nextID += 1
        lines.append(line)
        if lines.count > capacity {
            lines.removeFirst(lines.count - capacity)
        }
    }
}
