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
    }

    // MARK: M1.1 connectivity (Rivera at 2026-12-12 14:41 UTC)

    @Test func homeWithStaleBalances() {
        let snapshot = HomeSnapshot(household: Self.rivera, usdCad: nil, accountCount: 12, lastSynced: nil)
        assertScreens(
            NavigationStack {
                HomeView(snapshot: snapshot, isOffline: false, health: RiveraConnectivity.health, hasAccounts: true)
            },
            named: "home-stale")
    }

    @Test func money() {
        assertScreens(
            NavigationStack {
                AccountsListView(accounts: RiveraConnectivity.accounts, savedAt: nil, isOffline: false)
            },
            named: "money")
        assertScreens(
            NavigationStack { AccountsListView(accounts: [], savedAt: nil, isOffline: false) },
            named: "money-empty")
    }

    @Test func accountDetail() {
        assertScreens(
            NavigationStack {
                AccountDetailView(
                    detail: RiveraConnectivity.visaDetail, transactions: RiveraConnectivity.visaTransactions,
                    hasMore: true)
            },
            named: "account-detail")
    }

    @Test func healthCenter() {
        assertScreens(
            NavigationStack {
                HealthCenterView(
                    health: RiveraConnectivity.health, isOffline: false, now: RiveraConnectivity.health.asOf)
            },
            named: "health-center")
    }

    @Test func connectionDetail() {
        assertScreens(
            NavigationStack { ConnectionDetailView(detail: RiveraConnectivity.lakeshoreDetail) },
            named: "connection-needs-reauth")
        assertScreens(
            NavigationStack {
                ConnectionDetailView(detail: RiveraConnectivity.maplecardDetail, notice: "Trying again now.")
            },
            named: "connection-degraded")
    }

    @Test func accountGroupsFollowKindOrder() {
        let titles = AccountsListView.groups(RiveraConnectivity.accounts).map(\.title)
        #expect(
            titles == [
                "Bank accounts", "Credit cards", "Lines of credit", "Loans", "Mortgages", "Investments",
                "GICs and bonds", "Property",
            ])
    }

    @Test func moneyFormatting() {
        #expect(RiveraConnectivity.cad("11520.00").formatted() == "$11,520.00")
        #expect(RiveraConnectivity.cad("-3120.00").formatted() == "-$3,120.00")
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

    @Test func calendarDaysAreNotShiftedByTheTimeZone() {
        // 2026-12-11 is stored as midnight UTC; in Toronto that instant is still Dec 10.
        #expect(AccountDetailView.dayFormat.format(Self.dec11) == "Dec 11, 2026")
    }

    @Test func rateFormatting() {
        #expect(HomeView.format(Decimal(string: "1.3712")!) == "1.3712")
    }
}
