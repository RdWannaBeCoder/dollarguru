// swift-tools-version: 6.2
// DGKit: the app's feature modules (docs/04 §iOS, spec M0.7 §4.1). Every dependency is pinned to
// an exact version; Package.resolved is committed. INV-10: no payment, StoreKit or Apple Pay APIs.
import PackageDescription

let strict: [SwiftSetting] = [
    .swiftLanguageMode(.v6),
    .enableUpcomingFeature("ExistentialAny"),
    .unsafeFlags(["-warnings-as-errors"]),
]

let package = Package(
    name: "DGKit",
    defaultLocalization: "en",
    platforms: [.iOS(.v26)],
    products: [
        .library(name: "DGDesign", targets: ["DGDesign"]),
        .library(name: "DGModels", targets: ["DGModels"]),
        .library(name: "DGAPI", targets: ["DGAPI"]),
        .library(name: "DGStore", targets: ["DGStore"]),
        .library(name: "DGAuth", targets: ["DGAuth"]),
        .library(name: "DGFeatures", targets: ["DGFeatures"]),
    ],
    dependencies: [
        .package(url: "https://github.com/apple/swift-openapi-generator", exact: "1.14.4"),
        .package(url: "https://github.com/apple/swift-openapi-runtime", exact: "1.13.4"),
        .package(url: "https://github.com/apple/swift-openapi-urlsession", exact: "1.4.0"),
        .package(url: "https://github.com/apple/swift-http-types", exact: "1.8.0"),
        .package(url: "https://github.com/groue/GRDB.swift", exact: "7.12.1"),
        .package(url: "https://github.com/pointfreeco/swift-snapshot-testing", exact: "1.19.7"),
    ],
    targets: [
        .target(name: "DGDesign", swiftSettings: strict),
        .target(name: "DGModels", swiftSettings: strict),
        .target(
            name: "DGAPI",
            dependencies: [
                "DGModels",
                .product(name: "OpenAPIRuntime", package: "swift-openapi-runtime"),
                .product(name: "OpenAPIURLSession", package: "swift-openapi-urlsession"),
                .product(name: "HTTPTypes", package: "swift-http-types"),
            ],
            // Generated code is not ours to lint; keep strict mode for hand-written files only.
            swiftSettings: [.swiftLanguageMode(.v6)],
            plugins: [.plugin(name: "OpenAPIGenerator", package: "swift-openapi-generator")]
        ),
        .target(
            name: "DGStore",
            dependencies: ["DGModels", .product(name: "GRDB", package: "GRDB.swift")],
            swiftSettings: strict
        ),
        .target(name: "DGAuth", dependencies: ["DGAPI", "DGModels"], swiftSettings: strict),
        .target(
            name: "DGFeatures",
            dependencies: ["DGDesign", "DGModels", "DGAPI", "DGStore", "DGAuth"],
            swiftSettings: strict
        ),
        .testTarget(name: "DGModelsTests", dependencies: ["DGModels"]),
        .testTarget(name: "DGDesignTests", dependencies: ["DGDesign"]),
        .testTarget(name: "DGStoreTests", dependencies: ["DGStore", "DGModels"]),
        .testTarget(
            name: "DGAuthTests",
            dependencies: [
                "DGAuth", "DGAPI", "DGModels", .product(name: "HTTPTypes", package: "swift-http-types"),
                .product(name: "OpenAPIRuntime", package: "swift-openapi-runtime"),
            ]
        ),
        .testTarget(
            name: "DGFeaturesTests",
            dependencies: [
                "DGFeatures", "DGStore", "DGModels",
                .product(name: "SnapshotTesting", package: "swift-snapshot-testing"),
            ],
            exclude: ["__Snapshots__"]
        ),
    ]
)
