import Foundation
import Testing

@testable import PanoptesKit

/// The hub's answers to the owner's app, as the made-up hub gave them (`scripts/ios_fixtures.py`).
private func owned(_ request: URLRequest) -> FakeHub.Answer {
    let body = (try? JSONSerialization.jsonObject(with: request.httpBody ?? Data()) as? [String: Any]) ?? [:]
    let params = body["params"] as? [String: Any] ?? [:]
    let arguments = params["arguments"] as? [String: Any] ?? [:]
    switch (request.value(forHTTPHeaderField: "MCP-Method"), request.value(forHTTPHeaderField: "MCP-Name")) {
    case ("tools/call", "get"):
        switch arguments["kind"] as? String {
        case "story": return (200, fixture("get_story"))
        case "digest": return (200, fixture("get_digest"))
        default: return (200, fixture("get_issue"))
        }
    case ("tools/call", "read_logs"): return (200, fixture("read_logs"))
    case ("tools/call", "routines"): return (200, fixture("routines"))
    case ("tools/call", "routine"): return (200, fixture("tuned"))
    case ("tools/call", "tuning"):
        return (200, fixture(arguments["part"] as? String ?? "suggestions"))
    case ("tools/call", "act_on_issue"):
        return (200, fixture(arguments["minutes"] == nil ? "refused_invalid" : "issue_acted"))
    case ("tools/call", "suggestion"), ("tools/call", "ignore_rule"), ("tools/call", "fact"):
        return (200, fixture("tuned"))
    case ("resources/read", "panoptes://facts"): return (200, fixture("facts"))
    case ("resources/read", "panoptes://rules"): return (200, fixture("rules"))
    default: return (404, Data())
    }
}

private func hub(_ fake: FakeHub) -> Hub {
    Hub(credentials: credentials(), transport: fake, appVersion: "0.1.0") { _ in }
}

private func arguments(_ request: URLRequest) throws -> [String: Any] {
    let body = try #require(try JSONSerialization.jsonObject(with: request.httpBody ?? Data()) as? [String: Any])
    let params = try #require(body["params"] as? [String: Any])
    return try #require(params["arguments"] as? [String: Any])
}

struct OwnerTests {
    @Test func aStoryADigestAndAStreamsLinesAreRead() async throws {
        let shared = hub(FakeHub(owned))
        let story = try await shared.story(2)
        #expect(story.id == 2 && !story.members.isEmpty)
        #expect(story.untrusted.hosts == ["db-1"])
        let digest = try await shared.digest()
        #expect(digest.delivered == .sent && !digest.items.isEmpty)
        let logs = try await shared.logs(stream: 1, limit: 5)
        #expect(logs.streamId == 1 && logs.lines.count <= 5)
    }

    @Test func factsAndRulesAreReadAsResources() async throws {
        let fake = FakeHub(owned)
        let shared = hub(fake)
        #expect(try await !shared.facts().facts.isEmpty)
        #expect(try await shared.rules().rules.first?.kind == .regex)
        let asked = fake.requests.last!
        #expect(asked.value(forHTTPHeaderField: "MCP-Method") == "resources/read")
        // The hub refuses a read whose header does not name the resource the body does.
        #expect(asked.value(forHTTPHeaderField: "MCP-Name") == "panoptes://rules")
    }

    @Test func tuningsListsAreRead() async throws {
        let shared = hub(FakeHub(owned))
        let suggestions = try await shared.suggestions()
        #expect(suggestions.openTotal == 11)
        #expect(suggestions.suggestions.first?.byAssistant == true)
        let hours = try await shared.quietHours()
        #expect(hours.zone == "Europe/London" && hours.hours.count == 2)
        let places = try await shared.places()
        #expect(places.hosts.count == 5 && places.hosts.allSatisfy { !$0.streams.isEmpty })
    }

    @Test func aHostsRoutinesAreReadAndChanged() async throws {
        let fake = FakeHub(owned)
        let shared = hub(fake)
        let found = try await shared.routines(host: 1)
        #expect(found.hostId == 1 && found.routines.map(\.untrusted.name) == ["Backup", "WAL archive", "Vacuum"])
        #expect(found.routines.first?.lastRun?.state == .running)
        _ = try await shared.setOnMiss(3, .alert)
        #expect(try arguments(fake.requests.last!) as NSDictionary == ["action": "on_miss", "id": 3, "on_miss": "alert"])
    }

    @Test func aMuteSaysForHowLongOrSendsNullForUntilUnmuted() async throws {
        let fake = FakeHub(owned)
        let shared = hub(fake)
        let acted = try await shared.act(on: 1, .mute(minutes: 60))
        #expect(acted.action == .mute && acted.issueId == 1)
        #expect(try arguments(fake.requests.last!) as NSDictionary == ["id": 1, "action": "mute", "minutes": 60])
        _ = try await shared.act(on: 1, .mute(minutes: nil))
        let sent = try arguments(fake.requests.last!)
        #expect(sent["minutes"] is NSNull)
    }

    @Test func eachActSendsWhatTheHubReads() throws {
        #expect(IssueAct.resolve(reason: "swapped").arguments == ["action": .string("resolve"), "reason": .string("swapped")])
        #expect(IssueAct.reopen.arguments == ["action": .string("reopen")])
        #expect(IssueAct.pin(nil).arguments == ["action": .string("pin"), "pin": .null])
        #expect(IssueAct.pin(.digest).arguments == ["action": .string("pin"), "pin": .string("digest")])
        #expect(IssueAct.ignore().arguments == ["action": .string("ignore")])
        #expect(IssueAct.reason("why").arguments == ["action": .string("reason"), "reason": .string("why")])
    }

    @Test func aRefusedActIsTheHubsSentence() async {
        // The fake answers an act with no `minutes` as the hub does.
        let fake = FakeHub { request in
            request.value(forHTTPHeaderField: "MCP-Name") == "act_on_issue" ? (200, fixture("refused_invalid")) : (404, Data())
        }
        await #expect(
            throws: HubError.refused(
                Refusal(code: .invalid, detail: "Say for how many minutes to mute, or null for until you unmute it."))
        ) { try await hub(fake).act(on: 1, .unmute) }
    }

    @Test func aSuggestionIsDecidedAtTheRevisionShown() async throws {
        let fake = FakeHub(owned)
        let tuned = try await hub(fake).decide(suggestion: 16, at: 0, .dismiss)
        #expect(tuned.revision == 1 && tuned.what == "suggestion")
        #expect(try arguments(fake.requests.last!) as NSDictionary == ["action": "dismiss", "id": 16, "revision": 0])
    }

    @Test func aRuleIsAPatternOnAStreamOrTheWholeStream() async throws {
        let fake = FakeHub(owned)
        let shared = hub(fake)
        _ = try await shared.addRule(stream: 3, pattern: "^job [0-9]+", note: "noise")
        #expect(
            try arguments(fake.requests.last!) as NSDictionary
                == ["action": "add", "stream_id": 3, "kind": "regex", "value": "^job [0-9]+", "note": "noise"])
        _ = try await shared.addRule(stream: 3, pattern: nil, note: nil)
        #expect(try arguments(fake.requests.last!) as NSDictionary == ["action": "add", "stream_id": 3, "kind": "stream"])
    }
}
