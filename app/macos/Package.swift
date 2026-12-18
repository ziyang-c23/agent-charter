// swift-tools-version: 5.9
import PackageDescription
import Foundation

// Some standalone CLT releases pass -I rather than -F for Swift Testing.
let developer = ProcessInfo.processInfo.environment["DEVELOPER_DIR"] ?? "/Library/Developer/CommandLineTools"
let support = developer + "/Library/Developer"
let frameworks = support + "/Frameworks"
let clt = FileManager.default.fileExists(atPath: frameworks + "/Testing.framework")

let package = Package(
    name: "WorkSwitch",
    platforms: [
        .macOS(.v13)
    ],
    products: [
        .executable(name: "WorkSwitch", targets: ["WorkSwitch"])
    ],
    targets: [
        .executableTarget(
            name: "WorkSwitch",
            path: "Sources"
        ),
        .testTarget(
            name: "WorkSwitchTests",
            dependencies: ["WorkSwitch"],
            path: "Tests",
            swiftSettings: clt ? [.unsafeFlags(["-F", frameworks])] : [],
            linkerSettings: clt ? [.unsafeFlags(["-F", frameworks, "-Xlinker", "-rpath",
                "-Xlinker", frameworks, "-Xlinker", "-rpath", "-Xlinker", support + "/usr/lib"])] : []
        )
    ]
)
