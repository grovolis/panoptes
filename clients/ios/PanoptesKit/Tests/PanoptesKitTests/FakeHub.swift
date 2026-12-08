import Foundation

@testable import PanoptesKit

/// Answers as a hub would, noting every request it was sent.
final class FakeHub: HTTPTransport, @unchecked Sendable {
    typealias Answer = (status: Int, body: Data)

    private let lock = NSLock()
    private var handler: @Sendable (URLRequest) throws -> Answer
    private var sent: [URLRequest] = []

    init(_ handler: @escaping @Sendable (URLRequest) throws -> Answer) {
        self.handler = handler
    }

    var requests: [URLRequest] { lock.withLock { sent } }

    func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        let handler = lock.withLock {
            sent.append(request)
            return self.handler
        }
        let answer = try handler(request)
        let response = HTTPURLResponse(
            url: request.url!, statusCode: answer.status, httpVersion: "HTTP/1.1",
            headerFields: ["Content-Type": "application/json"])!
        return (answer.body, response)
    }
}

let hubOrigin = "https://hub.example.test"

func hubAddress() -> HubAddress { try! HubAddress(hubOrigin) }

func json(_ value: Any) -> Data { try! JSONSerialization.data(withJSONObject: value) }

func fixture(_ name: String) -> Data {
    let url = Bundle.module.url(forResource: name, withExtension: "json", subdirectory: "Fixtures")!
    return try! Data(contentsOf: url)
}

/// The form fields of a request the app posted.
func form(_ request: URLRequest) -> [String: String] {
    let text = String(decoding: request.httpBody ?? Data(), as: UTF8.self)
    var parts = URLComponents()
    parts.percentEncodedQuery = text
    return Dictionary(uniqueKeysWithValues: (parts.queryItems ?? []).map { ($0.name, $0.value ?? "") })
}

func credentials(expiresIn seconds: TimeInterval = 3600, access: String = "access-1", refresh: String = "refresh-1") -> Credentials {
    Credentials(hub: hubAddress(), accessToken: access, refreshToken: refresh, expiresAt: .now.addingTimeInterval(seconds))
}

func issuedBody(_ access: String, _ refresh: String, expiresIn: Any = 3600) -> Data {
    json(["access_token": access, "refresh_token": refresh, "token_type": "Bearer", "expires_in": expiresIn])
}

struct Offline: Error {}
