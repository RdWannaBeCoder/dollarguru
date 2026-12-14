import DGDesign
import DGModels
import SnapshotTesting
import SwiftUI
import Testing

@testable import DGFeatures

/// Every Phase 0 screen in light and dark, at the default and an accessibility text size, on one
/// device (spec M0.7 §4.5). References are recorded on the first run (`record: .missing`) and
/// committed; review them against the PRD screens.
@MainActor
@Suite(.snapshots(record: .missing))
struct ScreenSnapshotTests {
    static let rivera = Household(
        id: UUID(uuidString: "35E6EA90-19FB-53E4-8D2A-CCDFF6208FA2")!, name: "Rivera household",
        baseCurrency: "CAD", homeJurisdiction: "CA-ON")

    static var dec11: Date {
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = TimeZone(identifier: "UTC")!
        return cal.date(from: DateComponents(year: 2026, month: 12, day: 11))!
    }

    static let variants: [(String, ColorScheme, DynamicTypeSize)] = [
        ("light", .light, .large), ("dark", .dark, .large), ("light-ax3", .light, .accessibility3),
    ]

    func assertScreens(_ view: some View, named name: String) {
        for (suffix, scheme, size) in Self.variants {
            let screen = view
                .environment(\.colorScheme, scheme)
                .environment(\.dynamicTypeSize, size)
                .environment(\.locale, Locale(identifier: "en_CA"))
                .environment(\.timeZone, TimeZone(identifier: "America/Toronto")!)
            assertSnapshot(
                of: UIHostingController(rootView: screen),
                as: .image(on: .iPhone13Pro, traits: .init(userInterfaceStyle: scheme == .dark ? .dark : .light)),
                named: "\(name)-\(suffix)")
        }
    }

    @Test func home() {
        let snapshot = HomeSnapshot(
            household: Self.rivera,
            usdCad: FxRate(
                base: "USD", quote: "CAD", asOf: Self.dec11, rate: Decimal(string: "1.3712")!,
                source: "boc_valet"),
            accountCount: 0, lastSynced: nil)
        assertScreens(NavigationStack { HomeView(snapshot: snapshot, isOffline: false) }, named: "home")
    }

    @Test func homeOfflineWithoutRate() {
        let snapshot = HomeSnapshot(household: Self.rivera, usdCad: nil, accountCount: 0, lastSynced: nil)
        assertScreens(NavigationStack { HomeView(snapshot: snapshot, isOffline: true) }, named: "home-offline")
    }

    @Test func placeholders() {
        assertScreens(
            PlaceholderScreen(
                title: "Guru", symbol: "bubble.left.and.text.bubble.right",
                heading: "Guru arrives in Phase 3",
                message: "Ask questions about your money and get answers grounded in your own numbers."),
            named: "guru")
        assertScreens(
            PlaceholderScreen(
                title: "Money", symbol: "list.bullet.rectangle", heading: "Transactions and budgets",
                message: "Your accounts, spending and budgets appear here once you connect a bank (Phase 1)."),
            named: "money")
    }

    @Test func createHousehold() {
        assertScreens(
            CreateHouseholdView(suggestedName: "Alex", isBusy: false, errorMessage: nil) { _, _ in },
            named: "create-household")
    }

    @Test func lockAndPrivacyCover() {
        assertScreens(LockView(unlock: {}), named: "lock")
        assertScreens(DGPrivacyCover(), named: "privacy-cover")
    }

    @Test func rateFormatting() {
        #expect(HomeView.format(Decimal(string: "1.3712")!) == "1.3712")
    }
}
