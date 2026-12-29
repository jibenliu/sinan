import Foundation
import XCTest
@testable import NodeClientCore

final class TaskWebLinkTests: XCTestCase {
    func testBuildsTaskEvidenceDeepLinkOnHTTPSOrigin() throws {
        let base = try BaseURL.parse("https://sinan.example.com")
        let url = try XCTUnwrap(TaskWebLinkBuilder.taskURL(baseURL: base, projectID: "P9", taskID: "task-1"))
        XCTAssertEqual(url.absoluteString, "https://sinan.example.com/?project=P9&task=task-1&tab=evidence")
        XCTAssertEqual(TaskWebLinkBuilder.evidenceURL(baseURL: base, projectID: "P9", taskID: "task-1"), url)

        let components = try XCTUnwrap(URLComponents(url: url, resolvingAgainstBaseURL: false))
        XCTAssertEqual(components.scheme, "https")
        XCTAssertEqual(components.host, "sinan.example.com")
        XCTAssertEqual(components.path, "/")
        XCTAssertEqual(components.queryItems?.map(\.name), ["project", "task", "tab"])
        XCTAssertEqual(components.queryItems?.map(\.value), ["P9", "task-1", "evidence"])
    }

    func testBuildsOnHTTPOriginWithPortAndOtherTabs() throws {
        let evidence = try XCTUnwrap(
            TaskWebLinkBuilder.taskURL(
                baseURLString: "http://127.0.0.1:8081",
                projectID: "P9",
                taskID: "ios-task-1",
                tab: .evidence
            )
        )
        XCTAssertEqual(evidence.absoluteString, "http://127.0.0.1:8081/?project=P9&task=ios-task-1&tab=evidence")

        let trailingSlash = try XCTUnwrap(
            TaskWebLinkBuilder.taskURL(
                baseURLString: "http://127.0.0.1:8081/",
                projectID: "P9",
                taskID: "t1",
                tab: .overview
            )
        )
        XCTAssertEqual(trailingSlash.absoluteString, "http://127.0.0.1:8081/?project=P9&task=t1&tab=overview")

        for tab in TaskWebTab.allCases {
            let url = try XCTUnwrap(
                TaskWebLinkBuilder.taskURL(
                    baseURLString: "https://sinan.example.com",
                    projectID: "P9",
                    taskID: "t1",
                    tab: tab
                )
            )
            XCTAssertTrue(url.absoluteString.hasSuffix("&tab=\(tab.rawValue)"), tab.rawValue)
        }
    }

    func testPercentEncodesProjectTaskAndTabValues() throws {
        let project = "P 9/alpha?beta&gamma=delta+epsilon#frag:colon"
        let task = "task/1 with space + ampersand& equals= hash# question?"
        let url = try XCTUnwrap(
            TaskWebLinkBuilder.taskURL(
                baseURLString: "https://sinan.example.com",
                projectID: project,
                taskID: task,
                tab: .evidence
            )
        )
        XCTAssertFalse(url.absoluteString.contains(" "))
        XCTAssertTrue(
            url.absoluteString.contains("project=P%209%2Falpha%3Fbeta%26gamma%3Ddelta%2Bepsilon%23frag%3Acolon")
        )
        XCTAssertTrue(
            url.absoluteString.contains("task=task%2F1%20with%20space%20%2B%20ampersand%26%20equals%3D%20hash%23%20question%3F")
        )
        XCTAssertTrue(url.absoluteString.hasSuffix("&tab=evidence"))
        XCTAssertFalse(url.absoluteString.contains("+"), "'+' must be percent-encoded so URLSearchParams does not decode it as space")

        // Round-trip through URLComponents/URLSearchParams decoding semantics.
        let components = try XCTUnwrap(URLComponents(url: url, resolvingAgainstBaseURL: false))
        let items = components.queryItems ?? []
        XCTAssertEqual(items.count, 3)
        XCTAssertEqual(items.first { $0.name == "project" }?.value, project)
        XCTAssertEqual(items.first { $0.name == "task" }?.value, task)
        XCTAssertEqual(items.first { $0.name == "tab" }?.value, "evidence")
        XCTAssertEqual(components.scheme, "https")
        XCTAssertEqual(components.host, "sinan.example.com")
        XCTAssertEqual(components.path, "/")
    }

    func testTrimsIdentifierWhitespaceAndRejectsInvalidInputs() throws {
        let trimmed = try XCTUnwrap(
            TaskWebLinkBuilder.taskURL(
                baseURLString: "https://sinan.example.com",
                projectID: "  P9  ",
                taskID: "  task-1  "
            )
        )
        XCTAssertEqual(trimmed.absoluteString, "https://sinan.example.com/?project=P9&task=task-1&tab=evidence")

        // Non-http(s) or path/query/credential-bearing origins are rejected by
        // the same BaseURL rules as Settings.
        for bad in [
            "ftp://sinan.example.com",
            "https://sinan.example.com/app",
            "https://sinan.example.com?x=1",
            "https://sinan.example.com#frag",
            "https://user:pass@sinan.example.com",
            "not a url",
            "",
        ] {
            XCTAssertNil(
                TaskWebLinkBuilder.taskURL(baseURLString: bad, projectID: "P9", taskID: "task-1"),
                bad
            )
        }

        let base = try BaseURL.parse("https://sinan.example.com")
        XCTAssertNil(TaskWebLinkBuilder.taskURL(baseURL: base, projectID: "", taskID: "task-1"))
        XCTAssertNil(TaskWebLinkBuilder.taskURL(baseURL: base, projectID: "  ", taskID: "task-1"))
        XCTAssertNil(TaskWebLinkBuilder.taskURL(baseURL: base, projectID: "P9", taskID: ""))
        XCTAssertNil(TaskWebLinkBuilder.taskURL(baseURL: base, projectID: "P9", taskID: "task\n1"))
        XCTAssertNil(TaskWebLinkBuilder.taskURL(baseURL: base, projectID: "P9\u{0000}", taskID: "task-1"))
        XCTAssertNil(TaskWebLinkBuilder.taskURL(baseURL: base, projectID: "P9", taskID: "task\u{007F}1"))
    }

    func testEncodeQueryValueUsesUnreservedCharactersOnly() {
        XCTAssertEqual(TaskWebLinkBuilder.encodeQueryValue("AZaz09-._~"), "AZaz09-._~")
        XCTAssertEqual(
            TaskWebLinkBuilder.encodeQueryValue("a b+c/d?e&f=g#h:é"),
            "a%20b%2Bc%2Fd%3Fe%26f%3Dg%23h%3A%C3%A9"
        )
    }
}
