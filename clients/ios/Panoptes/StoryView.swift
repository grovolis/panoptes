import PanoptesKit
import SwiftUI

/// Issues that began together, as the web app tells them.
struct StoryView: View {
    let hub: Hub
    let id: Int

    var body: some View {
        LoadingView(read: { () async throws(HubError) in try await hub.story(id) }) { story in
            List {
                Section {
                    Text(verbatim: story.untrusted.title).font(.headline)
                    if let cause = story.untrusted.cause { Text(verbatim: cause).foregroundStyle(.secondary) }
                    LabeledContent("Began", value: story.beganMs.ago)
                    if let resolved = story.resolvedMs { LabeledContent("Settled", value: resolved.ago) }
                }
                Section("Its issues") {
                    ForEach(story.members) { member in
                        NavigationLink {
                            IssueView(hub: hub, id: member.issueId)
                        } label: {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(verbatim: member.untrusted.title)
                                Text(verbatim: [member.untrusted.host, member.untrusted.stream].compactMap(\.self).joined(separator: " / "))
                                    .font(.caption).foregroundStyle(.secondary)
                            }
                        }
                    }
                    if let omitted = story.omitted, omitted > 0 {
                        Text("And \(omitted) more").foregroundStyle(.secondary)
                    }
                }
            }
        }
        .navigationTitle("Story")
        .navigationBarTitleDisplayMode(.inline)
    }
}
