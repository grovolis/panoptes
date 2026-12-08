import PanoptesKit
import SwiftUI

/// Runs one of the owner's acts on a screen: busy while it runs, the screen read again after it,
/// the hub's own sentence when it refuses, and the sign-in screen when the hub ended the grant.
@MainActor @Observable
final class Attempt {
    private(set) var busy = false
    var refusal: String?

    func run(
        _ model: AppModel, then reload: ReloadAction, _ work: () async throws(HubError) -> Void
    ) async {
        busy = true
        defer { busy = false }
        do {
            try await work()
            await reload()
        } catch .signedOut {
            model.signedOutByHub()
        } catch {
            refusal = error.sentence
        }
    }
}

extension View {
    /// The hub's sentence, when it refused the last act.
    func refusals(_ attempt: Attempt) -> some View {
        alert(
            "The hub refused", isPresented: .constant(attempt.refusal != nil), presenting: attempt.refusal
        ) { _ in
            Button("OK") { attempt.refusal = nil }
        } message: { sentence in
            Text(verbatim: sentence)
        }
    }
}
