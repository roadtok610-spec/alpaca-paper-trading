// swift-tools-version:5.9
import PackageDescription

// Vapor 4 app (Ben, 2026-12-19: "Make it vapor compatible — I want to
// add webhooks to the app later"). v1 runs only the `poll-usage`
// command from GitHub Actions; the HTTP server exists so webhook
// routes can be added without restructuring.
let package = Package(
    name: "usage-monitor",
    platforms: [.macOS(.v13)],
    dependencies: [
        .package(url: "https://github.com/vapor/vapor.git", from: "4.89.0"),
    ],
    targets: [
        .executableTarget(name: "Run", dependencies: [
            .target(name: "App"),
        ]),
        .target(name: "App", dependencies: [
            .product(name: "Vapor", package: "vapor"),
        ]),
        .testTarget(name: "AppTests", dependencies: [
            .target(name: "App"),
            .product(name: "XCTVapor", package: "vapor"),
        ]),
    ]
)
