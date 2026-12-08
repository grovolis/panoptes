import Foundation

/// What the hub issued the app, bound to the hub that issued it: sent to no other.
public struct Credentials: Codable, Sendable, Equatable {
    public let hub: HubAddress
    let accessToken: String
    let refreshToken: String
    public let expiresAt: Date

    /// Renewed this long before it ends, so that an access token never ends half-way through a call.
    static let early: TimeInterval = 60

    public func due(now: Date = .now) -> Bool { expiresAt.addingTimeInterval(-Self.early) <= now }

    static func issued(_ data: Data, _ response: HTTPURLResponse, now: Date, hub: HubAddress) -> Credentials? {
        guard response.statusCode == 200,
            let body = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
            let access = body["access_token"] as? String, Token.fits(access),
            let refresh = body["refresh_token"] as? String, Token.fits(refresh),
            (body["token_type"] as? String)?.lowercased() == "bearer",
            let lifetime = integer(body["expires_in"]), (1...86_400).contains(lifetime)
        else { return nil }
        return Credentials(
            hub: hub, accessToken: access, refreshToken: refresh,
            expiresAt: now.addingTimeInterval(TimeInterval(lifetime)))
    }

    /// The next access and refresh token, which the hub rotates on each use. The caller must never
    /// present the same refresh token twice: the hub takes a second use for a stolen copy and ends
    /// the grant.
    public func refreshed(via transport: any HTTPTransport, now: Date = .now) async throws(HubError) -> Credentials {
        let request = URLRequest.form(hub.at("/oauth/token"), [
            ("grant_type", "refresh_token"),
            ("refresh_token", refreshToken),
            ("client_id", OAuth.clientID),
            ("resource", hub.origin + "/mcp"),
        ])
        let data: Data, response: HTTPURLResponse
        do {
            (data, response) = try await transport.send(request)
        } catch {
            throw .unreachable
        }
        if response.statusCode >= 500 { throw .unreachable }
        if let issued = Credentials.issued(data, response, now: now, hub: hub) { return issued }
        let error = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["error"] as? String
        if [400, 401].contains(response.statusCode), ["invalid_grant", "invalid_client"].contains(error) {
            throw .signedOut
        }
        throw .unfit("The hub refused to renew the app's access.")
    }

    /// Ends the grant at the hub, by its refresh token, which lasts as long as the grant does.
    /// The hub answers the same whether or not the token was in force (RFC 7009).
    public func revoke(via transport: any HTTPTransport) async -> Bool {
        let request = URLRequest.form(hub.at("/oauth/revoke"), [
            ("token", refreshToken), ("client_id", OAuth.clientID),
        ])
        guard let (_, response) = try? await transport.send(request) else { return false }
        return response.statusCode == 200
    }
}

extension Credentials: CustomStringConvertible, CustomDebugStringConvertible {
    // Never the tokens, so that no log or crash report can show them.
    public var description: String { "Credentials(hub: \(hub.origin), expiresAt: \(expiresAt))" }
    public var debugDescription: String { description }
}

/// A JSON number that is a whole number, as the hub sends one. Foundation reads `true` and `1`
/// alike as an `NSNumber`, so a boolean is told apart by its Core Foundation type.
func integer(_ value: Any?) -> Int? {
    guard let number = value as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID() else { return nil }
    return value as? Int
}
