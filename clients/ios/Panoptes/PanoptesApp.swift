import PanoptesKit
import SwiftUI

@main
struct PanoptesApp: App {
    @UIApplicationDelegateAdaptor(NotificationsDelegate.self) private var notifications
    @State private var model = AppModel()

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(model)
                .environment(notifications)
                .onAppear { notifications.opened = { model.opening = $0 } }
        }
    }
}

struct RootView: View {
    @Environment(AppModel.self) private var model
    @Environment(NotificationsDelegate.self) private var notifications
    @Environment(\.scenePhase) private var phase
    @AppStorage(Lock.key) private var locking = false
    @State private var unlocked = false
    @State private var tab = Tab.today
    @State private var today = NavigationPath()

    enum Tab: Hashable { case today, issues, tuning, settings }

    var body: some View {
        switch model.phase {
        case .signedOut, .signingIn:
            SignInView()
        case .signedIn(let hub):
            Group {
                if locking && !unlocked {
                    // Locked: the screens are not built at all, so nothing reads the hub and
                    // nothing behind the lock can be reached by touch or by VoiceOver.
                    LockedView { Task { await unlock() } }
                } else {
                    signedIn(hub)
                        .overlay {
                            // Unlocked but not in front: covered, so that the app switcher's
                            // snapshot shows nothing the hub said.
                            if locking && phase != .active { LockedView {} }
                        }
                }
            }
                .task { if locking && !unlocked { await unlock() } }
                .task {
                    // Apple may give the phone a new token; the hub must have the current one.
                    if UserDefaults.standard.bool(forKey: Notifications.key) {
                        try? await Notifications.pair(hub, notifications)
                    }
                }
                .onChange(of: model.opening) { _, issue in
                    // A tapped notification: its issue, on Today, over whatever was open.
                    guard let issue else { return }
                    tab = .today
                    today = NavigationPath([Route.issue(issue)])
                    model.opening = nil
                }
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
        TabView(selection: $tab) {
            SwiftUI.Tab("Today", systemImage: "eye", value: Tab.today) {
                NavigationStack(path: $today) { TodayView(hub: hub).routes(hub) }
            }
            SwiftUI.Tab("Issues", systemImage: "list.bullet", value: Tab.issues) {
                NavigationStack { IssuesView(hub: hub).routes(hub) }
            }
            SwiftUI.Tab("Tuning", systemImage: "slider.horizontal.3", value: Tab.tuning) {
                NavigationStack { TuningView(hub: hub).routes(hub) }
            }
            SwiftUI.Tab("Settings", systemImage: "gearshape", value: Tab.settings) {
                NavigationStack { SettingsView(hub: hub) }
            }
        }
    }
}
