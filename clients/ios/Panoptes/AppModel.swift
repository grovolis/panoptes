import AuthenticationServices
import Foundation
import Observation
import PanoptesKit
import SwiftUI

/// Whether the app is signed in, and to which hub.
@MainActor @Observable
final class AppModel {
    enum Phase {
        case signedOut
        case signingIn
        case signedIn(Hub)
    }

    private(set) var phase: Phase = .signedOut
    /// The sentence to show on the sign-in screen, when the last attempt failed.
    var problem: String?
    /// The issue a tapped notification asked to open, until the screens have opened it.
    var opening: Int?

    static let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "0.0.0"
    private let transport = URLSessionTransport()

    init() {
        if let kept = Keychain.load() { phase = .signedIn(hub(kept)) }
    }

    private func hub(_ credentials: Credentials) -> Hub {
        Hub(credentials: credentials, transport: transport, appVersion: Self.version) { renewed in
            Keychain.save(renewed)
        }
    }

    /// Signs in through the hub's own pages in the system's sign-in sheet, where a password, an
    /// authenticator's code and a passkey all work as they do in the browser.
    func signIn(typed: String, session: WebAuthenticationSession) async {
        problem = nil
        phase = .signingIn
        do {
            let address = try HubAddress(typed)
            let server = try await AuthorizationServer.discover(address, via: transport)
            let attempt = SignInAttempt(server: server)
            let answer: URL
            do {
                // Ephemeral, so that the hub's session cookie stays in the sheet and goes with it.
                answer = try await session.authenticate(
                    using: attempt.address, callback: .customScheme(OAuth.callbackScheme),
                    preferredBrowserSession: .ephemeral, additionalHeaderFields: [:])
            } catch let error as ASWebAuthenticationSessionError where error.code == .canceledLogin {
                phase = .signedOut
                return
            }
            let code = try attempt.code(from: answer)
            let credentials = try await attempt.exchange(code, via: transport)
            let hub = hub(credentials)
            // Refused before anything is kept, if the hub is of a version this app does not read.
            do {
                _ = try await hub.identify()
            } catch {
                _ = await hub.signOut()
                throw error
            }
            Keychain.save(credentials)
            phase = .signedIn(hub)
        } catch let error as HubError {
            problem = error.sentence
            phase = .signedOut
        } catch {
            problem = HubError.unreachable.sentence
            phase = .signedOut
        }
    }

    func signOut() async {
        if case .signedIn(let hub) = phase { _ = await hub.signOut() }
        Keychain.forget()
        phase = .signedOut
    }

    /// The hub ended the grant: forget it, and say so on the sign-in screen.
    func signedOutByHub() {
        Keychain.forget()
        problem = HubError.signedOut.sentence
        phase = .signedOut
    }
}
