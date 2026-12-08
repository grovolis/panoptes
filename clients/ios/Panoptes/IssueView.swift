import Charts
import PanoptesKit
import SwiftUI

struct IssueView: View {
    let hub: Hub
    let id: Int

    var body: some View {
        LoadingView(read: { () async throws(HubError) in try await hub.issue(id) }) { issue in
            IssueDetailView(hub: hub, issue: issue)
        }
        .navigationTitle("Issue \(id)")
        .navigationBarTitleDisplayMode(.inline)
    }
}

/// An act the owner just made, offered a reason afterwards, as the web app's toast does.
private struct Done: Identifiable {
    let id = UUID()
    let words: String
    let reasonable: Bool
}

private struct IssueDetailView: View {
    @Environment(AppModel.self) private var model
    @Environment(\.reload) private var reload
    let hub: Hub
    let issue: IssueDetail
    @State private var busy = false
    @State private var refusal: String?
    @State private var done: Done?
    @State private var reason = ""
    @State private var askingReason = false
    @State private var confirmingIgnore = false

    var body: some View {
        List {
            if let done {
                Section {
                    Label(done.words, systemImage: "checkmark.circle")
                    if done.reasonable {
                        Button("Add a reason") { askingReason = true }
                    }
                }
            }
            Section {
                Text(verbatim: issue.untrusted.topic ?? issue.untrusted.title).font(.headline)
                if let summary = issue.untrusted.summary { Text(verbatim: summary) }
                if let cause = issue.untrusted.cause { Text(verbatim: cause).foregroundStyle(.secondary) }
            }
            if let suggested = issue.action, let act = suggested.act(muted: issue.muted == true) {
                Section {
                    Button { perform(act) } label: {
                        Label(suggested.words, systemImage: "wand.and.stars")
                    }
                    .disabled(busy)
                    if let why = issue.untrusted.actionReason {
                        Text(verbatim: why).font(.footnote).foregroundStyle(.secondary)
                    }
                } header: {
                    Text("Suggested")
                }
            }
            Section {
                LabeledContent("Status", value: issue.status?.words ?? "Unknown")
                LabeledContent("Severity", value: issue.severity?.words ?? "Not yet judged")
                if let pin = issue.pin { LabeledContent("Pinned", value: pin.words) }
                if issue.muted == true { LabeledContent("Muted", value: "Yes") }
                LabeledContent {
                    Text(verbatim: [issue.untrusted.host, issue.untrusted.stream].compactMap(\.self).joined(separator: " / "))
                } label: {
                    Text("Where")
                }
                LabeledContent("Seen", value: issue.count == 1 ? "Once" : "\(issue.count) times")
                LabeledContent("First seen", value: issue.firstSeenMs.ago)
                LabeledContent("Last seen", value: issue.lastSeenMs.ago)
            }
            if issue.storyId != nil || issue.streamId != nil {
                Section {
                    if let story = issue.storyId {
                        NavigationLink("The story it is part of") { StoryView(hub: hub, id: story) }
                    }
                    if let stream = issue.streamId {
                        NavigationLink("The stream's recent lines") { LogsView(hub: hub, stream: stream) }
                    }
                }
            }
            Section("The last 24 hours") {
                Chart(Array(issue.lastDay.enumerated()), id: \.offset) { hour in
                    BarMark(x: .value("Hour", hour.offset), y: .value("Sightings", hour.element))
                }
                .chartXAxis(.hidden)
                .frame(height: 80)
                .accessibilityLabel("Sightings in each of the last 24 hours")
            }
            if let samples = issue.samples, !samples.isEmpty {
                Section("Stored lines") {
                    ForEach(Array(samples.enumerated()), id: \.offset) { _, sample in
                        VStack(alignment: .leading, spacing: 2) {
                            Text(verbatim: sample.untrusted.text).font(.footnote.monospaced()).textSelection(.enabled)
                            Text(sample.atMs.ago).font(.caption2).foregroundStyle(.secondary)
                        }
                    }
                }
            }
            Section("History") {
                ForEach(Array(issue.events.enumerated()), id: \.offset) { _, event in
                    LabeledContent(event.type.words, value: event.atMs.ago)
                }
            }
        }
        .toolbar { ToolbarItem(placement: .primaryAction) { actions } }
        .alert("The hub refused", isPresented: .constant(refusal != nil), presenting: refusal) { _ in
            Button("OK") { refusal = nil }
        } message: { sentence in
            Text(verbatim: sentence)
        }
        .alert("Why?", isPresented: $askingReason) {
            TextField("A reason, for you to remember later", text: $reason)
            Button("Keep") { giveReason() }
            Button("Cancel", role: .cancel) { reason = "" }
        } message: {
            Text("Kept with what you did, and read when Panoptes learns from your choices.")
        }
        .confirmationDialog(
            "Ignore lines like this on this stream from now on?", isPresented: $confirmingIgnore,
            titleVisibility: .visible
        ) {
            Button("Ignore this pattern", role: .destructive) { perform(.ignore()) }
        } message: {
            Text("The issue is resolved, and a rule you can remove in Tuning keeps its lines from counting.")
        }
    }

