// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "NodeConsole",
    platforms: [
        .macOS(.v14),
    ],
    products: [
        .executable(name: "NodeConsole", targets: ["NodeConsole"]),
        .executable(name: "NodeConsoleCheck", targets: ["NodeConsoleCheck"]),
        .library(name: "NodeConsoleCore", targets: ["NodeConsoleCore"]),
    ],
    targets: [
        .target(
            name: "NodeConsoleCore",
            path: "Sources/NodeConsoleCore"
        ),
        .executableTarget(
            name: "NodeConsole",
            dependencies: ["NodeConsoleCore"],
            path: "Sources/NodeConsole"
        ),
        .executableTarget(
            name: "NodeConsoleCheck",
            dependencies: ["NodeConsoleCore"],
            path: "Sources/NodeConsoleCheck"
        ),
        .testTarget(
            name: "NodeConsoleCoreTests",
            dependencies: ["NodeConsoleCore"],
            path: "Tests/NodeConsoleCoreTests"
        ),
    ]
)
