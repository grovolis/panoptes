import PanoptesKit
import SwiftUI

/// What the owner tells Panoptes, as the web app's Tuning page holds it.
struct TuningView: View {
    let hub: Hub
    @State private var part = Part.suggestions

    enum Part: String, CaseIterable, Identifiable {
        case suggestions = "Suggestions"
        case facts = "Facts"
        case rules = "Ignore rules"
        case quiet = "Quiet hours"
        var id: Self { self }
    }

    var body: some View {
        VStack(spacing: 0) {
            Picker("Part", selection: $part) {
                ForEach(Part.allCases) { Text($0.rawValue).tag($0) }
            }
            .pickerStyle(.segmented)
            .padding([.horizontal, .bottom])
            switch part {
            case .suggestions: SuggestionsList(hub: hub)
            case .facts: FactsList(hub: hub)
            case .rules: RulesList(hub: hub)
            case .quiet: QuietHoursView(hub: hub)
            }
        }
        .navigationTitle("Tuning")
    }
}

private struct SuggestionsList: View {
    let hub: Hub

    var body: some View {
        LoadingView(read: { () async throws(HubError) in try await hub.suggestions() }) { found in
            SuggestionRows(hub: hub, found: found)
        }
    }
}

private struct SuggestionRows: View {
    @Environment(AppModel.self) private var model
    @Environment(\.reload) private var reload
    let hub: Hub
    let found: Suggestions
    @State private var attempt = Attempt()
    @State private var said: String?

    var body: some View {
        let open = found.suggestions.filter { $0.status == .open }
        let decided = found.suggestions.filter { $0.status != .open }
        List {
            if let said {
                Section { Label(said, systemImage: "checkmark.circle") }
            }
            Section("To decide") {
                if open.isEmpty {
                    Text("Nothing to decide.").foregroundStyle(.secondary)
                }
                ForEach(open) { row($0) }
            }
            if !decided.isEmpty {
                Section {
                    ForEach(decided) { row($0) }
                } header: {
                    Text("Decided lately")
                } footer: {
                    Text("Undo puts back what accepting changed, and offers the suggestion again.")
                }
            }
        }
        .refusals(attempt)
    }

    private func row(_ suggestion: SuggestionLine) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(verbatim: suggestion.untrusted.title).font(.headline)
            Text(verbatim: suggestion.untrusted.why).font(.subheadline).foregroundStyle(.secondary)
            if suggestion.byAssistant == true, let proposer = suggestion.untrusted.proposer {
                // An assistant's own words, which it chose: shown as what it said.
                Text("Proposed by \(Text(verbatim: proposer))").font(.caption)
                if let reason = suggestion.untrusted.reason {
                    Text(verbatim: "“\(reason)”").font(.caption).foregroundStyle(.secondary)
                }
            }
            HStack {
                switch suggestion.status {
                case .open:
                    Button("Accept") { decide(suggestion, .accept) }.buttonStyle(.borderedProminent)
                    Button("Dismiss") { decide(suggestion, .dismiss) }.buttonStyle(.bordered)
                case .accepted, .dismissed:
                    Text(suggestion.status == .accepted ? "Accepted" : "Dismissed").foregroundStyle(.secondary)
                    if let decided = suggestion.decidedMs { Text(decided.ago).foregroundStyle(.secondary) }
                    Spacer()
                    if suggestion.undoable == true {
                        Button("Undo") { decide(suggestion, .undo) }.buttonStyle(.bordered)
                    }
                }
            }
            .font(.subheadline)
            .disabled(attempt.busy)
        }
        .padding(.vertical, 4)
    }

    private func decide(_ suggestion: SuggestionLine, _ decision: Decision) {
        Task {
            await attempt.run(model, then: reload) { () async throws(HubError) in
                let tuned = try await hub.decide(suggestion: suggestion.id, at: suggestion.revision, decision)
                said = tuned.said ?? decision.doneWords
            }
        }
    }
}

extension Decision {
    var doneWords: String {
        switch self {
        case .accept: "Accepted. It is under Decided lately, where you can undo it."
        case .dismiss: "Dismissed. It is under Decided lately, where you can undo it."
        case .undo: "Undone, and offered again."
        }
    }
}

private struct FactsList: View {
    let hub: Hub

    var body: some View {
        LoadingView(read: { () async throws(HubError) in try await hub.facts() }) { found in
            FactRows(hub: hub, found: found)
        }
    }
}

private struct FactRows: View {
    @Environment(AppModel.self) private var model
    @Environment(\.reload) private var reload
    let hub: Hub
    let found: Facts
    @State private var attempt = Attempt()
    @State private var editing: FactLine?
    @State private var adding = false
    @State private var text = ""

