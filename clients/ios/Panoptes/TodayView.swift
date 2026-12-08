import PanoptesKit
import SwiftUI

struct TodayView: View {
    let hub: Hub

    var body: some View {
        LoadingView(read: { () async throws(HubError) in try await hub.overview() }) { overview in
            List {
                Section {
                    LabeledContent("State", value: overview.state.words)
                    LabeledContent("Needs you", value: "\(overview.needs)")
                    LabeledContent("Open issues", value: "\(overview.open)")
                    if let last = overview.lastRunMs {
                        LabeledContent("Last read", value: last.ago)
                    }
                }
                if !overview.top.isEmpty {
                    Section("Needs you") {
                        ForEach(overview.top) { need in
                            if let id = need.issueId {
                                NavigationLink(value: id) { NeedRow(need: need) }
                            } else {
                                NeedRow(need: need)
                            }
                        }
                    }
                }
                Section {
                    NavigationLink("The latest digest") { DigestView(hub: hub) }
                }
                Section("Hosts") {
                    ForEach(overview.hosts) { host in
                        NavigationLink {
                            HostView(hub: hub, host: host)
                        } label: {
                            HStack {
                                Circle().fill(host.state.colour).frame(width: 8, height: 8)
                                Text(verbatim: host.untrusted.name)
                                Spacer()
                                Text(host.state.words).foregroundStyle(.secondary)
                            }
                            .accessibilityElement(children: .combine)
                        }
                    }
                }
            }
            .navigationDestination(for: Int.self) { IssueView(hub: hub, id: $0) }
        }
        .navigationTitle("Today")
    }
}

private struct NeedRow: View {
    let need: NeedLine

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(verbatim: need.untrusted.title).lineLimit(2)
            HStack(spacing: 6) {
                Text(need.reason.words)
                Text(verbatim: "·")
                Text(verbatim: [need.untrusted.host, need.untrusted.stream].compactMap(\.self).joined(separator: " / "))
                if need.issues > 1 { Text("· \(need.issues) issues") }
            }
            .font(.footnote)
            .foregroundStyle(.secondary)
        }
    }
}
