import XCTest
@testable import NodeClientCore

/// Display/branding assertions for the Sinan rename. Technical identifiers and
/// the sample goal fixture payload stay unchanged.
final class DisplayBrandingTests: XCTestCase {
    func testUserFacingDisplayStringsUseSinan() {
        XCTAssertEqual(NodeClientDisplay.appName, "Sinan")
        XCTAssertEqual(NodeClientDisplay.windowTitle, "Sinan")
        XCTAssertEqual(NodeClientDisplay.description, "Sinan native client (internal pilot build)")
    }

    func testTechnicalIdentifiersAndSampleFixtureRemainUnchanged() {
        XCTAssertEqual(UserDefaultsClientSettingsStore.defaultKey, "com.agentconsistency.nodeclient.settings.v1")
        XCTAssertTrue(TaskControlKind.requestStop.defaultReason.hasPrefix("native client:"))
        XCTAssertTrue(GoalText.sample().instructionRef.contains("Hello from AgentConsistency"))
        XCTAssertTrue(GoalText.sample().sourceRefs.contains { $0.ref == "user-message:demo:instruction" })
    }
}
