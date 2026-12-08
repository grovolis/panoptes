import CryptoKit
import Foundation

/// What the hub sealed for this phone: the alert's own words, and the issue a tap opens. Shown
/// as text, never as markup, as everything from the hub is.
public struct PushWords: Decodable, Sendable, Equatable {
    public let v: Int
    public let title: String
    public let body: String
    public let issue: Int?
    public let at: Int
}

public enum PushError: Error, Equatable {
    /// Not a blob this version of the app opens, or not sealed for this phone.
    case unreadable
}

/// Opens what the hub seals (`notify/push.py`): `0x01`, the ephemeral P-256 key (65 bytes,
/// X9.63), a 12-byte nonce, then AES-256-GCM's ciphertext and tag, under a key derived by
/// HKDF-SHA256 from the agreement of the ephemeral key with this phone's, salted with the
/// ephemeral key. The relay and Apple see only this blob.
public enum Push {
    static let info = Data("panoptes push v1".utf8)

    public static func open(_ blob: String, with key: P256.KeyAgreement.PrivateKey) throws(PushError) -> PushWords {
        guard let raw = Data(base64URL: blob), raw.count > 1 + 65 + 12 + 16, raw.first == 1 else {
            throw .unreadable
        }
        let ephemeral = raw.subdata(in: 1..<66)
        let nonce = raw.subdata(in: 66..<78)
        let sealed = raw.subdata(in: 78..<raw.count)
        do {
            let spoken = try P256.KeyAgreement.PublicKey(x963Representation: ephemeral)
            let shared = try key.sharedSecretFromKeyAgreement(with: spoken)
            let derived = shared.hkdfDerivedSymmetricKey(
                using: SHA256.self, salt: ephemeral, sharedInfo: info, outputByteCount: 32)
            let box = try AES.GCM.SealedBox(
                nonce: AES.GCM.Nonce(data: nonce), ciphertext: sealed.dropLast(16), tag: sealed.suffix(16))
            let plain = try AES.GCM.open(box, using: derived)
            return try JSONDecoder().decode(PushWords.self, from: plain)
        } catch {
            throw .unreadable
        }
    }

    /// The phone's public key as pairing sends it: X9.63, base64url without padding.
    public static func spoken(_ key: P256.KeyAgreement.PublicKey) -> String {
        key.x963Representation.base64URL
    }
}

/// Which of Apple's push services the app's build talks to.
public enum PushEnvironment: String, Sendable { case sandbox, production }

extension Hub {
    /// Pairs this phone for alerts: Apple's token for it, its public key, the environment and its
    /// name. Pairing again, as after a new token, replaces it.
    public func pair(token: Data, key: P256.KeyAgreement.PublicKey, environment: PushEnvironment, name: String)
        async throws(HubError) -> Tuned
    {
        try await call(
            "device",
            [
                "action": .string("pair"),
                "token": .string(token.map { String(format: "%02x", $0) }.joined()),
                "key": .string(Push.spoken(key)),
                "environment": .string(environment.rawValue),
                "name": .string(name),
            ])
    }

    public func unpair() async throws(HubError) -> Tuned {
        try await call("device", ["action": .string("unpair")])
    }
}

extension Data {
    init?(base64URL text: String) {
        var plain = text.replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        plain += String(repeating: "=", count: (4 - plain.count % 4) % 4)
        self.init(base64Encoded: plain)
    }

    var base64URL: String {
        base64EncodedString().replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }
}
