import PanoptesKit
import SwiftUI

// The app's words for the hub's fixed choices, as the web app says them.

extension NeedReason {
    var words: String {
        switch self {
        case .unreachable: "Out of reach"
        case .unread: "Not read"
        case .hardRule: "Matched a hard rule"
        case .urgent: "Urgent"
        case .worse: "Getting worse"
        case .returned: "Came back"
        case .new: "New"
        case .untriaged: "Not yet judged"
        case .silent: "Gone quiet"
        }
    }
}

extension HubState {
    var words: String {
        switch self {
        case .empty: "No host is watched yet"
        case .reading: "Reading"
        case .attention: "Needs you"
        case .learning: "Learning"
        case .quiet: "All quiet"
        }
    }
}

extension HostState {
    var words: String {
        switch self {
        case .healthy: "Healthy"
        case .attention: "Needs you"
        case .unreachable: "Out of reach"
        case .notRead: "Not read"
        case .off: "Switched off"
        }
    }

    var colour: Color {
        switch self {
        case .healthy: .green
        case .attention: .orange
        case .unreachable, .notRead: .red
        case .off: .secondary
        }
    }
}

extension Severity {
    var words: String {
        switch self {
        case .alert: "Alert"
        case .digest: "Digest"
        case .ignore: "Ignore"
        }
    }
}

extension IssueStatus {
    var words: String {
        switch self {
        case .new: "New"
        case .untriaged: "Not yet judged"
        case .open: "Open"
        case .worse: "Getting worse"
        case .returned: "Came back"
        case .resolved: "Resolved"
        }
    }
}

extension EventType {
    var words: String {
        switch self {
        case .created: "First seen"
        case .escalated: "Escalated"
        case .resolved: "Resolved"
        case .returned: "Came back"
        case .flapping: "Coming and going"
        case .verdict: "Judged"
        case .alertSent: "Alert sent"
        case .muted: "Muted"
        case .unmuted: "Unmuted"
        case .pinned: "Pinned"
        case .reopened: "Reopened"
        case .ignored: "Ignored"
        case .noted: "Noted"
        case .acknowledged: "Seen"
        }
    }
}

extension Int {
    /// A time the hub sent, said relative to now: "12 min ago".
    var ago: String { hubDate.formatted(.relative(presentation: .named)) }
}
