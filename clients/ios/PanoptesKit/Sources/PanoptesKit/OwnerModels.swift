import Foundation

// The results of the reads behind each page and of the owner's acts, as `mcp/models.py` gives
// them, under the same rules as `Models.swift`: optional where the hub leaves a field out, unknown
// fields passed over, outside text only in `untrusted`.

public enum StoryGroup: String, Codable, Sendable { case needs, live, wait, stopped, aside }
public enum JoinedBy: String, Codable, Sendable { case together, names, late }
public enum DigestKind: String, Codable, Sendable {
    case summary, list
    case allClear = "all_clear"
}
public enum Delivered: String, Codable, Sendable { case sent, failed, pending, logged, none }
public enum DigestCategory: String, Codable, Sendable { case new, worse, open, fixed }
public enum Became: String, Codable, Sendable { case ignored, issue, harmless, new, known }
public enum LogLevel: String, Codable, Sendable { case debug, info, warning, error, critical }
public enum RuleKind: String, Codable, Sendable { case fingerprint, stream, regex, title }
public enum FactScope: String, Codable, Sendable { case hub, host, stream }
public enum MadeBy: String, Codable, Sendable { case owner, suggestion }
public enum SuggestionStatus: String, Codable, Sendable { case open, accepted, dismissed }
public enum QuietScope: String, Codable, Sendable { case host, stream }

public struct StoryDetail: Decodable, Sendable, Identifiable {
    public let id: Int
    public let beganMs: Int
    public let resolvedMs: Int?
    public let group: StoryGroup?
    public let members: [StoryMember]
    public let omitted: Int?
    public let untrusted: StoryText
}

public struct StoryText: Decodable, Sendable {
    public let title: String
    public let cause: String?
    public let hosts: [String]
}

public struct StoryMember: Decodable, Sendable, Identifiable {
    public let issueId: Int
    public let hostId: Int
    public let streamId: Int?
    public let joinedBy: JoinedBy
    public let onsetMs: Int
    public let lastSeenMs: Int
    public let group: StoryGroup?
    public let untrusted: IssueText

    public var id: Int { issueId }
}

public struct DigestDetail: Decodable, Sendable, Identifiable {
    public let id: Int
    public let periodStartMs: Int
    public let periodEndMs: Int
    public let createdMs: Int
    public let digestKind: DigestKind?
    public let delivered: Delivered
    public let items: [DigestEntry]
    public let omitted: Int?
    public let untrusted: DigestText?
}

public struct DigestText: Decodable, Sendable {
    public let broke: String?
    public let stillBroken: String?
    public let canWait: String?
}

public struct DigestEntry: Decodable, Sendable, Identifiable {
    public let issueId: Int
    public let category: DigestCategory
    public let severity: Severity?
    public let count: Int
    public let untrusted: DigestEntryText

    public var id: Int { issueId }
}

public struct DigestEntryText: Decodable, Sendable {
    public let title: String
    public let host: String
    public let stream: String?
    public let summary: String?
}

public struct Logs: Decodable, Sendable {
    public let streamId: Int
    public let hostId: Int
    public let fromMs: Int
    public let toMs: Int
    public let matched: Int
    public let lines: [LogLine]
    public let omitted: Int?
}

public struct LogLine: Decodable, Sendable, Identifiable {
    public let pattern: String
    public let count: Int
    public let firstMs: Int
    public let lastMs: Int
    public let level: LogLevel?
    public let stderr: Bool?
    public let became: Became
    public let issueId: Int?
    public let ruleId: Int?
    public let untrusted: SampleText

    public var id: String { "\(pattern)-\(firstMs)" }
}

public struct Facts: Decodable, Sendable {
    public let facts: [FactLine]
    public let omitted: Int?
}

public struct FactLine: Decodable, Sendable, Identifiable {
    public let id: Int
    public let scope: FactScope
    public let hostId: Int?
    public let streamId: Int?
    public let origin: MadeBy
    public let createdMs: Int
    public let lastUsedMs: Int?
    public let untrusted: FactText
}

public struct FactText: Decodable, Sendable {
    public let text: String
    public let host: String?
    public let stream: String?
}

public struct Rules: Decodable, Sendable {
    public let rules: [RuleLine]
    public let omitted: Int?
}

