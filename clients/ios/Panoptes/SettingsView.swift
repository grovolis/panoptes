import PanoptesKit
import SwiftUI

struct SettingsView: View {
    @Environment(AppModel.self) private var model
    let hub: Hub
    @State private var origin = ""
    @State private var version: String?

    var body: some View {
        Form {
            Section("Hub") {
                LabeledContent {
                    Text(verbatim: origin)
                } label: {
                    Text("Address")
                }
                LabeledContent("Version", value: version ?? "…")
            }
            Section {
                LabeledContent("App version", value: AppModel.version)
            }
            Section {
                Button("Sign out", role: .destructive) { Task { await model.signOut() } }
            } footer: {
                Text("Signing out ends this app's access at the hub.")
            }
        }
        .navigationTitle("Settings")
        .task {
            origin = await hub.address.origin
            version = (try? await hub.identify())?.version
        }
    }
}
