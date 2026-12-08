// swift-tools-version: 6.0
// The app's logic, apart from its screens, so that `swift test` runs it on a Mac with no simulator.
import PackageDescription

let package = Package(
    name: "PanoptesKit",
    platforms: [.iOS(.v18), .macOS(.v15)],
    products: [.library(name: "PanoptesKit", targets: ["PanoptesKit"])],
    targets: [
        .target(name: "PanoptesKit"),
        .testTarget(
            name: "PanoptesKitTests",
            dependencies: ["PanoptesKit"],
            resources: [.copy("Fixtures")]
        ),
    ]
)
