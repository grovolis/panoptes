import PanoptesKit
import SwiftUI

/// A stream's recent lines, read from its source as the page opens, repeats folded.
struct LogsView: View {
    let hub: Hub
    let stream: Int

    var body: some View {
        LoadingView(read: { () async throws(HubError) in try await hub.logs(stream: stream) }) { logs in
            List {
                if logs.lines.isEmpty {
                    Text("No recent lines.").foregroundStyle(.secondary)
                }
                ForEach(logs.lines) { line in
                    VStack(alignment: .leading, spacing: 4) {
                        // Log text is untrusted: shown as text, never read as markup.
                        Text(verbatim: line.untrusted.text)
                            .font(.footnote.monospaced())
                            .textSelection(.enabled)
                        HStack {
                            Text(line.became.words)
                            if line.count > 1 { Text("× \(line.count)") }
                            Spacer()
                            Text(line.lastMs.ago)
                        }
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                    }
                }
            }
        }
        .navigationTitle("Recent lines")
        .navigationBarTitleDisplayMode(.inline)
    }
}

extension Became {
    var words: String {
        switch self {
        case .ignored: "Ignored by a rule"
        case .issue: "Part of an issue"
        case .harmless: "Judged harmless"
        case .new: "New"
        case .known: "Known"
        }
    }
}