    var body: some View {
        List {
            if found.facts.isEmpty {
                ContentUnavailableView(
                    "No facts", systemImage: "text.book.closed",
                    description: Text("A fact tells the model something about your setup that its logs do not."))
            }
            ForEach(found.facts) { fact in
                VStack(alignment: .leading, spacing: 4) {
                    Text(verbatim: fact.untrusted.text)
                    Text(verbatim: fact.place).font(.caption).foregroundStyle(.secondary)
                }
                .swipeActions {
                    Button("Remove", role: .destructive) { remove(fact) }
                    Button("Edit") {
                        text = fact.untrusted.text
                        editing = fact
                    }
                }
            }
        }
        .toolbar {
            ToolbarItem(placement: .primaryAction) {
                Button("Add a fact", systemImage: "plus") {
                    text = ""
                    adding = true
                }
            }
        }
        .sheet(isPresented: $adding) {
            NewFactForm(hub: hub) { await reload() }
        }
        .alert("Change the fact", isPresented: .constant(editing != nil), presenting: editing) { fact in
            TextField("At most 300 characters", text: $text)
            Button("Keep") { save(fact) }
            Button("Cancel", role: .cancel) { editing = nil }
        }
        .refusals(attempt)
    }

    private func save(_ fact: FactLine?) {
        let words = text
        editing = nil
        Task {
            await attempt.run(model, then: reload) { () async throws(HubError) in
                if let fact { _ = try await hub.changeFact(fact.id, to: words) }
            }
        }
    }

    private func remove(_ fact: FactLine) {
        Task {
            await attempt.run(model, then: reload) { () async throws(HubError) in
                _ = try await hub.removeFact(fact.id)
            }
        }
    }
}

extension FactLine {
    /// What the fact is about: the hub, a host, or a host's stream.
    var place: String {
        switch scope {
        case .hub: "The whole hub"
        case .host: untrusted.host ?? "A host"
        case .stream: [untrusted.host, untrusted.stream].compactMap(\.self).joined(separator: " / ")
        }
    }
}

private struct RulesList: View {
    let hub: Hub

    var body: some View {
        LoadingView(read: { () async throws(HubError) in try await hub.rules() }) { found in
            RuleRows(hub: hub, found: found)
        }
    }
}

private struct RuleRows: View {
    @Environment(AppModel.self) private var model
    @Environment(\.reload) private var reload
    let hub: Hub
    let found: Rules
    @State private var attempt = Attempt()
    @State private var adding = false

    var body: some View {
        List {
            if found.rules.isEmpty {
                ContentUnavailableView(
                    "No ignore rules", systemImage: "eye.slash",
                    description: Text("Add one here, or ignore a log pattern from an issue's menu."))
            }
            ForEach(found.rules) { rule in
                // An owner's rule by pattern or stream; the others were made from an issue.
                VStack(alignment: .leading, spacing: 4) {
                    Text(verbatim: rule.untrusted.value).font(.footnote.monospaced())
                    if let note = rule.untrusted.note { Text(verbatim: note) }
                    if let stream = rule.untrusted.stream {
                        Text(verbatim: stream).font(.caption).foregroundStyle(.secondary)
                    }
                    if let problem = rule.untrusted.problem {
                        Text(verbatim: problem).font(.caption).foregroundStyle(.orange)
                    }
                }
                .swipeActions {
                    Button("Remove", role: .destructive) {
                        Task {
                            await attempt.run(model, then: reload) { () async throws(HubError) in
                                _ = try await hub.removeRule(rule.id)
                            }
                        }
                    }
                }
            }
        }
        .toolbar {
            ToolbarItem(placement: .primaryAction) {
                Button("Add a rule", systemImage: "plus") { adding = true }
            }
        }
        .sheet(isPresented: $adding) {
            NewRuleForm(hub: hub) { await reload() }
        }
        .refusals(attempt)
    }
}

private struct QuietHoursView: View {
    let hub: Hub

    var body: some View {
        LoadingView(read: { () async throws(HubError) in try await hub.quietHours() }) { found in
            QuietRows(hub: hub, found: found)
        }
    }
}

private struct QuietRows: View {
    @Environment(AppModel.self) private var model
    @Environment(\.reload) private var reload
    let hub: Hub
    let found: QuietHoursList
    @State private var attempt = Attempt()

    var body: some View {
        List {
            Section {
                if found.hours.isEmpty {
                    ContentUnavailableView("No quiet hours", systemImage: "moon")
                }
                ForEach(found.hours) { hours in
                    VStack(alignment: .leading, spacing: 4) {
                        Text(verbatim: [hours.untrusted.host, hours.untrusted.stream].compactMap(\.self).joined(separator: " / "))
                        Text(hours.when).font(.caption).foregroundStyle(.secondary)
                    }
                    .swipeActions {
                        Button("Remove", role: .destructive) {
                            Task {
                                await attempt.run(model, then: reload) { () async throws(HubError) in
                                    _ = try await hub.removeQuietHours(hours.id)
                                }
                            }
                        }
                    }
                }
            } footer: {
                Text("Times are in \(Text(verbatim: found.zone)). Alerts wait until the hours end.")
            }
        }
        .refusals(attempt)
    }
}

extension QuietLine {
    /// "Mon to Fri, 02:30 for 2 h", in the hub's zone.
    var when: String {
        let names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        let days = names.indices.filter { weekdays & (1 << $0) != 0 }.map { names[$0] }
        let dayWords = days.count == 7 ? "Every day" : days.joined(separator: ", ")
        let start = String(format: "%02d:%02d", startMinute / 60, startMinute % 60)
        let length = minutes % 60 == 0 ? "\(minutes / 60) h" : "\(minutes) min"
        return "\(dayWords), \(start) for \(length)"
    }
}
