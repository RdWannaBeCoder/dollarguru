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
        assertScreens(
            NavigationStack {
                ConnectionDetailView(
                    detail: RiveraConnectivity.lakeshoreDetail,
                    accounts: RiveraConnectivity.accounts.filter {
                        RiveraConnectivity.lakeshoreDetail.connection.accountIds.contains($0.id)
                    })
            },
            named: "connection-accounts")
    }

    // MARK: M1.3 Connect a bank (Plaid Link's own screens are Plaid's and aren't snapshotted)

    @Test func connectBankIntro() {
        assertScreens(
            NavigationStack { ConnectBankIntroView(mode: .create, provider: RiveraLinking.provider) },
            named: "connect-intro")
        assertScreens(
            NavigationStack {
                ConnectBankIntroView(
                    mode: .create,
                    provider: LinkProvider(enabled: true, environment: "production", budget: RiveraLinking.fullBudget))
            },
            named: "connect-at-limit")
        assertScreens(
            NavigationStack { ConnectBankIntroView(mode: .update, provider: RiveraLinking.provider) },
            named: "connect-repair")
    }

    @Test func linkProgress() {
        assertScreens(NavigationStack { LinkProgressView(step: .connecting) }, named: "connect-connecting")
        assertScreens(
            NavigationStack {
                LinkProgressView(step: .connected(connection: RiveraLinking.newConnection, mode: .create))
            },
            named: "connect-done")
        assertScreens(
            NavigationStack { LinkProgressView(step: .duplicate(connection: RiveraConnectivity.lakeshore)) },
            named: "connect-duplicate")
        assertScreens(
            NavigationStack { LinkProgressView(step: .failed(code: "INSTITUTION_DOWN")) }, named: "connect-failed")
    }

    @Test func connectionDetailWithAlternatives() {
        assertScreens(
            NavigationStack {
                ConnectionDetailView(
                    detail: RiveraConnectivity.lakeshoreDetail, alternatives: RiveraLinking.alternatives,
                    onDisconnect: {})
            },
            named: "connection-alternatives")
    }

    // MARK: M1.2 statement import (Rivera, Northbank chequing, December 2026)

    @Test func importPreview() {
        let accounts = RiveraConnectivity.accounts
        assertScreens(
            NavigationStack { ImportPreviewView(preview: RiveraImports.ready, accounts: accounts) },
            named: "import-ready")
        assertScreens(
            NavigationStack { ImportPreviewView(preview: RiveraImports.needsAccount, accounts: accounts) },
            named: "import-choose-account")
        assertScreens(
            NavigationStack {
                ImportPreviewView(
                    preview: RiveraImports.checkFailed, accounts: accounts,
                    message: ImportMessages.text(for: "checks_failed"))
            },
            named: "import-check-failed")
    }

    // MARK: M1.4 investment accounts

    @Test func accountType() {
        assertScreens(
            NavigationStack {
                AccountDetailView(
                    detail: RiveraConnectivity.guessedDetail, transactions: [], hasMore: false, onEditType: {})
            },
            named: "account-detail-guessed-type")
        assertScreens(
            NavigationStack { AccountTypeView(account: RiveraConnectivity.guessedDetail.account) },
            named: "account-type")
    }

    @Test func importInvestments() {
        assertScreens(
            NavigationStack {
                ImportPreviewView(
                    preview: RiveraImports.investmentStatement, accounts: RiveraConnectivity.accounts,
                    investments: RiveraImports.investments)
            },
            named: "import-investments")
        // The lower half of the same screen, which the device frame cuts off.
        assertScreens(
            NavigationStack { List { ImportHoldingsSections(investments: RiveraImports.investments) } },
            named: "import-holdings")
    }

    @Test func importQuestions() {
        assertScreens(
            NavigationStack { ImportPreviewView(preview: RiveraImports.unknownPdf, accounts: []) },
            named: "import-claude-consent")
        assertScreens(
            NavigationStack { ImportPreviewView(preview: RiveraImports.dateFormat, accounts: []) },
            named: "import-date-format")
    }

    @Test func importStatus() {
        assertScreens(NavigationStack { ImportStatusView(step: .choosing) }, named: "import-choose")
        assertScreens(NavigationStack { ImportStatusView(step: .reading) }, named: "import-reading")
        assertScreens(
            NavigationStack { ImportStatusView(step: .done(RiveraImports.batch(.committed))) }, named: "import-done")
        assertScreens(
            NavigationStack { ImportStatusView(step: .failed(ImportMessages.text(for: "duplicate_file") ?? "")) },
            named: "import-failed")
    }

    @Test func importsList() {
        assertScreens(NavigationStack { ImportsListView(imports: RiveraImports.history) }, named: "imports-list")
    }

    @Test func updateBalance() {
        let loan = RiveraConnectivity.accounts[10]  // Car loan, a manual debt
        assertScreens(
            NavigationStack { UpdateBalanceView(account: loan, today: RiveraConnectivity.day("2026-12-20")) },
            named: "update-balance")
        let detail = AccountDetail(account: loan, routes: [], findings: [])
        assertScreens(
            NavigationStack {
                AccountDetailView(
                    detail: detail, transactions: [], hasMore: false, onUpdateBalance: {}, onImport: {})
            },
            named: "account-detail-manual")
    }

    @Test func importAccountsMatchTheirCurrencyOnly() {
        #expect(RiveraImports.ready.canCommit)
        #expect(!RiveraImports.needsAccount.canCommit)
        #expect(RiveraImports.checkFailed.checksFailed)
        #expect(ImportPreviewView.period(RiveraImports.batch(.ready)) == "Dec 1, 2026 – Dec 31, 2026")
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
