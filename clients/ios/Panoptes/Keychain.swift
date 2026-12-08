import Foundation
import PanoptesKit
import Security

/// The grant's credentials, kept in the keychain on this device only: never in a backup, never
/// synced, readable after the first unlock so that a notification can be read on a locked phone.
enum Keychain {
    private static let service = "io.github.grovolis.panoptes"
    private static let account = "credentials"

    private static var query: [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
    }

    static func load() -> Credentials? {
        var found: AnyObject?
        var asked = query
        asked[kSecReturnData as String] = true
        asked[kSecMatchLimit as String] = kSecMatchLimitOne
        guard SecItemCopyMatching(asked as CFDictionary, &found) == errSecSuccess,
            let data = found as? Data
        else { return nil }
        return try? JSONDecoder().decode(Credentials.self, from: data)
    }

    static func save(_ credentials: Credentials) {
        guard let data = try? JSONEncoder().encode(credentials) else { return }
        let attributes: [String: Any] = [
            kSecValueData as String: data,
            kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly,
        ]
        if SecItemUpdate(query as CFDictionary, attributes as CFDictionary) == errSecItemNotFound {
            SecItemAdd(query.merging(attributes) { $1 } as CFDictionary, nil)
        }
    }

    static func forget() {
        SecItemDelete(query as CFDictionary)
    }
}
