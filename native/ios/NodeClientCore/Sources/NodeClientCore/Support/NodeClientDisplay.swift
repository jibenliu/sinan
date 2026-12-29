import Foundation

/// User-facing display strings for the Sinan native client.
///
/// Brand/display names use “Sinan”. Technical identifiers stay unchanged:
/// bundle ids `com.agentconsistency.*`, SwiftPM targets/products
/// (`NodeClient`, `NodeClientCore`, `NodeClientCheck`, `NodeClientMac`),
/// settings key `com.agentconsistency.nodeclient.settings.v1`, environment/CLI
/// flags and paths. The sample goal fixture text “Hello from AgentConsistency”
/// is a technical demo payload and intentionally remains unchanged.
public enum NodeClientDisplay {
    /// App display name and window title.
    public static let appName = "Sinan"
    public static let windowTitle = "Sinan"
    /// Info.plist human-readable description / About copy.
    public static let description = "Sinan native client (internal pilot build)"
}