    private var actions: some View {
        Menu {
            if issue.status == .resolved {
                Button("Reopen", systemImage: "arrow.uturn.backward") { perform(.reopen) }
            } else {
                Button("Resolve", systemImage: "checkmark") { perform(.resolve()) }
            }
            if issue.muted == true {
                Button("Unmute", systemImage: "bell") { perform(.unmute) }
            } else {
                Menu("Mute", systemImage: "bell.slash") {
                    Button("For an hour") { perform(.mute(minutes: 60)) }
                    Button("For a day") { perform(.mute(minutes: 1_440)) }
                    Button("For a week") { perform(.mute(minutes: 10_080)) }
                    Button("Until I unmute it") { perform(.mute(minutes: nil)) }
                }
            }
            Menu("Pin", systemImage: "pin") {
                ForEach([Severity.alert, .digest, .ignore], id: \.self) { pin in
                    Button {
                        perform(.pin(pin))
                    } label: {
                        if issue.pin == pin { Label(pin.pinWords, systemImage: "checkmark") } else { Text(pin.pinWords) }
                    }
                }
                if issue.pin != nil { Button("Take the pin off") { perform(.pin(nil)) } }
            }
            if issue.issueKind == .log && issue.status != .resolved {
                Button("Ignore this pattern", systemImage: "eye.slash", role: .destructive) { confirmingIgnore = true }
            }
        } label: {
            Label("Act", systemImage: "ellipsis.circle")
        }
        .disabled(busy)
    }

    private func perform(_ act: IssueAct) {
        Task {
            await attempt { () async throws(HubError) in
                let acted = try await hub.act(on: issue.id, act)
                done = Done(words: acted.again == true ? act.alreadyWords : act.doneWords, reasonable: act.reasonable)
            }
        }
    }

    private func giveReason() {
        let text = reason.trimmingCharacters(in: .whitespacesAndNewlines)
        reason = ""
        guard !text.isEmpty else { return }
        Task {
            await attempt { () async throws(HubError) in
                _ = try await hub.act(on: issue.id, .reason(text))
                done = Done(words: "Reason kept", reasonable: false)
            }
        }
    }

    /// Runs an act, then reads the issue again; the hub's sentence when it refuses.
    private func attempt(_ work: () async throws(HubError) -> Void) async {
        busy = true
        defer { busy = false }
        do {
            try await work()
            await reload()
        } catch .signedOut {
            model.signedOutByHub()
        } catch {
            refusal = error.sentence
        }
    }
}

extension IssueAct {
    var doneWords: String {
        switch self {
        case .resolve: "Resolved"
        case .reopen: "Reopened"
        case .mute(let minutes, _): minutes == nil ? "Muted until you unmute it" : "Muted"
        case .unmute: "Unmuted"
        case .pin(let pin): pin == nil ? "Pin taken off" : "Pinned"
        case .ignore: "Ignored from now on"
        case .reason: "Reason kept"
        }
    }

    var alreadyWords: String {
        switch self {
        case .resolve: "It was resolved already"
        case .reopen: "It was open already"
        default: doneWords
        }
    }

    /// Whether the web app offers a reason after it: a resolve, a mute or an ignore.
    var reasonable: Bool {
        switch self {
        case .resolve, .mute, .ignore: true
        default: false
        }
    }
}

extension SuggestedAction {
    var words: String {
        switch self {
        case .resolve: "Resolve"
        case .fix: "Fix it"
        case .muteHour: "Mute for an hour"
        case .muteDay: "Mute for a day"
        case .muteWeek: "Mute for a week"
        case .ignorePattern: "Ignore this pattern"
        case .pinIgnore: "Pin as ignore"
        case .pinDigest: "Pin to the digest"
        case .pinAlert: "Pin as an alert"
        }
    }

    /// The act it stands for, none for a fix the owner makes on the host itself.
    func act(muted: Bool) -> IssueAct? {
        switch self {
        case .resolve: .resolve()
        case .fix: nil
        case .muteHour: muted ? nil : .mute(minutes: 60)
        case .muteDay: muted ? nil : .mute(minutes: 1_440)
        case .muteWeek: muted ? nil : .mute(minutes: 10_080)
        case .ignorePattern: .ignore()
        case .pinIgnore: .pin(.ignore)
        case .pinDigest: .pin(.digest)
        case .pinAlert: .pin(.alert)
        }
    }
}

extension Severity {
    var pinWords: String {
        switch self {
        case .alert: "Always alert"
        case .digest: "Digest only"
        case .ignore: "Ignore"
        }
    }
}