public struct RuleLine: Decodable, Sendable, Identifiable {
    public let id: Int
    public let kind: RuleKind
    public let streamId: Int?
    public let issueId: Int?
    public let createdMs: Int
    public let untrusted: RuleText
}

public struct RuleText: Decodable, Sendable {
    public let value: String
    public let note: String?
    public let stream: String?
    public let problem: String?
}

public struct Suggestions: Decodable, Sendable {
    public let suggestions: [SuggestionLine]
    public let openTotal: Int
    public let omitted: Int?
}

public struct SuggestionLine: Decodable, Sendable, Identifiable {
    public let id: Int
    public let kind: String
    public let status: SuggestionStatus
    public let revision: Int
    public let createdMs: Int
    public let decidedMs: Int?
    public let undoable: Bool?
    public let byAssistant: Bool?
    public let hostId: Int?
    public let streamId: Int?
    public let issueId: Int?
    public let untrusted: SuggestionText
}

public struct SuggestionText: Decodable, Sendable {
    public let title: String
    public let why: String
    public let host: String?
    public let stream: String?
    public let proposer: String?
    public let reason: String?
}

public struct QuietHoursList: Decodable, Sendable {
    public let zone: String
    public let hours: [QuietLine]
    public let omitted: Int?
}

public struct QuietLine: Decodable, Sendable, Identifiable {
    public let id: Int
    public let scope: QuietScope
    public let hostId: Int
    public let streamId: Int?
    /// Monday is bit 0, Sunday bit 6; the day the hours start on.
    public let weekdays: Int
    public let startMinute: Int
    public let minutes: Int
    public let origin: MadeBy
    public let untrusted: QuietText
}

public struct QuietText: Decodable, Sendable {
    public let host: String
    public let stream: String?
}

public enum IssueAction: String, Codable, Sendable {
    case resolve, reopen, mute, unmute, pin, ignore, reason
}

public struct IssueActed: Decodable, Sendable {
    public let issueId: Int
    public let action: IssueAction
    /// The issue was so already; nothing changed.
    public let again: Bool?
    public let ruleId: Int?
}

public struct Tuned: Decodable, Sendable {
    public let what: String
    public let id: Int
    public let action: String
    public let resolved: Int?
    public let revision: Int?
    /// The hub's own sentence, when a decision has more to say.
    public let said: String?
}

/// The hosts the hub reads, each with the streams it still has: where a fact or a rule can be kept.
public struct Places: Decodable, Sendable {
    public let hosts: [PlaceHost]
    public let omitted: Int?
}

public struct PlaceHost: Decodable, Sendable, Identifiable, Hashable {
    public let id: Int
    public let streams: [PlaceStream]
    public let untrusted: PlaceName
}

public struct PlaceStream: Decodable, Sendable, Identifiable, Hashable {
    public let id: Int
    public let untrusted: PlaceName
}

public struct PlaceName: Decodable, Sendable, Hashable {
    public let name: String
}

public enum RunState: String, Codable, Sendable { case ok, late, missed, unknown, running }
public enum MissIs: String, Codable, Sendable { case digest, alert }

/// A host's routines: the jobs it logs on a schedule, each with how it has run lately.
public struct Routines: Decodable, Sendable {
    public let hostId: Int
    public let routines: [RoutineLine]
    public let omitted: Int?
}

public struct RoutineLine: Decodable, Sendable, Identifiable {
    public let id: Int
    public let streamId: Int
    public let periodMinutes: Int
    /// Monday is bit 0.
    public let weekdays: Int
    public let phaseMinute: Int
    public let toleranceMinutes: Int
    public let frame: String
    public let usualMinutes: Int
    public let longMinutes: Int
    public let onMiss: MissIs
    public let lastRun: RoutineRun?
    /// The newest last.
    public let runs: [RoutineRun]
    public let issueId: Int?
    public let needsYou: Bool?
    public let untrusted: RoutineText
}

public struct RoutineRun: Decodable, Sendable {
    public let slotMs: Int
    public let startMs: Int?
    public let endMs: Int?
    public let state: RunState
}

public struct RoutineText: Decodable, Sendable {
    public let name: String
    public let stream: String
}
