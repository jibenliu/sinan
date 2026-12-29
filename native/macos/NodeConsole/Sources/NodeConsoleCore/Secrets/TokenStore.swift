import Foundation
import Security

/// Storage abstraction for the node token. The production implementation is
/// `KeychainTokenStore`; tests and previews use `InMemoryTokenStore`.
public protocol TokenStoring: Sendable {
    func readToken() throws -> String?
    func saveToken(_ raw: String) throws
    func deleteToken() throws
}

public enum KeychainTokenError: Error, Equatable, LocalizedError, Sendable {
    case unexpectedStatus(OSStatus)
    case encodingFailed

    public var errorDescription: String? {
        switch self {
        case .unexpectedStatus(let status):
            if let message = SecCopyErrorMessageString(status, nil) as String? {
                return "Keychain error \(status): \(message)"
            }
            return "Keychain error \(status)."
        case .encodingFailed:
            return "The Keychain token could not be decoded as UTF-8."
        }
    }
}

/// Stores the node token as a generic password in the user's login Keychain.
///
/// The token is only written when the user explicitly chooses "Save to
/// Keychain" (or the equivalent API call). It is never written to project
/// files, `UserDefaults`, or command-line arguments.
public struct KeychainTokenStore: TokenStoring, Sendable {
    public static let defaultService = "com.agentconsistency.nodeconsole"
    public static let defaultAccount = "node-token"
    /// Display label written when an item is created. Lookup/update/delete use
    /// `defaultService` + `defaultAccount`; existing items created before the
    /// Sinan rename keep their old label until recreated.
    public static let defaultLabel = NodeConsoleDisplay.tokenLabel

    public let service: String
    public let account: String

    public init(
        service: String = KeychainTokenStore.defaultService,
        account: String = KeychainTokenStore.defaultAccount
    ) {
        self.service = service
        self.account = account
    }

    private var baseQuery: [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
    }

    public func readToken() throws -> String? {
        var query = baseQuery
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        if status == errSecItemNotFound {
            return nil
        }
        guard status == errSecSuccess else {
            throw KeychainTokenError.unexpectedStatus(status)
        }
        guard let data = result as? Data else {
            return nil
        }
        guard let raw = String(data: data, encoding: .utf8) else {
            throw KeychainTokenError.encodingFailed
        }
        return raw
    }

    public func saveToken(_ raw: String) throws {
        guard let data = raw.data(using: .utf8) else {
            throw KeychainTokenError.encodingFailed
        }
        var addQuery = baseQuery
        addQuery[kSecValueData as String] = data
        addQuery[kSecAttrLabel as String] = Self.defaultLabel
        addQuery[kSecAttrDescription as String] = "Node protocol token (X-Node-Token)"
        let addStatus = SecItemAdd(addQuery as CFDictionary, nil)
        if addStatus == errSecDuplicateItem {
            let updateStatus = SecItemUpdate(
                baseQuery as CFDictionary,
                [kSecValueData as String: data] as CFDictionary
            )
            guard updateStatus == errSecSuccess else {
                throw KeychainTokenError.unexpectedStatus(updateStatus)
            }
            return
        }
        guard addStatus == errSecSuccess else {
            throw KeychainTokenError.unexpectedStatus(addStatus)
        }
    }

    public func deleteToken() throws {
        let status = SecItemDelete(baseQuery as CFDictionary)
        if status == errSecSuccess || status == errSecItemNotFound {
            return
        }
        throw KeychainTokenError.unexpectedStatus(status)
    }
}

/// Thread-safe in-memory token store for tests and SwiftUI previews.
public final class InMemoryTokenStore: TokenStoring, @unchecked Sendable {
    private let lock = NSLock()
    private var value: String?

    public init(initial: String? = nil) {
        self.value = initial
    }

    public func readToken() throws -> String? {
        lock.lock()
        defer { lock.unlock() }
        return value
    }

    public func saveToken(_ raw: String) throws {
        lock.lock()
        defer { lock.unlock() }
        value = raw
    }

    public func deleteToken() throws {
        lock.lock()
        defer { lock.unlock() }
        value = nil
    }
}
