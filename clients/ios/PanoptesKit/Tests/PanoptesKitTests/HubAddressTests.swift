import Testing

@testable import PanoptesKit

struct HubAddressTests {
    @Test(arguments: [
        ("https://hub.example.test", "https://hub.example.test"),
        ("hub.example.test", "https://hub.example.test"),
        ("  HTTPS://Hub.Example.Test/  ", "https://hub.example.test"),
        ("https://hub.example.test:8443", "https://hub.example.test:8443"),
        ("http://127.0.0.1:7266", "http://127.0.0.1:7266"),
        ("http://localhost:7266", "http://localhost:7266"),
        ("http://[::1]:7266", "http://[::1]:7266"),
    ])
    func anAddressIsKeptAsTheHubsOrigin(typed: String, origin: String) throws {
        #expect(try HubAddress(typed).origin == origin)
    }

    @Test(arguments: [
        "http://hub.example.test",
        "http://192.168.1.20:7266",
        "http://127.0.0.2:7266",
    ])
    func plainHTTPIsRefusedOffThisDevice(typed: String) {
        #expect(throws: HubError.address(HubAddress.notHTTPS)) { try HubAddress(typed) }
    }

    @Test(arguments: [
        "https://hub.example.test/panoptes",
        "https://hub.example.test/?x=1",
        "https://hub.example.test/#x",
        "https://owner:secret@hub.example.test",
    ])
    func anythingButTheOriginIsRefused(typed: String) {
        #expect(throws: HubError.address(HubAddress.notOrigin)) { try HubAddress(typed) }
    }

    @Test(arguments: ["", "   ", "https://"])
    func nothingLikeAnAddressIsRefused(typed: String) {
        #expect(throws: HubError.address(HubAddress.unreadable)) { try HubAddress(typed) }
    }
}
