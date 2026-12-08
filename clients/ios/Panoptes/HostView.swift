import PanoptesKit
import SwiftUI

/// One host: its state, and its open issues, newest first.
struct HostView: View {
    let hub: Hub
    let host: HostLine

    var body: some View {
        LoadingView(read: { [id = host.id] () async throws(HubError) in try await hub.issues(host: id) }) { first in
            VStack(spacing: 0) {
                HStack {
                    Circle().fill(host.state.colour).frame(width: 8, height: 8)
                    Text(host.state.words)
                    Spacer()
                    if let read = host.lastReadMs { Text("Read \(read.ago)").foregroundStyle(.secondary) }
                }
                .font(.subheadline)
                .padding(.horizontal)
                .padding(.bottom, 8)
                if first.issues.isEmpty {
                    ContentUnavailableView("Nothing open", systemImage: "checkmark.circle")
                } else {
                    IssuePages(hub: hub, host: host.id, first: first)
                }
            }
        }
        .navigationTitle(Text(verbatim: host.untrusted.name))
        .navigationBarTitleDisplayMode(.inline)
        .navigationDestination(for: Int.self) { IssueView(hub: hub, id: $0) }
    }
}
