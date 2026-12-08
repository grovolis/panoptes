import LocalAuthentication
import SwiftUI

/// The owner's choice to lock the app behind Face ID, Touch ID or the device's passcode, kept on
/// this device only.
enum Lock {
    static let key = "lockWithFaceID"

    /// Asks the device's owner to prove it; whether they did.
    @MainActor static func unlock(_ reason: String) async -> Bool {
        let context = LAContext()
        var problem: NSError?
        // The passcode stands in when biometrics are off or fail, as the system offers it.
        guard context.canEvaluatePolicy(.deviceOwnerAuthentication, error: &problem) else { return false }
        return (try? await context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason)) ?? false
    }
}

/// Over the app while it is locked, and in the app switcher, so that what the hub said is not
/// seen by someone else holding the phone.
struct LockedView: View {
    let unlock: () -> Void

    var body: some View {
        VStack(spacing: 16) {
            Image(systemName: "lock.fill").font(.largeTitle)
            Text("Panoptes is locked").font(.headline)
            Button("Unlock", action: unlock).buttonStyle(.borderedProminent)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(.background)
        .accessibilityAddTraits(.isModal)
    }
}
