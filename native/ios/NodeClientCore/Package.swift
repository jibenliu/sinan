// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "NodeClientCore",
    platforms: [
        .iOS(.v17),
        .macOS(.v14),
    ],
    products: [
        .library(name: "NodeClientCore", targets: ["NodeClientCore"]),
        .executable(name: "NodeClientCheck", targets: ["NodeClientCheck"]),
    ],
    targets: [
        .target(
            name: "NodeClientCore",
            path: "Sources/NodeClientCore"
        ),
        .executableTarget(
            name: "NodeClientCheck",
            dependencies: ["NodeClientCore"],
            path: "Sources/NodeClientCheck"
        ),
        .testTarget(
            name: "NodeClientCoreTests",
            dependencies: ["NodeClientCore"],
            path: "Tests/NodeClientCoreTests"
        ),
    ]
)
