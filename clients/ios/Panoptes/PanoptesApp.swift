import PanoptesKit
import SwiftUI

@main
struct PanoptesApp: App {
    @State private var model = AppModel()

    var body: some Scene {
        WindowGroup {
            RootView().environment(model)
        }
    }
}

struct RootView: View {
    @Environment(AppModel.self) private var model
    @Environment(\.scenePhase) private var phase
    @AppStorage(Lock.key) private var locking = false
    @State private var unlocked = false

    var body: some View {
        switch model.phase {
        case .signedOut, .signingIn:
            SignInView()
        case .signedIn(let hub):
            signedIn(hub)
                .overlay {
                    // Covered whenever it is not in front, so that the app switcher shows nothing.
                    if locking && (!unlocked || phase != .active) {
                        LockedView { Task { await unlock() } }
                    }
                }
                .task { if locking && !unlocked { await unlock() } }
                .onChange(of: phase) { _, now in
                    if now == .background { unlocked = false }
                    if now == .active && locking && !unlocked { Task { await unlock() } }
                }
        }
    }

    private func unlock() async {
        unlocked = await Lock.unlock("Open Panoptes")
    }

    private func signedIn(_ hub: Hub) -> some View {
        TabView {
            Tab("Today", systemImage: "eye") { NavigationStack { TodayView(hub: hub) } }
            Tab("Issues", systemImage: "list.bullet") { NavigationStack { IssuesView(hub: hub) } }
            Tab("Tuning", systemImage: "slider.horizontal.3") { NavigationStack { TuningView(hub: hub) } }
            Tab("Settings", systemImage: "gearshape") { NavigationStack { SettingsView(hub: hub) } }
        }
    }
}
