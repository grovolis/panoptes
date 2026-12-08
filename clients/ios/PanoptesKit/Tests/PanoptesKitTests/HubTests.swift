import Foundation
import Testing

@testable import PanoptesKit

/// Saved credentials, as the app's keychain would hold them.
private final class Kept: @unchecked Sendable {
    private let lock = NSLock()
    private var kept: [Credentials] = []
    var saved: [Credentials] { lock.withLock { kept } }
    func save(_ credentials: Credentials) { lock.withLock { kept.append(credentials) } }
}

private func hub(_ fake: FakeHub, credentials held: Credentials = credentials(), kept: Kept = Kept()) -> Hub {
    Hub(credentials: held, transport: fake, appVersion: "0.1.0") { kept.save($0) }
}

/// The hub's answers by method and tool, as the made-up hub gave them (`scripts/ios_fixtures.py`).
private func scene(_ request: URLRequest) -> FakeHub.Answer {
    switch (request.value(forHTTPHeaderField: "MCP-Method"), request.value(forHTTPHeaderField: "MCP-Name")) {
    case ("server/discover", _): (200, fixture("discover"))
    case ("tools/call", "overview"): (200, fixture("overview"))
    case ("tools/call", "list_issues"): (200, fixture("list_issues"))
    case ("tools/call", "get"): (200, fixture("get_issue"))
    case ("tools/call", "read_logs"): (200, fixture("refused_scope"))
    default: (404, Data())
    }
}

private func body(_ request: URLRequest) throws -> [String: Any] {
    try #require(try JSONSerialization.jsonObject(with: request.httpBody ?? Data()) as? [String: Any])
}

struct HubTests {
    @Test func theHubIsIdentifiedAsAPanoptesHubOfAVersionTheAppReads() async throws {
        #expect(try await hub(FakeHub(scene)).identify() == HubIdentity(version: "0.1.0"))
    }

