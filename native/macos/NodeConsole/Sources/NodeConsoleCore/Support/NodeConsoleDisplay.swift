import Foundation

/// User-facing display strings for the Sinan Node Console.
///
/// Brand/display names use “Sinan”. Technical identifiers stay unchanged:
/// bundle id `com.agentconsistency.nodeconsole`, executable/package
/// `NodeConsole`/`NodeConsoleCheck`, settings key
/// `com.agentconsistency.nodeconsole.settings.v1`, Keychain service/account
/// `com.agentconsistency.nodeconsole`/`node-token`, `.agentconsistency/*`
/// workspace/store defaults, `AC_*`/`NODECONSOLE_*` environment variables and
/// CLI flags.
public enum NodeConsoleDisplay {
    /// Window title and StatusHeader name.
    public static let appName = "Sinan Node Console"
    /// Info.plist human-readable description / About copy.
    public static let appDescription = "Sinan managed-node console (internal pilot build)"
    /// Configuration label and repository-validation wording.
    public static let checkoutLabel = "Sinan checkout"
    /// Keychain item label (display metadata only; service/account identify
    /// the item).
    public static let tokenLabel = "Sinan Node Token"
}
