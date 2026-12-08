import PanoptesKit
import SwiftUI

/// Every screen a tab can lead to, by value. Each tab's stack turns a route into its screen in one
/// place, at its root, so that no two screens register a destination for the same type and no link
/// builds its screen before it is followed.
enum Route: Hashable {
    case issue(Int)
    case story(Int)
    case lines(stream: Int)
    case host(Int)
    case digest
}

extension View {
    /// The tab's one destination for every route.
    func routes(_ hub: Hub) -> some View {
        navigationDestination(for: Route.self) { route in
            switch route {
            case .issue(let id): IssueView(hub: hub, id: id)
            case .story(let id): StoryView(hub: hub, id: id)
            case .lines(let stream): LogsView(hub: hub, stream: stream)
            case .host(let id): HostView(hub: hub, id: id)
            case .digest: DigestView(hub: hub)
            }
        }
    }
}