    @Test func aServerThatIsNotPanoptesIsRefused() async throws {
        var other = try #require(try JSONSerialization.jsonObject(with: fixture("discover")) as? [String: Any])
        var result = other["result"] as! [String: Any]
        result["_meta"] = ["io.modelcontextprotocol/serverInfo": ["name": "elsewhere", "version": "0.1.0"]]
        other["result"] = result
        let answer = json(other)
        await #expect(throws: HubError.unfit("The server at this address is not a Panoptes hub.")) {
            try await hub(FakeHub { _ in (200, answer) }).identify()
        }
    }

    @Test(arguments: ["0.2.0", "1.1.0", "nonsense"])
    func aHubOfAnotherMinorVersionIsRefused(version: String) async throws {
        let answer = Data(String(decoding: fixture("discover"), as: UTF8.self)
            .replacingOccurrences(of: "\"version\": \"0.1.0\"", with: "\"version\": \"\(version)\"").utf8)
        await #expect(throws: HubError.version(hub: version)) {
            try await hub(FakeHub { _ in (200, answer) }).identify()
        }
    }

    @Test func minorVersionsAreReadAsTheHubWritesThem() {
        #expect(Hub.minor(of: "0.1.0") == "0.1")
        #expect(Hub.minor(of: "0.12.3rc1") == "0.12")
        #expect(Hub.minor(of: "0.2.0rc1") == "0.2")
        #expect(Hub.minor(of: "1") == nil)
        #expect(Hub.minor(of: "a.b.c") == nil)
    }

    @Test func theOverviewIsReadAsTheHubGivesIt() async throws {
        let overview = try await hub(FakeHub(scene)).overview()
        #expect(overview.state == .attention && overview.needs == 1 && overview.open == 283)
        #expect(overview.bySeverity.alert == 1)
        let first = try #require(overview.top.first)
        #expect(first.reason == .urgent && first.issueId == 1 && first.issues == 1)
        #expect(first.untrusted.host == "db-1")
        #expect(overview.hosts.map(\.untrusted.name) == ["db-1", "web-1", "Home Assistant", "build-1", "files-1"])
    }

    @Test func issuesArePagedByTheHubsCursor() async throws {
        let fake = FakeHub(scene)
        let page = try await hub(fake).issues()
        #expect(page.issues.count == 10 && page.cursor == "282" && page.omitted == 273)
        _ = try await hub(fake).issues(cursor: "282")
        let arguments = try #require((try body(fake.requests[1])["params"] as? [String: Any])?["arguments"] as? [String: String])
        #expect(arguments == ["cursor": "282"])
    }

    @Test func anIssueIsReadInDetail() async throws {
        let issue = try await hub(FakeHub(scene)).issue(1)
        #expect(issue.id == 1 && issue.status == .open && issue.severity == .alert && issue.action == .fix)
        #expect(issue.lastDay.count == 24 && issue.events.first?.type == .alertSent)
        #expect(issue.untrusted.topic == "Disk nearly full")
    }

    @Test func aRefusalIsTheHubsOwnSentence() async throws {
        let refusal = Refusal(code: .scope, detail: "This grant does not allow read_logs. The owner can make one that does.")
        await #expect(throws: HubError.refused(refusal)) {
            let _: Overview = try await hub(FakeHub(scene)).call("read_logs", ["stream": .int(1)])
        }
    }

    @Test func aFieldAPatchReleaseAddsIsPassedOver() async throws {
        let answer = Data(String(decoding: fixture("overview"), as: UTF8.self)
            .replacingOccurrences(of: "\"needs\": 1,", with: "\"needs\": 1, \"new_in_a_patch\": [1, 2],").utf8)
        #expect(try await hub(FakeHub { _ in (200, answer) }).overview().needs == 1)
    }

    @Test func eachRequestNamesTheProtocolTheClientAndTheTool() async throws {
        let fake = FakeHub(scene)
        _ = try await hub(fake).issue(1)
        let request = try #require(fake.requests.first)
        #expect(request.url!.absoluteString == hubOrigin + "/mcp" && request.httpMethod == "POST")
        #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer access-1")
        #expect(request.value(forHTTPHeaderField: "MCP-Protocol-Version") == "2026-07-28")
        #expect(request.value(forHTTPHeaderField: "MCP-Method") == "tools/call")
        #expect(request.value(forHTTPHeaderField: "MCP-Name") == "get")
        let sent = try body(request)
        #expect(sent["jsonrpc"] as? String == "2.0" && sent["method"] as? String == "tools/call")
        let params = try #require(sent["params"] as? [String: Any])
        #expect(params["name"] as? String == "get")
        #expect(params["arguments"] as? [String: AnyHashable] == ["kind": "issue", "id": 1])
        let meta = try #require(params["_meta"] as? [String: Any])
        #expect(meta["io.modelcontextprotocol/protocolVersion"] as? String == "2026-07-28")
        #expect(meta["io.modelcontextprotocol/clientInfo"] as? [String: String] == ["name": "panoptes-ios", "version": "0.1.0"])
    }

    @Test func dueCredentialsAreRenewedBeforeTheCallAndSaved() async throws {
        let kept = Kept()
        let fake = FakeHub { request in
            request.url!.path == "/oauth/token" ? (200, issuedBody("access-2", "refresh-2")) : scene(request)
        }
        _ = try await hub(fake, credentials: credentials(expiresIn: 10), kept: kept).overview()
        #expect(fake.requests.map(\.url!.path) == ["/oauth/token", "/mcp"])
        #expect(fake.requests[1].value(forHTTPHeaderField: "Authorization") == "Bearer access-2")
        #expect(kept.saved.map(\.refreshToken) == ["refresh-2"])
    }

    @Test func aTokenTheHubNoLongerTakesIsRenewedOnceAndTheCallRetried() async throws {
        let fake = FakeHub { request in
            if request.url!.path == "/oauth/token" { return (200, issuedBody("access-2", "refresh-2")) }
            return request.value(forHTTPHeaderField: "Authorization") == "Bearer access-1" ? (401, Data()) : scene(request)
        }
        #expect(try await hub(fake).overview().needs == 1)
        #expect(fake.requests.map(\.url!.path) == ["/mcp", "/oauth/token", "/mcp"])
    }

    @Test func aHubThatStillRefusesSignsTheAppOut() async {
        let fake = FakeHub { request in
            request.url!.path == "/oauth/token" ? (200, issuedBody("access-2", "refresh-2")) : (401, Data())
        }
        await #expect(throws: HubError.signedOut) { try await hub(fake).overview() }
    }

    @Test func callsAtOnceShareOneRenewal() async throws {
        let fake = FakeHub { request in
            request.url!.path == "/oauth/token" ? (200, issuedBody("access-2", "refresh-2")) : scene(request)
        }
        let shared = hub(fake, credentials: credentials(expiresIn: 10))
        async let one = shared.overview()
        async let two = shared.issues()
        async let three = shared.issue(1)
        _ = try await (one, two, three)
        // A refresh token presented twice would end the grant.
        #expect(fake.requests.filter { $0.url!.path == "/oauth/token" }.count == 1)
    }

    @Test func anUnreachableHubIsUnreachable() async {
        await #expect(throws: HubError.unreachable) { try await hub(FakeHub { _ in throw Offline() }).overview() }
    }

    @Test func anAnswerTheAppCannotReadSaysSo() async {
        await #expect(throws: HubError.unreadable) { try await hub(FakeHub { _ in (200, json(["x": 1])) }).overview() }
    }

    @Test func aRenewalThatEndsAfterSignOutIsNeitherSavedNorLeftInForce() async throws {
        let kept = Kept()
        let gate = DispatchSemaphore(value: 0)
        let fake = FakeHub { request in
            switch request.url!.path {
            case "/oauth/token":
                gate.wait()
                return (200, issuedBody("access-2", "refresh-2"))
            case "/oauth/revoke": return (200, Data())
            default: return scene(request)
            }
        }
        let shared = hub(fake, credentials: credentials(expiresIn: 10), kept: kept)
        let call = Task { try await shared.overview() }
        while !fake.requests.contains(where: { $0.url!.path == "/oauth/token" }) { await Task.yield() }
        let signOut = Task { await shared.signOut() }
        while await !shared.isClosed { await Task.yield() }
        gate.signal()
        #expect(await signOut.value)
        await #expect(throws: HubError.signedOut) { try await call.value }
        #expect(kept.saved.isEmpty)
        // The tokens the renewal brought are the ones ended, since the hub rotated the old ones.
        let revoke = try #require(fake.requests.last { $0.url!.path == "/oauth/revoke" })
        #expect(form(revoke)["token"] == "refresh-2")
        #expect(!fake.requests.contains { $0.url!.path == "/mcp" })
    }

    @Test func aHubSignedOutOfMakesNoFurtherCalls() async {
        let fake = FakeHub { request in request.url!.path == "/oauth/revoke" ? (200, Data()) : scene(request) }
        let shared = hub(fake)
        _ = await shared.signOut()
        await #expect(throws: HubError.signedOut) { try await shared.overview() }
        #expect(fake.requests.map(\.url!.path) == ["/oauth/revoke"])
    }
}
