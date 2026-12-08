import CryptoKit
import PanoptesKit
import Security
import SwiftUI
import UIKit
import UserNotifications

/// This phone's own key for what the hub seals for it: made here, kept in the keychain on this
/// device only, and never sent; the hub gets the public half when the phone is paired.
enum PushKey {
    private static let service = "io.github.grovolis.panoptes.push"

    private static var query: [String: Any] {
        [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service, kSecAttrAccount as String: "key"]
    }

    static func load() -> P256.KeyAgreement.PrivateKey? {
        var found: AnyObject?
        var asked = query
        asked[kSecReturnData as String] = true
        asked[kSecMatchLimit as String] = kSecMatchLimitOne
        guard SecItemCopyMatching(asked as CFDictionary, &found) == errSecSuccess, let data = found as? Data else {
            return nil
        }
        return try? P256.KeyAgreement.PrivateKey(rawRepresentation: data)
    }

    /// The key, made the first time.
    static func current() -> P256.KeyAgreement.PrivateKey {
        if let kept = load() { return kept }
        let made = P256.KeyAgreement.PrivateKey()
        let attributes: [String: Any] = [
            kSecValueData as String: made.rawRepresentation,
            // Readable on a locked phone after its first unlock, so that a notification opens.
            kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly,
        ]
        SecItemAdd(query.merging(attributes) { $1 } as CFDictionary, nil)
        return made
    }

    static func forget() { SecItemDelete(query as CFDictionary) }
}

/// Apple's side of notifications: registering this phone, and what a tapped notification opens.
@MainActor @Observable
final class NotificationsDelegate: NSObject, UIApplicationDelegate, @preconcurrency UNUserNotificationCenterDelegate {
    /// Told Apple's token for this phone, or why there is none.
    @ObservationIgnored var registered: ((Result<Data, any Error>) -> Void)?
    /// Told the issue a tapped notification is about.
    @ObservationIgnored var opened: ((Int) -> Void)?

    func application(
        _ application: UIApplication, didFinishLaunchingWithOptions options: [UIApplication.LaunchOptionsKey: Any]?
    ) -> Bool {
        UNUserNotificationCenter.current().delegate = self
        return true
    }

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken token: Data) {
        registered?(.success(token))
    }

    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: any Error) {
        registered?(.failure(error))
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse
    ) async {
        // The issue is inside the sealed blob, so only this phone's key can say which it is.
        guard let blob = response.notification.request.content.userInfo["p"] as? String,
            let key = PushKey.load(), let words = try? Push.open(blob, with: key), let issue = words.issue
        else { return }
        opened?(issue)
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter, willPresent notification: UNNotification
    ) async -> UNNotificationPresentationOptions {
        [.banner, .sound]
    }
}

enum Notifications {
    static let key = "notificationsOn"

    /// Registers with Apple and pairs this phone with the hub, as turning notifications on does
    /// and as each launch does again, since Apple may give the phone a new token.
    @MainActor static func pair(_ hub: Hub, _ delegate: NotificationsDelegate) async throws {
        let token = try await register(delegate)
        _ = try await hub.pair(
            token: token, key: PushKey.current().publicKey, environment: environment, name: UIDevice.current.name)
    }

    /// The sentence for why notifications could not be turned on.
    static func sentence(_ error: any Error) -> String {
        switch error {
        case Refused.byOwner: "Notifications are off for Panoptes in the iPhone's Settings."
        case let error as HubError: error.sentence
        default: "This copy of the app cannot receive notifications. A build from the App Store or TestFlight can."
        }
    }

    /// Apple's environment this build's token belongs to.
    static var environment: PushEnvironment {
        #if DEBUG
            .sandbox
        #else
            .production
        #endif
    }

    /// Asks the owner, then Apple, for notifications; Apple's token for this phone.
    @MainActor static func register(_ delegate: NotificationsDelegate) async throws -> Data {
        let center = UNUserNotificationCenter.current()
        guard try await center.requestAuthorization(options: [.alert, .sound, .badge]) else {
            throw Refused.byOwner
        }
        return try await withCheckedThrowingContinuation { continuation in
            delegate.registered = { result in
                delegate.registered = nil
                continuation.resume(with: result)
            }
            UIApplication.shared.registerForRemoteNotifications()
        }
    }

    enum Refused: Error { case byOwner }
}
