import Foundation
import Testing

@testable import PanoptesKit

struct TransportTests {
    /// A redirect would carry the grant's token, in its header or its form, to wherever it pointed.
    @Test func noRedirectIsFollowed() async {
        let session = URLSession(configuration: .ephemeral)
        let task = session.dataTask(with: URL(string: "https://hub.example.test/mcp")!)
        let redirected = HTTPURLResponse(
            url: URL(string: "https://hub.example.test/mcp")!, statusCode: 307, httpVersion: "HTTP/1.1",
            headerFields: ["Location": "https://elsewhere.example.test/"])!
        let followed = await NoRedirects().urlSession(
            session, task: task, willPerformHTTPRedirection: redirected,
            newRequest: URLRequest(url: URL(string: "https://elsewhere.example.test/")!))
        #expect(followed == nil)
    }
}
