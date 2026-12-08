import PanoptesKit
import SwiftUI

/// Where a fact or a rule is kept: a host the hub reads, and one of its streams.
private struct PlacePicker: View {
    let places: Places
    let hubWide: Bool
    @Binding var host: PlaceHost?
    @Binding var stream: PlaceStream?

    var body: some View {
        Picker("Host", selection: $host) {
            if hubWide { Text("The whole hub").tag(PlaceHost?.none) }
            ForEach(places.hosts) { Text(verbatim: $0.untrusted.name).tag(Optional($0)) }
        }
        .onChange(of: host) { stream = nil }
        if let host {
            Picker("Stream", selection: $stream) {
                if hubWide { Text("All of the host").tag(PlaceStream?.none) }
                ForEach(host.streams) { Text(verbatim: $0.untrusted.name).tag(Optional($0)) }
            }
        }
    }
}

/// A fact for the whole hub, a host or one of its streams.
struct NewFactForm: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(AppModel.self) private var model
    let hub: Hub
    let added: @MainActor () async -> Void
    @State private var text = ""
    @State private var host: PlaceHost?
    @State private var stream: PlaceStream?
    @State private var attempt = Attempt()

    var body: some View {
        NavigationStack {
            LoadingView(read: { () async throws(HubError) in try await hub.places() }) { places in
                Form {
                    Section {
                        TextField("What the model should know", text: $text, axis: .vertical)
                            .lineLimit(3...6)
                    } footer: {
                        Text("At most 300 characters. Never a password or a key: it is sent to the model.")
                    }
                    Section("About") {
                        PlacePicker(places: places, hubWide: true, host: $host, stream: $stream)
                    }
                }
            }
            .navigationTitle("New fact")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Add") { add() }
                        .disabled(attempt.busy || text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
            .refusals(attempt)
        }
    }

    private func add() {
        Task {
            await attempt.run(model, then: ReloadAction(run: added)) { () async throws(HubError) in
                _ = try await hub.addFact(text, host: stream == nil ? host?.id : nil, stream: stream?.id)
                dismiss()
            }
        }
    }
}

/// An ignore rule on one stream: every line, or the lines a pattern matches.
struct NewRuleForm: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(AppModel.self) private var model
    let hub: Hub
    let added: @MainActor () async -> Void
    @State private var host: PlaceHost?
    @State private var stream: PlaceStream?
    @State private var everyLine = false
    @State private var pattern = ""
    @State private var note = ""
    @State private var attempt = Attempt()

    var body: some View {
        NavigationStack {
            LoadingView(read: { () async throws(HubError) in try await hub.places() }) { places in
                Form {
                    Section("On") {
                        PlacePicker(places: places, hubWide: false, host: $host, stream: $stream)
                    }
                    Section {
                        Toggle("Every line of the stream", isOn: $everyLine)
                        if !everyLine {
                            TextField("A regular expression", text: $pattern)
                                .font(.body.monospaced())
                                .textInputAutocapitalization(.never)
                                .autocorrectionDisabled()
                        }
                    } footer: {
                        Text(
                            everyLine
                                ? "Nothing the stream logs will count, and its open issues are resolved."
                                : "Lines it matches are passed over, and the open issues they made are resolved.")
                    }
                    Section {
                        TextField("Why, for you to remember later", text: $note)
                    }
                }
            }
            .navigationTitle("New ignore rule")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Add") { add() }.disabled(attempt.busy || stream == nil || (!everyLine && pattern.isEmpty))
                }
            }
            .refusals(attempt)
        }
    }

    private func add() {
        guard let stream else { return }
        let words = note.trimmingCharacters(in: .whitespacesAndNewlines)
        Task {
            await attempt.run(model, then: ReloadAction(run: added)) { () async throws(HubError) in
                _ = try await hub.addRule(
                    stream: stream.id, pattern: everyLine ? nil : pattern, note: words.isEmpty ? nil : words)
                dismiss()
            }
        }
    }
}
