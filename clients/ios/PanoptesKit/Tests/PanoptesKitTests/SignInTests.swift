import Foundation
import Testing

@testable import PanoptesKit

private func documents(
    issuer: String = hubOrigin, methods: [String] = ["S256"], iss: Bool = true,
    resource: String = hubOrigin + "/mcp"
) -> FakeHub {
    FakeHub { request in
        switch request.url!.path {
        case "/.well-known/oauth-authorization-server":
            return (200, json([
                "issuer": issuer,
                "authorization_endpoint": hubOrigin + "/oauth/authorize",
                "token_endpoint": hubOrigin + "/oauth/token",
                "code_challenge_methods_supported": methods,
                "authorization_response_iss_parameter_supported": iss,
            ]))
        case "/.well-known/oauth-protected-resource/mcp":
            return (200, json(["resource": resource, "authorization_servers": [hubOrigin]]))
        default:
            return (404, Data())
        }
    }
}

private let server = AuthorizationServer(hub: hubAddress())
private let attempt = SignInAttempt(server: server, state: "the-state", verifier: "a-verifier-made-up-for-the-test")

private func callback(_ query: String) -> URL { URL(string: "io.github.grovolis.panoptes:/oauth?\(query)")! }

struct DiscoveryTests {
    @Test func theHubAtTheGivenAddressSignsTheAppIn() async throws {
        #expect(try await AuthorizationServer.discover(hubAddress(), via: documents()) == server)
    }

    @Test func aHubThatSignsInElsewhereIsRefused() async {
        await #expect(throws: HubError.signIn(AuthorizationServer.otherIssuer)) {
            try await AuthorizationServer.discover(hubAddress(), via: documents(issuer: "https://other.example.test"))
        }
    }

    @Test func aHubWithoutS256OrIssOrThisResourceIsUnfit() async {
        for hub in [documents(methods: ["plain"]), documents(iss: false), documents(resource: "https://other.example.test/mcp")] {
            await #expect(throws: HubError.unfit(AuthorizationServer.unfit)) {
                try await AuthorizationServer.discover(hubAddress(), via: hub)
            }
        }
    }

    @Test func aHubWithNoSignInAtThisAddressSaysSo() async {
        let none = FakeHub { _ in (404, Data()) }
        await #expect(throws: HubError.unfit(AuthorizationServer.notOffered)) {
            try await AuthorizationServer.discover(hubAddress(), via: none)
        }
    }

    @Test func anUnreachableHubIsUnreachable() async {
        let away = FakeHub { _ in throw Offline() }
        await #expect(throws: HubError.unreachable) { try await AuthorizationServer.discover(hubAddress(), via: away) }
    }
}

