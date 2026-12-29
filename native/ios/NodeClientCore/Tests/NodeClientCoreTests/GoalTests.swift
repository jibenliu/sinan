import Foundation
import XCTest
@testable import NodeClientCore

final class GoalTests: XCTestCase {
    func testSampleGoalIsValidAndRoundTripsThroughEditorText() throws {
        let sample = GoalText.sample()
        XCTAssertEqual(GoalValidator.validate(sample), [])
        let text = GoalText.prettyJSON(sample)
        let parsed = try GoalText.parse(text)
        XCTAssertEqual(parsed, sample)
        XCTAssertEqual(parsed.allow.count, 1)
        XCTAssertEqual(parsed.deny.count, 0)
        XCTAssertEqual(parsed.allow.first?.polarity, "ALLOW")
        XCTAssertEqual(parsed.acceptanceRefs, ["AC01"])
        XCTAssertEqual(parsed.sourceRefs, [GoalSourceRef(ref: "user-message:demo:instruction")])
        XCTAssertFalse(text.contains("\"digest\""))
    }

    func testParsesSourceRefsAsStringsOrObjectsAndEncodesObjects() throws {
        let stringForm = """
        {"instructionRef":"x","allow":[],"deny":[],"acceptanceRefs":["AC01"],"sourceRefs":["user-message:1"]}
        """
        let parsedString = try GoalText.parse(stringForm)
        XCTAssertEqual(parsedString.sourceRefs, [GoalSourceRef(ref: "user-message:1")])

        let objectForm = """
        {"instructionRef":"x","allow":[],"deny":[],"acceptanceRefs":["AC01"],"sourceRefs":[{"ref":"user-message:1","locator":"p1"}]}
        """
        let parsedObject = try GoalText.parse(objectForm)
        XCTAssertEqual(parsedObject.sourceRefs, [GoalSourceRef(ref: "user-message:1", locator: "p1")])

        let encoded = try JSONEncoder().encode(parsedObject)
        let object = try JSONSerialization.jsonObject(with: encoded) as? [String: Any]
        let refs = object?["sourceRefs"] as? [[String: Any]]
        XCTAssertEqual(refs?.first?["ref"] as? String, "user-message:1")
        XCTAssertEqual(refs?.first?["locator"] as? String, "p1")
    }

    func testRejectsEmptyAndMalformedJSONWithUsefulErrors() {
        XCTAssertThrowsError(try GoalText.parse("   ")) { error in
            XCTAssertEqual(error as? GoalParseError, .empty)
        }
        XCTAssertThrowsError(try GoalText.parse("{not json")) { error in
            guard case .invalidJSON(let message)? = error as? GoalParseError else {
                XCTFail("expected invalidJSON, got \(error)")
                return
            }
            XCTAssertFalse(message.isEmpty)
        }
        XCTAssertThrowsError(try GoalText.parse(#"{"instructionRef":"x"}"#)) { error in
            guard case .invalidJSON(let message)? = error as? GoalParseError else {
                XCTFail("expected invalidJSON, got \(error)")
                return
            }
            XCTAssertTrue(message.contains("allow") || message.contains("goal"), "message: \(message)")
        }
    }

    func testSemanticValidationCases() {
        func messages(_ mutate: (inout Goal) -> Void) -> [String] {
            var goal = GoalText.sample()
            mutate(&goal)
            return GoalValidator.validate(goal)
        }

        XCTAssertTrue(messages { $0.instructionRef = "   " }.contains { $0.contains("goal.instructionRef") })
        XCTAssertTrue(messages { $0.acceptanceRefs = [] }.contains { $0.contains("at least one") })
        XCTAssertTrue(messages { $0.acceptanceRefs = ["AC01", "AC01"] }.contains { $0.contains("duplicates") })
        XCTAssertTrue(messages { $0.acceptanceRefs = ["AC01", " "] }.contains { $0.contains("acceptanceRefs[1]") })
        XCTAssertTrue(messages { $0.sourceRefs = [] }.contains { $0.contains("sourceRefs") })
        XCTAssertTrue(messages { $0.sourceRefs = [GoalSourceRef(ref: " ")] }.contains { $0.contains("sourceRefs[0].ref") })
        XCTAssertTrue(messages { $0.allow[0].clauseId = "" }.contains { $0.contains("allow[0].clauseId") })
        XCTAssertTrue(messages { $0.allow[0].polarity = "DENY" }.contains { $0.contains("polarity must be 'ALLOW'") })
        XCTAssertTrue(messages { $0.allow[0].subject = "ROBOT" }.contains { $0.contains("subject") })
        XCTAssertTrue(messages { $0.deny = [GoalClause(clauseId: "C-ALLOW-1", sourceRef: "s", subject: "DEVELOPMENT", polarity: "DENY", objectRef: "path:x", action: "write")] }.contains { $0.contains("duplicated") })
        XCTAssertTrue(messages { $0.allow[0].conditions = [""] }.contains { $0.contains("conditions[0]") })
        XCTAssertTrue(messages { $0.allow[0].phase = " " }.contains { $0.contains("allow[0].phase") })
        XCTAssertTrue(messages { $0.sopRef = " " }.contains { $0.contains("goal.sopRef") })
    }

    func testClauseOptionalFieldsDefaultWhenOmitted() throws {
        let json = """
        {"instructionRef":"x","allow":[{"clauseId":"C1","sourceRef":"s","subject":"DEVELOPMENT","polarity":"ALLOW","objectRef":"path:a","action":"write"}],"deny":[],"acceptanceRefs":["AC01"],"sourceRefs":[{"ref":"r"}]}
        """
        let goal = try GoalText.parse(json)
        let clause = try XCTUnwrap(goal.allow.first)
        XCTAssertNil(clause.phase)
        XCTAssertEqual(clause.conditions, [])
        XCTAssertEqual(clause.exceptions, [])
        XCTAssertNil(clause.confirmedBy)
        XCTAssertNil(clause.verification)
        XCTAssertEqual(GoalValidator.validate(goal), [])
    }

    func testGoldenT42GoalIsAccepted() throws {
        let path = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent() // NodeClientCoreTests
            .deletingLastPathComponent() // Tests
            .deletingLastPathComponent() // NodeClientCore
            .deletingLastPathComponent() // ios
            .deletingLastPathComponent() // native
            .deletingLastPathComponent() // repo root
            .appendingPathComponent("quality/fixtures/t42/goldens/messages/p2-task-create.request.json")
        guard FileManager.default.fileExists(atPath: path.path) else {
            throw XCTSkip("T42 golden fixture not found at \(path.path)")
        }
        let data = try Data(contentsOf: path)
        let request = try JSONDecoder().decode(TaskCreateRequest.self, from: data)
        XCTAssertEqual(GoalValidator.validate(request.goal), [])
        XCTAssertEqual(request.goal.acceptanceRefs.count, 9)
        XCTAssertEqual(request.goal.allow.count, 3)
        XCTAssertEqual(request.goal.deny.count, 3)
    }
}
