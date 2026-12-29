import Foundation

/// Non-secret console settings persisted between launches.
///
/// The node token is intentionally not a field here. Only the token *source*
/// selection is stored; the token value lives in the environment, the
/// Keychain, or the in-memory secure field.
public struct PersistedSettings: Codable, Equatable, Sendable {
    public static let currentSchemaVersion = 1

    public let schemaVersion: Int
    public let configuration: NodeConsoleConfiguration

    public init(configuration: NodeConsoleConfiguration, schemaVersion: Int = PersistedSettings.currentSchemaVersion) {
        self.schemaVersion = schemaVersion
        self.configuration = configuration
    }

    /// Session-only token selection is downgraded to `.automatic` because the
    /// secure field is never persisted; otherwise a relaunch would ask for a
    /// token that no longer exists.
    public static func sanitizedForPersistence(_ configuration: NodeConsoleConfiguration) -> NodeConsoleConfiguration {
        var sanitized = configuration
        if sanitized.tokenSource == .session {
            sanitized.tokenSource = .automatic
        }
        return sanitized
    }
}

public protocol SettingsStoring: Sendable {
    func load() -> NodeConsoleConfiguration?
    func save(_ configuration: NodeConsoleConfiguration)
    func reset()
}

/// Persists non-secret configuration as JSON in `UserDefaults`.
///
/// Project files, the repository and the app bundle are never written. The
/// Keychain token is managed separately by `KeychainTokenStore`.
public final class UserDefaultsSettingsStore: SettingsStoring, @unchecked Sendable {
    public static let defaultKey = "com.agentconsistency.nodeconsole.settings.v1"

    private let defaults: UserDefaults
    private let key: String

    public init(defaults: UserDefaults = .standard, key: String = UserDefaultsSettingsStore.defaultKey) {
        self.defaults = defaults
        self.key = key
    }

    public func load() -> NodeConsoleConfiguration? {
        guard let data = defaults.data(forKey: key) else { return nil }
        guard let settings = try? JSONDecoder().decode(PersistedSettings.self, from: data) else {
            return nil
        }
        guard settings.schemaVersion == PersistedSettings.currentSchemaVersion else {
            return nil
        }
        var configuration = settings.configuration
        if configuration.tokenSource == .session {
            configuration.tokenSource = .automatic
        }
        return configuration
    }

    public func save(_ configuration: NodeConsoleConfiguration) {
        let sanitized = PersistedSettings.sanitizedForPersistence(configuration)
        let settings = PersistedSettings(configuration: sanitized)
        guard let data = try? JSONEncoder().encode(settings) else { return }
        defaults.set(data, forKey: key)
    }

    public func reset() {
        defaults.removeObject(forKey: key)
    }
}
