import Foundation
import XCTest
@testable import NodeConsoleCore

final class LineDecoderTests: XCTestCase {
    func testSplitsLinesAndHandlesCRLF() {
        var decoder = LineDecoder()
        XCTAssertEqual(decoder.append(Data("alpha\nbeta\r\ngamma\n".utf8)), ["alpha", "beta", "gamma"])
        XCTAssertEqual(decoder.finish(), [])
    }

    func testBuffersPartialLinesAcrossChunks() {
        var decoder = LineDecoder()
        XCTAssertEqual(decoder.append(Data("hel".utf8)), [])
        XCTAssertEqual(decoder.append(Data("lo\nwor".utf8)), ["hello"])
        XCTAssertEqual(decoder.append(Data("ld".utf8)), [])
        XCTAssertEqual(decoder.finish(), ["world"])
        XCTAssertEqual(decoder.finish(), [])
    }

    func testDecodesMultibyteUTF8SplitAcrossChunks() {
        let text = "节点控制台 ✅\n"
        let bytes = Array(text.utf8)
        let split = bytes.count / 2
        var decoder = LineDecoder()
        XCTAssertEqual(decoder.append(Data(bytes[..<split])), [])
        XCTAssertEqual(decoder.append(Data(bytes[split...])), ["节点控制台 ✅"])
    }

    func testPreservesEmptyLinesAndFlushesTrailingCarriageReturn() {
        var decoder = LineDecoder()
        XCTAssertEqual(decoder.append(Data("a\n\nb\n".utf8)), ["a", "", "b"])
        XCTAssertEqual(decoder.append(Data("tail\r".utf8)), [])
        XCTAssertEqual(decoder.finish(), ["tail"])
    }

    func testReplacesInvalidUTF8() {
        var decoder = LineDecoder()
        let lines = decoder.append(Data([0x61, 0xFF, 0x62, 0x0A]))
        XCTAssertEqual(lines.count, 1)
        XCTAssertTrue(lines[0].hasPrefix("a"))
        XCTAssertTrue(lines[0].hasSuffix("b"))
    }
}

final class RunnerLogStoreTests: NodeConsoleTestCase {
    private let secret = "log-secret-token-999"

    func testRedactsTokenBeforeStoring() throws {
        let token = try NodeToken(validating: secret)
        let store = RunnerLogStore(capacity: 100, token: token)
        store.appendLine("env AC_NODE_TOKEN=\(secret) end", stream: .stdout)
        store.appendLine("plain line", stream: .stderr)
        store.append(text: "multi \(secret)\nsecond \(secret)", stream: .system)
        let lines = store.snapshot()
        XCTAssertEqual(lines.count, 4)
        XCTAssertFalse(lines.contains { $0.text.contains(secret) })
        XCTAssertEqual(lines[0].text, "env AC_NODE_TOKEN=*** end")
        XCTAssertEqual(lines[1].text, "plain line")
        XCTAssertEqual(lines[2].text, "multi ***")
        XCTAssertEqual(lines[3].text, "second ***")
        XCTAssertEqual(lines.map(\.stream), [.stdout, .stderr, .system, .system])
    }

    func testRedactionCatchesTokenAssembledFromChunks() throws {
        let token = try NodeToken(validating: secret)
        let store = RunnerLogStore(capacity: 100, token: token)
        var decoder = LineDecoder()
        for chunk in ["prefix \(String(secret.prefix(8)))", "\(String(secret.dropFirst(8))) suffix\n"] {
            for line in decoder.append(Data(chunk.utf8)) {
                store.appendLine(line, stream: .stdout)
            }
        }
        let lines = store.snapshot()
        XCTAssertEqual(lines.count, 1)
        XCTAssertEqual(lines[0].text, "prefix *** suffix")
    }

    func testRingBufferIsBoundedAndIDsStayMonotonic() {
        let fixed = Date(timeIntervalSince1970: 1002)
        let store = RunnerLogStore(capacity: 3, clock: { fixed })
        for index in 0..<5 {
            store.appendLine("line-\(index)", stream: .stdout)
        }
        let lines = store.snapshot()
        XCTAssertEqual(lines.map(\.text), ["line-2", "line-3", "line-4"])
        XCTAssertEqual(lines.map(\.id), [3, 4, 5])
        XCTAssertEqual(lines.first?.timestamp, fixed)
        store.clear()
        XCTAssertTrue(store.snapshot().isEmpty)
        store.appendLine("after-clear", stream: .stdout)
        XCTAssertEqual(store.snapshot().first?.id, 6, "IDs must stay monotonic so UI scroll identity never repeats")
    }

    func testOnChangeDeliversSnapshotsInOrder() {
        let store = RunnerLogStore(capacity: 10)
        let updates = EventCollector<[LogLine]>()
        let expectation = expectation(description: "three updates")
        expectation.expectedFulfillmentCount = 3
        store.setOnChange { lines in
            updates.append(lines)
            expectation.fulfill()
        }
        store.appendLine("one", stream: .stdout)
        store.appendLine("two", stream: .stderr)
        store.appendSystem("three")
        wait(for: [expectation], timeout: 3)
        let counts = updates.snapshot.map(\.count)
        XCTAssertEqual(counts, [1, 2, 3])
        XCTAssertEqual(updates.snapshot.last?.map(\.text), ["one", "two", "three"])
    }

    func testChangingRedactionTokenAppliesToSubsequentLines() throws {
        let store = RunnerLogStore(capacity: 10)
        store.appendLine("first \(secret)", stream: .stdout)
        store.setRedactionToken(try NodeToken(validating: secret))
        store.appendLine("second \(secret)", stream: .stdout)
        let lines = store.snapshot()
        XCTAssertTrue(lines[0].text.contains(secret), "lines stored before a token is configured are not rewritten")
        XCTAssertEqual(lines[1].text, "second ***")
    }

    func testDefaultCapacityIsAppliedWhenGivenZero() {
        let store = RunnerLogStore(capacity: 0)
        store.appendLine("a", stream: .stdout)
        store.appendLine("b", stream: .stdout)
        XCTAssertEqual(store.snapshot().map(\.text), ["b"])
    }
}
