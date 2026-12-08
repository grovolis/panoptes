import CryptoKit
import Foundation
import Testing

@testable import PanoptesKit

private struct Vector: Decodable {
    let phonePrivate: String
    let phonePublic: String
    let blob: String
    let words: PushWords
}

/// Sealed by the hub with fixed keys (`scripts/ios_fixtures.py`), so that the two sides agree.
private func vector() throws -> Vector {
    let decoder = JSONDecoder()
    decoder.keyDecodingStrategy = .convertFromSnakeCase
    return try decoder.decode(Vector.self, from: fixture("push_vector"))
}

private func phone(_ vector: Vector) throws -> P256.KeyAgreement.PrivateKey {
    try P256.KeyAgreement.PrivateKey(rawRepresentation: try #require(Data(base64URL: vector.phonePrivate)))
}

struct PushTests {
    @Test func whatTheHubSealedOpensWithThePhonesKey() throws {
        let given = try vector()
        let key = try phone(given)
        #expect(try Push.open(given.blob, with: key) == given.words)
        #expect(Push.spoken(key.publicKey) == given.phonePublic)
    }

    @Test func anotherPhonesKeyOpensNothing() throws {
        #expect(throws: PushError.unreadable) { try Push.open(try vector().blob, with: P256.KeyAgreement.PrivateKey()) }
    }

    @Test func aBlobChangedOnTheWayOpensNothing() throws {
        let given = try vector()
        var raw = try #require(Data(base64URL: given.blob))
        raw[raw.count - 1] ^= 1
        #expect(throws: PushError.unreadable) { try Push.open(raw.base64URL, with: try phone(given)) }
        #expect(throws: PushError.unreadable) { try Push.open("not a blob", with: try phone(given)) }
        raw = try #require(Data(base64URL: given.blob))
        raw[0] = 2
        #expect(throws: PushError.unreadable) { try Push.open(raw.base64URL, with: try phone(given)) }
    }

    @Test func pairingSendsTheTokenAsHexAndTheKeyAsTheHubReadsIt() async throws {
        let fake = FakeHub { _ in (200, fixture("tuned")) }
        let shared = Hub(credentials: credentials(), transport: fake, appVersion: "0.1.0") { _ in }
        let key = P256.KeyAgreement.PrivateKey()
        _ = try await shared.pair(token: Data([0xAB, 0x01]), key: key.publicKey, environment: .sandbox, name: "My iPhone")
        let body = try #require(try JSONSerialization.jsonObject(with: fake.requests.last!.httpBody!) as? [String: Any])
        let arguments = try #require((body["params"] as? [String: Any])?["arguments"] as? [String: String])
        #expect(arguments["token"] == "ab01" && arguments["environment"] == "sandbox")
        #expect(arguments["key"] == Push.spoken(key.publicKey))
        #expect(Data(base64URL: arguments["key"]!)?.count == 65)
    }
}
