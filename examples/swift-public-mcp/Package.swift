// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "OafPublicMcp",
    platforms: [
        .macOS(.v13),
    ],
    products: [
        .library(name: "OafPublicMcp", targets: ["OafPublicMcp"]),
        .executable(name: "oaf-public-mcp-demo", targets: ["OafPublicMcpDemo"]),
    ],
    targets: [
        .target(name: "OafPublicMcp"),
        .executableTarget(name: "OafPublicMcpDemo", dependencies: ["OafPublicMcp"]),
        .testTarget(name: "OafPublicMcpTests", dependencies: ["OafPublicMcp"]),
    ]
)
