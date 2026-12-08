import CryptoKit
import Foundation

/// Signing the app in by OAuth, as `pan` does it (`clients/cli/src/pan/oauth.py`), with the
/// system's sign-in sheet in place of a loopback listener: the hub's documents must name the very
/// address the owner gave, the answer must carry this sign-in's `state` and the hub's `iss`
/// (RFC 9207), and the code is worth nothing without the verifier only the app holds (PKCE).
public enum OAuth {
    /// The app's client metadata document, which the hub knows by this address without fetching it.
    public static let clientID = "https://grovolis.github.io/panoptes/clients/ios.json"
    public static let callbackScheme = "io.github.grovolis.panoptes"
    public static let redirectURI = "io.github.grovolis.panoptes:/oauth"
    /// Every scope, so that the owner decides on the consent page; logs and act start unticked.
    public static let scopes = "read logs act owner"
}

/// Where the hub signs the app in, once its documents have been checked against its address.
public struct AuthorizationServer: Sendable, Equatable {
    public let hub: HubAddress

    public var issuer: String { hub.origin }
    public var resource: String { hub.origin + "/mcp" }
    var authorizationEndpoint: URL { hub.at("/oauth/authorize") }
    var tokenEndpoint: URL { hub.at("/oauth/token") }
    var revocationEndpoint: URL { hub.at("/oauth/revoke") }

    static let notOffered = "This hub offers no sign-in at this address. Give the address it is set to as PANOPTES_LAN_URL or PANOPTES_PUBLIC_URL."
    static let otherIssuer = "The hub signs in at another address than the one given, so the app did not sign in. Give the address the hub is set to."
    static let unfit = "The hub does not sign in as this app expects. Update the hub, or the app, to the same version."

    /// The hub at `hub`'s authorisation server, which must be the hub itself at that very address,
    /// offering S256 and `iss` on every answer.
    public static func discover(_ hub: HubAddress, via transport: any HTTPTransport) async throws(HubError) -> Self {
        let server = try await document(hub.at("/.well-known/oauth-authorization-server"), transport)
        guard server["issuer"] as? String == hub.origin else { throw .signIn(otherIssuer) }
        let found = Self(hub: hub)
        let methods = server["code_challenge_methods_supported"] as? [String] ?? []
        let resource = try await document(hub.at("/.well-known/oauth-protected-resource/mcp"), transport)
        let servers = resource["authorization_servers"] as? [String] ?? []
        guard server["authorization_endpoint"] as? String == found.authorizationEndpoint.absoluteString,
            server["token_endpoint"] as? String == found.tokenEndpoint.absoluteString,
            methods.contains("S256"),
            server["authorization_response_iss_parameter_supported"] as? Bool == true,
            resource["resource"] as? String == found.resource,
            servers.contains(hub.origin)
        else { throw .unfit(unfit) }
        return found
    }

    private static func document(_ url: URL, _ transport: any HTTPTransport) async throws(HubError) -> [String: Any] {
        let (data, response): (Data, HTTPURLResponse)
        do {
            (data, response) = try await transport.send(URLRequest(url: url))
        } catch {
            throw .unreachable
        }
        if response.statusCode == 404 { throw .unfit(notOffered) }
        if response.statusCode >= 500 { throw .unreachable }
        guard response.statusCode == 200,
            let found = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { throw .unfit(unfit) }
        return found
    }
}

/// One sign-in, from the address the sheet opens to the code the hub sends back.
public struct SignInAttempt: Sendable {
    public let server: AuthorizationServer
    let state: String
    let verifier: String

    public init(server: AuthorizationServer) {
        self.init(server: server, state: Self.random(32), verifier: Self.random(64))
    }

    init(server: AuthorizationServer, state: String, verifier: String) {
        self.server = server
        self.state = state
        self.verifier = verifier
    }

    /// Where the sign-in sheet opens: the hub's own sign-in and consent pages.
    public var address: URL {
        var parts = URLComponents(url: server.authorizationEndpoint, resolvingAgainstBaseURL: false)!
        let query = [
            ("response_type", "code"),
            ("client_id", OAuth.clientID),
            ("redirect_uri", OAuth.redirectURI),
            ("scope", OAuth.scopes),
            ("state", state),
            ("code_challenge", Self.challenge(verifier)),
            ("code_challenge_method", "S256"),
            ("resource", server.resource),
        ]
        parts.percentEncodedQuery = formEncoded(query)
        return parts.url!
    }

