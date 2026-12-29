import Darwin
import Foundation

/// Minimal POSIX-socket HTTP/1.1 test server bound to 127.0.0.1 with an
/// ephemeral port. It records each request and replies with `Connection:
/// close`, which is enough for the console's simple GET probes and keeps the
/// tests independent of Python or network access.
final class LoopbackTestServer: @unchecked Sendable {
    struct Request: Sendable, Equatable {
        let method: String
        let path: String
        let headers: [String: String]
    }

    struct Response: Sendable {
        var status: Int = 200
        var statusText: String = "OK"
        var headers: [String: String] = ["Content-Type": "application/json"]
        var body: Data = Data()
        var delay: TimeInterval = 0
    }

    typealias Handler = @Sendable (Request) -> Response

    private let handler: Handler
    private let lock = NSLock()
    private var recorded: [Request] = []
    private var listenFD: Int32 = -1
    private var port: UInt16 = 0

    init(handler: @escaping Handler) {
        self.handler = handler
    }

    deinit {
        stop()
    }

    var baseURL: String {
        "http://127.0.0.1:\(port)"
    }

    var requests: [Request] {
        lock.lock()
        defer { lock.unlock() }
        return recorded
    }

    func start() throws {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else {
            throw NSError(domain: "LoopbackTestServer", code: Int(errno))
        }
        var reuse: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &reuse, socklen_t(MemoryLayout<Int32>.size))

        var address = sockaddr_in()
        address.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        address.sin_family = sa_family_t(AF_INET)
        address.sin_port = 0
        address.sin_addr = in_addr(s_addr: inet_addr("127.0.0.1"))

        let bindResult = withUnsafePointer(to: &address) { pointer in
            pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) { socketAddress in
                bind(fd, socketAddress, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        guard bindResult == 0 else {
            close(fd)
            throw NSError(domain: "LoopbackTestServer", code: Int(errno))
        }

        var boundAddress = sockaddr_in()
        var boundLength = socklen_t(MemoryLayout<sockaddr_in>.size)
        let nameResult = withUnsafeMutablePointer(to: &boundAddress) { pointer in
            pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) { socketAddress in
                getsockname(fd, socketAddress, &boundLength)
            }
        }
        guard nameResult == 0 else {
            close(fd)
            throw NSError(domain: "LoopbackTestServer", code: Int(errno))
        }

        guard listen(fd, 16) == 0 else {
            close(fd)
            throw NSError(domain: "LoopbackTestServer", code: Int(errno))
        }

        lock.lock()
        listenFD = fd
        port = UInt16(bigEndian: boundAddress.sin_port)
        lock.unlock()

        DispatchQueue.global(qos: .userInitiated).async { [self] in
            acceptLoop(fd: fd)
        }
    }

    func stop() {
        lock.lock()
        let fd = listenFD
        listenFD = -1
        lock.unlock()
        if fd >= 0 {
            shutdown(fd, SHUT_RDWR)
            close(fd)
        }
    }

    private func acceptLoop(fd: Int32) {
        while true {
            var clientAddress = sockaddr_in()
            var clientLength = socklen_t(MemoryLayout<sockaddr_in>.size)
            let client = withUnsafeMutablePointer(to: &clientAddress) { pointer in
                pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) { socketAddress in
                    accept(fd, socketAddress, &clientLength)
                }
            }
            if client < 0 {
                break
            }
            DispatchQueue.global(qos: .userInitiated).async { [self] in
                handleConnection(client)
            }
        }
    }

    private func handleConnection(_ client: Int32) {
        defer { close(client) }
        var noSigPipe: Int32 = 1
        setsockopt(client, SOL_SOCKET, SO_NOSIGPIPE, &noSigPipe, socklen_t(MemoryLayout<Int32>.size))

        var requestData = Data()
        var buffer = [UInt8](repeating: 0, count: 4096)
        while requestData.range(of: Data("\r\n\r\n".utf8)) == nil {
            let count = buffer.withUnsafeMutableBytes { raw in
                recv(client, raw.baseAddress, raw.count, 0)
            }
            if count <= 0 {
                break
            }
            requestData.append(contentsOf: buffer[0..<count])
        }
        guard let request = Self.parseRequest(requestData) else {
            return
        }
        lock.lock()
        recorded.append(request)
        lock.unlock()

        let response = handler(request)
        if response.delay > 0 {
            Thread.sleep(forTimeInterval: response.delay)
        }
        var head = "HTTP/1.1 \(response.status) \(response.statusText)\r\n"
        for (key, value) in response.headers {
            head += "\(key): \(value)\r\n"
        }
        head += "Content-Length: \(response.body.count)\r\n"
        head += "Connection: close\r\n\r\n"
        var payload = Data(head.utf8)
        payload.append(response.body)
        payload.withUnsafeBytes { raw in
            var sent = 0
            while sent < raw.count {
                let result = send(client, raw.baseAddress!.advanced(by: sent), raw.count - sent, 0)
                if result <= 0 {
                    break
                }
                sent += result
            }
        }
    }

    private static func parseRequest(_ data: Data) -> Request? {
        guard let text = String(data: data, encoding: .utf8) else { return nil }
        let lines = text.components(separatedBy: "\r\n")
        guard let requestLine = lines.first else { return nil }
        let parts = requestLine.split(separator: " ", maxSplits: 2, omittingEmptySubsequences: true)
        guard parts.count >= 2 else { return nil }
        var headers: [String: String] = [:]
        for line in lines.dropFirst() {
            guard let colon = line.firstIndex(of: ":") else { continue }
            let name = line[..<colon].trimmingCharacters(in: .whitespaces).lowercased()
            let value = line[line.index(after: colon)...].trimmingCharacters(in: .whitespaces)
            if !name.isEmpty {
                headers[name] = value
            }
        }
        return Request(method: String(parts[0]), path: String(parts[1]), headers: headers)
    }
}
