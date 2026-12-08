import PanoptesKit
import SwiftUI

/// The daily digest: the model's account of the day, and its issues, as the email says them.
struct DigestView: View {
    let hub: Hub
    @State private var day: Date?
    @State private var picking = false

    var body: some View {
        let wanted = day.map(Self.dated) ?? "latest"
        return LoadingView(read: { () async throws(HubError) in try await hub.digest(wanted) }) { digest in
            List {
                Section {
                    LabeledContent("From", value: digest.periodStartMs.hubDate.formatted(date: .abbreviated, time: .shortened))
                    LabeledContent("To", value: digest.periodEndMs.hubDate.formatted(date: .abbreviated, time: .shortened))
                }
                if let words = digest.untrusted {
                    if let broke = words.broke { Section("What broke") { Text(verbatim: broke) } }
                    if let still = words.stillBroken { Section("Still broken") { Text(verbatim: still) } }
                    if let wait = words.canWait { Section("Can wait") { Text(verbatim: wait) } }
                }
                Section("Its issues") {
                    ForEach(digest.items) { item in
                        NavigationLink {
                            IssueView(hub: hub, id: item.issueId)
                        } label: {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(verbatim: item.untrusted.title)
                                HStack(spacing: 6) {
                                    Text(item.category.words)
                                    Text(verbatim: "·")
                                    Text(verbatim: [item.untrusted.host, item.untrusted.stream].compactMap(\.self).joined(separator: " / "))
                                }
                                .font(.caption).foregroundStyle(.secondary)
                            }
                        }
                    }
                }
            }
        }
        .id(day)
        .navigationTitle(day == nil ? "Latest digest" : "Digest")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .primaryAction) {
                Button("An earlier day", systemImage: "calendar") { picking = true }
            }
        }
        .sheet(isPresented: $picking) {
            NavigationStack {
                DatePicker(
                    "Day", selection: Binding(get: { day ?? .now }, set: { day = $0 }), in: ...Date.now,
                    displayedComponents: .date
                )
                .datePickerStyle(.graphical)
                .padding()
                .toolbar { Button("Done") { picking = false } }
            }
            .presentationDetents([.medium])
        }
    }

    /// The day as the hub dates a digest, in this device's calendar.
    private nonisolated static func dated(_ day: Date) -> String {
        // From this device's calendar: the ISO 8601 style would read the day in UTC.
        let parts = Calendar.current.dateComponents([.year, .month, .day], from: day)
        return String(format: "%04d-%02d-%02d", parts.year ?? 0, parts.month ?? 0, parts.day ?? 0)
    }
}

extension DigestCategory {
    var words: String {
        switch self {
        case .new: "New"
        case .worse: "Worse"
        case .open: "Still open"
        case .fixed: "Fixed"
        }
    }
}