    static let notYours = "The answer that came back was not for this sign-in, so the app did not use it. Sign in again."
    static let notTheHub = "The answer that came back did not come from the hub the app asked, so the app did not use it. Sign in again."
    static let denied = "You did not allow the app on the hub's consent page."
    static let codeRefused = "The hub did not take the sign-in code. Sign in again."
    static let lost = "The hub's answer to the sign-in did not arrive, so the app has asked the hub to end what it made. Sign in again."

    /// The code in the address the sheet came back with, or why the app will not use it: the
    /// `state` first, since an answer for another sign-in says nothing the app should read; then
    /// `iss`, whether or not the answer is an error (RFC 9207).
    public func code(from callback: URL) throws(HubError) -> String {
        guard let parts = URLComponents(url: callback, resolvingAgainstBaseURL: false),
            parts.scheme == OAuth.callbackScheme, parts.path == "/oauth"
        else { throw .signIn(Self.notYours) }
        let items = parts.queryItems ?? []
        var values: [String: String] = [:]
        for item in items {
            // A name given twice could be read either way, so neither is.
            guard values[item.name] == nil, let value = item.value else { throw .signIn(Self.notYours) }
            values[item.name] = value
        }
        guard let state = values["state"], Self.same(state, self.state) else { throw .signIn(Self.notYours) }
        guard values["iss"] == server.issuer else { throw .signIn(Self.notTheHub) }
        if let error = values["error"] {
            if error == "access_denied" { throw .signIn(Self.denied) }
            let known = error.allSatisfy { $0 == "_" || ("a"..."z").contains($0) } && error.count <= 64
            throw .signIn("The hub refused to sign the app in (\(known ? error : "an error the app does not know")). Sign in again.")
        }
        guard let code = values["code"], Token.fits(code) else { throw .signIn(Self.notYours) }
        return code
    }

    /// The credentials the hub issues for `code`.
    public func exchange(_ code: String, via transport: any HTTPTransport, now: Date = .now) async throws(HubError) -> Credentials {
        let request = URLRequest.form(server.tokenEndpoint, [
            ("grant_type", "authorization_code"),
            ("code", code),
            ("redirect_uri", OAuth.redirectURI),
            ("client_id", OAuth.clientID),
            ("code_verifier", verifier),
            ("resource", server.resource),
        ])
        let data: Data, response: HTTPURLResponse
        do {
            (data, response) = try await transport.send(request)
        } catch {
            // The hub may have made a grant whose tokens never arrived. The same code once more is
            // a replay, which ends that grant rather than leaving it unseen.
            _ = try? await transport.send(request)
            throw .signIn(Self.lost)
        }
        guard let issued = Credentials.issued(data, response, now: now, hub: server.hub) else {
            throw .signIn(Self.codeRefused)
        }
        return issued
    }

    static func challenge(_ verifier: String) -> String {
        base64URL(Data(SHA256.hash(data: Data(verifier.utf8))))
    }

    static func random(_ bytes: Int) -> String {
        var generator = SystemRandomNumberGenerator()
        return base64URL(Data((0..<bytes).map { _ in UInt8.random(in: .min ... .max, using: &generator) }))
    }

    static func base64URL(_ data: Data) -> String {
        data.base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }

    /// Compared in time that does not depend on where they first differ.
    static func same(_ a: String, _ b: String) -> Bool {
        let x = Array(a.utf8), y = Array(b.utf8)
        guard x.count == y.count else { return false }
        return zip(x, y).reduce(UInt8(0)) { $0 | ($1.0 ^ $1.1) } == 0
    }
}

enum Token {
    /// Visible ASCII, as a header value must be, and far above any token's length.
    static func fits(_ text: String) -> Bool {
        (1...512).contains(text.utf8.count) && text.utf8.allSatisfy { (0x21...0x7E).contains($0) }
    }
}
