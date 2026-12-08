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

    var body: some View {
        switch model.phase {
        case .signedOut, .signingIn:
            SignInView()
        case .signedIn(let hub):
            TabView {
                Tab("Today", systemImage: "eye") { NavigationStack { TodayView(hub: hub) } }
                Tab("Issues", systemImage: "list.bullet") { NavigationStack { IssuesView(hub: hub) } }
                Tab("Tuning", systemImage: "slider.horizontal.3") { NavigationStack { TuningView(hub: hub) } }
                Tab("Settings", systemImage: "gearshape") { NavigationStack { SettingsView(hub: hub) } }
            }
        }
    }
}
