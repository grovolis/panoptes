import PanoptesKit
import SwiftUI

struct SettingsView: View {
    @Environment(AppModel.self) private var model
    let hub: Hub
    @State private var origin = ""
    @State private var version: String?
    @AppStorage(Lock.key) private var locking = false
    @AppStorage(Notifications.key) private var notifying = false
    @Environment(NotificationsDelegate.self) private var notifications
    @State private var notifyProblem: String?
    @State private var switching = false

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
                Toggle("Notifications", isOn: Binding(get: { notifying }, set: { want in switchNotifications(want) }))
                    .disabled(switching)
                if let notifyProblem { Text(verbatim: notifyProblem).font(.footnote).foregroundStyle(.orange) }
            } footer: {
                Text("Alerts from the hub, sealed for this phone, through the project's push relay. Neither the relay nor Apple can read them.")
            }
            Section {
                Toggle("Lock with Face ID", isOn: Binding(get: { locking }, set: { want in
                    // Turned on only once the owner has shown they can unlock it.
                    Task { locking = want ? await Lock.unlock("Lock Panoptes with Face ID") : false }
                }))
            } footer: {
                Text("Asks for Face ID, or your passcode, when Panoptes opens and when you come back to it.")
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

    private func switchNotifications(_ want: Bool) {
        notifyProblem = nil
        switching = true
        Task {
            defer { switching = false }
            if want {
                do {
                    try await Notifications.pair(hub, notifications)
                    notifying = true
                } catch {
                    notifyProblem = Notifications.sentence(error)
                }
            } else {
                // Off here, whatever the hub says: it removes the phone when it next fails to reach it.
                _ = try? await hub.unpair()
                UIApplication.shared.unregisterForRemoteNotifications()
                notifying = false
            }
        }
    }
}