struct SignInAttemptTests {
    @Test func theSheetOpensAtTheHubWithPKCEAndTheAppsOwnRedirect() throws {
        let parts = try #require(URLComponents(url: attempt.address, resolvingAgainstBaseURL: false))
        #expect(parts.scheme == "https" && parts.host == "hub.example.test" && parts.path == "/oauth/authorize")
        let query = Dictionary(uniqueKeysWithValues: (parts.queryItems ?? []).map { ($0.name, $0.value!) })
        #expect(query == [
            "response_type": "code",
            "client_id": "https://grovolis.github.io/panoptes/clients/ios.json",
            "redirect_uri": "io.github.grovolis.panoptes:/oauth",
            "scope": "read logs act owner",
            "state": "the-state",
            // As Python's hashlib computes it for the same verifier.
            "code_challenge": "3G0KDLcKf3Jh-QJ31nMtIbGMli70p3dz9vFlUmcYzlg",
            "code_challenge_method": "S256",
            "resource": hubOrigin + "/mcp",
        ])
    }

    @Test func eachSignInHasItsOwnStateAndVerifier() {
        let one = SignInAttempt(server: server), two = SignInAttempt(server: server)
        #expect(one.state != two.state && one.verifier != two.verifier)
        #expect(one.verifier.count >= 43 && one.verifier.count <= 128)
    }

    @Test func theCodeIsTakenFromThisSignInsAnswer() throws {
        #expect(try attempt.code(from: callback("code=abc&state=the-state&iss=https%3A%2F%2Fhub.example.test")) == "abc")
    }

    @Test(arguments: [
        "code=abc&iss=https%3A%2F%2Fhub.example.test",
        "code=abc&state=another&iss=https%3A%2F%2Fhub.example.test",
        // Another sign-in's state is judged before the hub, whatever else the answer says.
        "code=abc&state=another",
        "code=abc&code=def&state=the-state&iss=https%3A%2F%2Fhub.example.test",
        "code=abc%20def&state=the-state&iss=https%3A%2F%2Fhub.example.test",
        "state=the-state&iss=https%3A%2F%2Fhub.example.test",
    ])
    func anAnswerNotForThisSignInIsRefused(query: String) {
        #expect(throws: HubError.signIn(SignInAttempt.notYours)) { try attempt.code(from: callback(query)) }
    }

    @Test func anAnswerAtAnotherAddressIsRefused() {
        let elsewhere = URL(string: "io.github.grovolis.panoptes:/other?code=abc&state=the-state&iss=https%3A%2F%2Fhub.example.test")!
        #expect(throws: HubError.signIn(SignInAttempt.notYours)) { try attempt.code(from: elsewhere) }
    }

    @Test(arguments: ["code=abc&state=the-state", "code=abc&state=the-state&iss=https%3A%2F%2Fother.example.test"])
    func anAnswerFromAnotherServerIsRefused(query: String) {
        #expect(throws: HubError.signIn(SignInAttempt.notTheHub)) { try attempt.code(from: callback(query)) }
    }

    @Test func theOwnersRefusalIsSaid() {
        #expect(throws: HubError.signIn(SignInAttempt.denied)) {
            try attempt.code(from: callback("error=access_denied&state=the-state&iss=https%3A%2F%2Fhub.example.test"))
        }
    }

    @Test func anErrorTheAppDoesNotKnowIsNotRepeated() {
        #expect(throws: HubError.signIn("The hub refused to sign the app in (an error the app does not know). Sign in again.")) {
            try attempt.code(from: callback("error=%3Cb%3Ex%3C%2Fb%3E&state=the-state&iss=https%3A%2F%2Fhub.example.test"))
        }
    }

    @Test func theCodeIsExchangedWithTheVerifierForBoundCredentials() async throws {
        let hub = FakeHub { _ in (200, issuedBody("access-1", "refresh-1")) }
        let now = Date(timeIntervalSince1970: 1_800_000_000)
        let issued = try await attempt.exchange("abc", via: hub, now: now)
        #expect(issued.hub == hubAddress() && issued.expiresAt == now.addingTimeInterval(3600))
        let request = try #require(hub.requests.first)
        #expect(request.url!.absoluteString == hubOrigin + "/oauth/token")
        #expect(form(request) == [
            "grant_type": "authorization_code", "code": "abc",
            "redirect_uri": "io.github.grovolis.panoptes:/oauth",
            "client_id": "https://grovolis.github.io/panoptes/clients/ios.json",
            "code_verifier": "a-verifier-made-up-for-the-test", "resource": hubOrigin + "/mcp",
        ])
    }

    @Test func aLostAnswerReplaysTheCodeSoThatTheHubEndsTheGrant() async {
        let hub = FakeHub { _ in throw Offline() }
        await #expect(throws: HubError.signIn(SignInAttempt.lost)) { try await attempt.exchange("abc", via: hub) }
        #expect(hub.requests.count == 2)
        #expect(form(hub.requests[0]) == form(hub.requests[1]))
    }

    @Test(arguments: [
        (200, issuedBody("a", "r", expiresIn: true)),
        (200, issuedBody("a", "r", expiresIn: 0)),
        (200, issuedBody("a", "r", expiresIn: 86_401)),
        (200, issuedBody("a", "r", expiresIn: 3600.5)),
        (200, issuedBody("a b", "r")),
        (200, json(["access_token": "a", "refresh_token": "r", "token_type": "mac", "expires_in": 3600])),
        (400, json(["error": "invalid_grant"])),
    ])
    func anAnswerThatIsNotCredentialsIsRefused(status: Int, body: Data) async {
        let hub = FakeHub { _ in (status, body) }
        await #expect(throws: HubError.signIn(SignInAttempt.codeRefused)) { try await attempt.exchange("abc", via: hub) }
    }

    @Test func aLifetimeOfOneSecondIsALifetime() async throws {
        let hub = FakeHub { _ in (200, issuedBody("a", "r", expiresIn: 1)) }
        _ = try await attempt.exchange("abc", via: hub)
    }
}

struct CredentialsTests {
    @Test func theTokensAreNeverInADescription() {
        let held = credentials(access: "secret-access", refresh: "secret-refresh")
        for text in [String(describing: held), String(reflecting: held), "\(held)"] {
            #expect(!text.contains("secret"))
        }
    }

    @Test func credentialsAreRenewedAMinuteBeforeTheyEnd() {
        #expect(credentials(expiresIn: 59).due())
        #expect(!credentials(expiresIn: 120).due())
    }

    @Test func aRenewalAsksTheHubThatIssuedThem() async throws {
        let hub = FakeHub { _ in (200, issuedBody("access-2", "refresh-2")) }
        let renewed = try await credentials().refreshed(via: hub)
        #expect(renewed.accessToken == "access-2" && renewed.refreshToken == "refresh-2")
        #expect(hub.requests[0].url!.absoluteString == hubOrigin + "/oauth/token")
        #expect(form(hub.requests[0]) == [
            "grant_type": "refresh_token", "refresh_token": "refresh-1",
            "client_id": "https://grovolis.github.io/panoptes/clients/ios.json", "resource": hubOrigin + "/mcp",
        ])
    }

    @Test(arguments: ["invalid_grant", "invalid_client"])
    func anEndedGrantSignsTheAppOut(error: String) async {
        let hub = FakeHub { _ in (400, json(["error": error])) }
        await #expect(throws: HubError.signedOut) { try await credentials().refreshed(via: hub) }
    }

    @Test func revokingSendsTheRefreshToken() async {
        let hub = FakeHub { _ in (200, Data()) }
        #expect(await credentials().revoke(via: hub))
        #expect(form(hub.requests[0]) == ["token": "refresh-1", "client_id": "https://grovolis.github.io/panoptes/clients/ios.json"])
    }
}
