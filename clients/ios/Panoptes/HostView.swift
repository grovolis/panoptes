import PanoptesKit
import SwiftUI

/// One host: its state, and its open issues, newest first.
struct HostView: View {
    let hub: Hub
    let id: Int

    private struct Read: Sendable {
        let host: HostLine?
        let issues: IssueList
    }

    var body: some View {
        LoadingView(read: { [id] () async throws(HubError) -> Read in
            let overview = try await hub.overview(host: id)
            let issues = try await hub.issues(host: id)
            return Read(host: overview.hosts.first { $0.id == id }, issues: issues)
        }) { read in
            VStack(spacing: 0) {
                if let host = read.host {
                    HStack {
                        Circle().fill(host.state.colour).frame(width: 8, height: 8)
                        Text(host.state.words)
                        Spacer()
                        if let last = host.lastReadMs { Text("Read \(last.ago)").foregroundStyle(.secondary) }
                    }
                    .font(.subheadline)
                    .padding(.horizontal)
                    .padding(.bottom, 8)
                }
                if read.issues.issues.isEmpty {
                    ContentUnavailableView("Nothing open", systemImage: "checkmark.circle")
                } else {
                    IssuePages(hub: hub, host: id, first: read.issues)
                }
            }
            .navigationTitle(Text(verbatim: read.host?.untrusted.name ?? "Host"))
        }
        .navigationBarTitleDisplayMode(.inline)
    }
}
