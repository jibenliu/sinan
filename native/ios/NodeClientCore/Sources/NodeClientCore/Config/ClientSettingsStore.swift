import Foundation

/// Non-secret settings persisted between launches.
///
/// There is intentionally no cookie, token or actor-secret field: the trusted
/// session cookie is owned by WebKit's cookie store and copied into memory for
/// the API client; it is never written to UserDefaults or project files.
public struct PersistedClientSettings: Codable, Equatable, Sendable {
    public static let currentSchemaVersion = 1

    public let schemaVersion: Int
    public let configuration: ClientConfiguration

    public init(configuration: ClientConfiguration, schemaVersion: Int = PersistedClientSettings.currentSchemaVersion) {
        self.schemaVersion = schemaVersion
        self.configuration = configuration
    }
}

public protocol ClientSettingsStoring: Sendable {
    func load() -> ClientConfiguration?
    func save(_ configuration: ClientConfiguration)
    func reset()
}

public final class UserDefaultsClientSettingsStore: ClientSettingsStoring, @unchecked Sendable {
    public static let defaultKey = "com.agentconsistency.nodeclient.settings.v1"

    private let defaults: UserDefaults
    private let key: String

    public init(defaults: UserDefaults = .standard, key: String = UserDefaultsClientSettingsStore.defaultKey) {
        self.defaults = defaults
        self.key = key
    }

    public func load() -> ClientConfiguration? {
        guard let data = defaults.data(forKey: key) else { return nil }
        guard let settings = try? JSONDecoder().decode(PersistedClientSettings.self, from: data) else {
            return nil
        }
        guard settings.schemaVersion == PersistedClientSettings.currentSchemaVersion else {
            return nil
        }
        return settings.configuration
    }

    public func save(_ configuration: ClientConfiguration) {
        let settings = PersistedClientSettings(configuration: configuration)
        guard let data = try? JSONEncoder().encode(settings) else { return }
        defaults.set(data, forKey: key)
    }

    public func reset() {
        defaults.removeObject(forKey: key)
    }
}
