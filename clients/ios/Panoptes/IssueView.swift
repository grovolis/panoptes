import Charts
import PanoptesKit
import SwiftUI

struct IssueView: View {
    let hub: Hub
    let id: Int

    var body: some View {
        LoadingView(read: { () async throws(HubError) in try await hub.issue(id) }) { issue in
            List {
                Section {
                    Text(verbatim: issue.untrusted.topic ?? issue.untrusted.title).font(.headline)
                    if let summary = issue.untrusted.summary { Text(verbatim: summary) }
                    if let cause = issue.untrusted.cause { Text(verbatim: cause).foregroundStyle(.secondary) }
                }
                Section {
                    LabeledContent("Status", value: issue.status?.words ?? "Unknown")
                    LabeledContent("Severity", value: issue.severity?.words ?? "Not yet judged")
                    LabeledContent {
                        Text(verbatim: [issue.untrusted.host, issue.untrusted.stream].compactMap(\.self).joined(separator: " / "))
                    } label: {
                        Text("Where")
                    }
                    LabeledContent("Seen", value: issue.count == 1 ? "Once" : "\(issue.count) times")
                    LabeledContent("First seen", value: issue.firstSeenMs.ago)
                    LabeledContent("Last seen", value: issue.lastSeenMs.ago)
                }
                Section("The last 24 hours") {
                    Chart(Array(issue.lastDay.enumerated()), id: \.offset) { hour in
                        BarMark(x: .value("Hour", hour.offset), y: .value("Sightings", hour.element))
                    }
                    .chartXAxis(.hidden)
                    .frame(height: 80)
                    .accessibilityLabel("Sightings in each of the last 24 hours")
                }
                Section("History") {
                    ForEach(Array(issue.events.enumerated()), id: \.offset) { _, event in
                        LabeledContent(event.type.words, value: event.atMs.ago)
                    }
                }
                Section {
                    Text(verbatim: issue.untrusted.title)
                        .font(.footnote.monospaced())
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                } header: {
                    Text("Log line")
                }
            }
        }
        .navigationTitle("Issue \(id)")
        .navigationBarTitleDisplayMode(.inline)
    }
}
