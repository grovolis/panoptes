import Foundation

// The results the app reads, as `mcp/models.py` gives them. Fields the hub leaves out when they
// say nothing (`exclude_if=_unset`) are optional here, and fields this copy does not know are
// passed over, so that a patch release of the hub may add one. A new value of a fixed choice waits
// for a minor release, which this app refuses until it knows it (`Hub.supportedMinors`).
//
// Text from outside Panoptes is only ever inside an `untrusted` group. Show it as text, never as
// markup: `Text(verbatim:)`, never a `LocalizedStringKey`, which would read Markdown in it.

public enum Severity: String, Codable, Sendable { case alert, digest, ignore }
public enum IssueStatus: String, Codable, Sendable { case new, untriaged, open, worse, returned, resolved }
public enum IssueKind: String, Codable, Sendable { case log, observation }
public enum HostState: String, Codable, Sendable {
    case healthy, attention, unreachable, off
    case notRead = "not_read"
}
public enum HubState: String, Codable, Sendable { case empty, reading, attention, learning, quiet }
public enum NeedReason: String, Codable, Sendable {
    case unreachable, unread, urgent, worse, returned, new, untriaged, silent
    case hardRule = "hard_rule"
}
public enum EventType: String, Codable, Sendable {
    case created, escalated, resolved, returned, flapping, verdict, muted, unmuted, pinned
    case reopened, ignored, noted, acknowledged
    case alertSent = "alert_sent"
}
public enum SuggestedAction: String, Codable, Sendable {
    case resolve, fix
    case muteHour = "mute_hour", muteDay = "mute_day", muteWeek = "mute_week"
    case ignorePattern = "ignore_pattern"
    case pinIgnore = "pin_ignore", pinDigest = "pin_digest", pinAlert = "pin_alert"
}
public enum ErrorCode: String, Codable, Sendable {
    case stale, scope, busy, invalid
    case overCap = "over_cap", notFound = "not_found", budgetSpent = "budget_spent"
}

public struct Refusal: Decodable, Sendable, Equatable {
    public let code: ErrorCode
    public let detail: String
}

public struct Overview: Decodable, Sendable {
    public let state: HubState
    public let needs: Int
    public let open: Int
    public let bySeverity: BySeverity
    public let maintenance: Int
    public let top: [NeedLine]
    public let lastRunMs: Int?
    public let nextRunMs: Int?
    public let hosts: [HostLine]
    public let omitted: Int?
}

public struct BySeverity: Decodable, Sendable {
    public let alert: Int
    public let digest: Int
    public let ignore: Int
    public let unjudged: Int
}

public struct NeedLine: Decodable, Sendable, Identifiable {
    public let reason: NeedReason
    public let issueId: Int?
    public let storyId: Int?
    public let hostId: Int
    public let streamId: Int?
    public let sinceMs: Int
    let folded: Int?
    public let untrusted: NeedText

    /// How many issues the line stands for.
    public var issues: Int { folded ?? 1 }
    public var id: String { issueId.map { "issue-\($0)" } ?? "host-\(hostId)-\(streamId ?? 0)" }
}

public struct NeedText: Decodable, Sendable {
    public let title: String
    public let host: String
    public let stream: String?
}

public struct HostLine: Decodable, Sendable, Identifiable {
    public let id: Int
    public let state: HostState
    public let lastReadMs: Int?
    public let open: Int
    public let untrusted: Named
}

public struct Named: Decodable, Sendable {
    public let name: String
}

public struct IssueList: Decodable, Sendable {
    public let issues: [IssueLine]
    public let omitted: Int?
    /// Passed back for the next page; absent on the last.
    public let cursor: String?
}

public struct IssueLine: Decodable, Sendable, Identifiable {
    public let id: Int
    public let hostId: Int
    public let streamId: Int?
    public let kind: IssueKind
    public let severity: Severity?
    public let status: IssueStatus
    public let firstSeenMs: Int
    public let lastSeenMs: Int
    public let count: Int
    public let untrusted: IssueText
}

public struct IssueText: Decodable, Sendable {
    public let title: String
    public let host: String
    public let stream: String?
}

public struct IssueDetail: Decodable, Sendable, Identifiable {
    public let id: Int
    public let hostId: Int
    public let streamId: Int?
    public let issueKind: IssueKind?
    public let status: IssueStatus?
    public let severity: Severity?
    public let hardRule: Bool?
    public let muted: Bool?
    public let pin: Severity?
    public let count: Int
    public let firstSeenMs: Int
    public let lastSeenMs: Int
    public let storyId: Int?
    public let action: SuggestedAction?
    /// Sightings in each of the last 24 clock hours, the current one last.
    public let lastDay: [Int]
    /// The newest first.
    public let events: [IssueEvent]
    public let samples: [IssueSample]?
    public let untrusted: IssueDetailText
}

public struct IssueEvent: Decodable, Sendable {
    public let atMs: Int
    public let type: EventType
}

public struct IssueSample: Decodable, Sendable {
    public let atMs: Int
    public let untrusted: SampleText
}

public struct SampleText: Decodable, Sendable {
    public let text: String
}

public struct IssueDetailText: Decodable, Sendable {
    public let title: String
    public let topic: String?
    public let summary: String?
    public let cause: String?
    public let actionReason: String?
    public let host: String
    public let stream: String?
}

extension Int {
    /// A time the hub sent, in milliseconds since the epoch.
    public var hubDate: Date { Date(timeIntervalSince1970: TimeInterval(self) / 1000) }
}
