import Foundation

/// Every way talking to a hub can fail, each with the sentence the app shows. Of what a server
/// sends, only a refusal's `detail` is shown, which the contract holds to a sentence the hub wrote;
/// before discovery has checked the server, nothing it sends is shown at all.
public enum HubError: Error, Equatable, Sendable {
    case address(String)
    case unreachable
    /// The server answered, but not as a Panoptes hub signing this app in would.
    case unfit(String)
    case signIn(String)
    /// The grant has ended: revoked, expired, or its refresh token used twice.
    case signedOut
    case version(hub: String)
    case refused(Refusal)
    case unreadable

    public var sentence: String {
        switch self {
        case .address(let said), .unfit(let said), .signIn(let said): said
        case .unreachable: "The hub could not be reached. Check the address and your connection."
        case .signedOut: "The hub has ended this sign-in. Sign in again."
        case .version(let hub):
            "This app does not speak to a hub of version \(hub). Update the hub or the app."
        case .refused(let refusal): refusal.detail
        case .unreadable: "The hub's answer could not be read. Update the app to the hub's version."
        }
    }
}
