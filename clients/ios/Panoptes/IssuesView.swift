import PanoptesKit
import SwiftUI

struct IssuesView: View {
    let hub: Hub

    var body: some View {
        LoadingView(read: { () async throws(HubError) in try await hub.issues() }) { first in
            IssuePages(hub: hub, host: nil, first: first)
        }
        .navigationTitle("Issues")
        .navigationDestination(for: Int.self) { IssueView(hub: hub, id: $0) }
    }
}

/// The first page, and each next one the hub's cursor leads to as the list is scrolled.
struct IssuePages: View {
    let hub: Hub
    let host: Int?
    let first: IssueList
    @State private var more: [IssueLine] = []
    @State private var cursor: String?
    @State private var started = false

    var body: some View {
        List {
            ForEach(first.issues + more) { issue in
                NavigationLink(value: issue.id) { IssueRow(issue: issue) }
            }
            if let cursor = started ? cursor : first.cursor {
                ProgressView()
                    .frame(maxWidth: .infinity)
                    .task(id: cursor) { await next(cursor) }
            }
        }
        .onChange(of: first.issues.first?.id) {
            more = []
            started = false
        }
    }

    private func next(_ after: String) async {
        guard let page = try? await hub.issues(host: host, cursor: after) else { return }
        more += page.issues
        cursor = page.cursor
        started = true
    }
}

private struct IssueRow: View {
    let issue: IssueLine

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(verbatim: issue.untrusted.title).lineLimit(2)
            HStack(spacing: 6) {
                Text(issue.severity?.words ?? "Not yet judged")
                Text(verbatim: "·")
                Text(verbatim: [issue.untrusted.host, issue.untrusted.stream].compactMap(\.self).joined(separator: " / "))
                Text(verbatim: "·")
                Text(issue.lastSeenMs.ago)
            }
            .font(.footnote)
            .foregroundStyle(.secondary)
        }
    }
}
