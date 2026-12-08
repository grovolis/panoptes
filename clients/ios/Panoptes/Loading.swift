import PanoptesKit
import SwiftUI

/// A read of the hub, as a screen shows it: waiting, what it answered, or why it could not.
enum Loaded<Value> {
    case waiting
    case ready(Value)
    case failed(String)
}

/// Reads the hub when the screen appears and when it is pulled down, and signs the app out when
/// the hub has ended the grant.
struct LoadingView<Value: Sendable, Content: View>: View {
    @Environment(AppModel.self) private var model
    let read: @Sendable () async throws(HubError) -> Value
    @ViewBuilder let content: (Value) -> Content
    @State private var loaded: Loaded<Value> = .waiting

    var body: some View {
        Group {
            switch loaded {
            case .waiting:
                ProgressView()
            case .ready(let value):
                content(value)
            case .failed(let sentence):
                ContentUnavailableView {
                    Label("Could not read the hub", systemImage: "exclamationmark.triangle")
                } description: {
                    Text(verbatim: sentence)
                } actions: {
                    Button("Try again") { Task { await load() } }
                }
            }
        }
        .task { await load() }
        .refreshable { await load() }
    }

    private func load() async {
        do {
            loaded = .ready(try await read())
        } catch .signedOut {
            model.signedOutByHub()
        } catch {
            loaded = .failed(error.sentence)
        }
    }
}
