import DGModels
import Foundation

/// Rivera household connectivity at 2026-12-12 14:41 UTC, as the server answers it (seed
/// expectations: 2 connections need attention, $11,520.00 at risk = Lakeshore $8,400 + Maplecard
/// $3,120). Fictional data only.
enum RiveraConnectivity {
    static func id(_ n: Int) -> UUID {
        UUID(uuidString: String(format: "00000000-0000-4000-8000-%012d", n))!
    }

    static func cad(_ amount: String) -> Money { Money.api(amount: amount, currency: "CAD")! }

    static func at(_ text: String) -> Date { ISO8601DateFormatter().date(from: text)! }

    static func day(_ text: String) -> Date { at(text + "T00:00:00Z") }

    static let northbank = id(101), summit = id(102), cedar = id(103), lakeshore = id(104), maplecard = id(105)

    static func account(
        _ n: Int, _ name: String, _ kind: String, _ balance: String, conn: UUID?,
        status: AccountStatus = .synced, stale: Bool = false, liability: Bool = false
    ) -> AccountSummary {
        AccountSummary(
            id: id(n), name: name, kind: kind, isLiability: liability, currency: "CAD", balance: cad(balance),
            balanceAsOf: at("2026-12-12T14:33:00Z"), stale: stale, status: conn == nil ? .manual : status,
            connectionIds: conn.map { [$0] } ?? [])
    }

    static let accounts: [AccountSummary] = [
        account(1, "Northbank Chequing", "depository", "8420.00", conn: northbank),
        account(2, "Northbank HISA", "depository", "22150.00", conn: northbank),
        account(
            3, "Lakeshore CU Savings", "depository", "8400.00", conn: lakeshore, status: .needsAttention, stale: true),
        account(4, "Maplecard Visa", "credit_card", "-3120.00", conn: maplecard, status: .needsAttention, stale: true,
                liability: true),
        account(5, "Northbank Line of Credit", "line_of_credit", "-4200.00", conn: northbank, liability: true),
        account(6, "Alex RRSP", "investment", "168400.00", conn: summit),
        account(7, "Alex TFSA", "investment", "64100.00", conn: summit),
        account(8, "Maya RESP", "investment", "18200.00", conn: summit),
        account(9, "Northbank 1-yr GIC", "fixed_income_holder", "25000.00", conn: nil),
        account(10, "Cedar Mortgage · Home", "mortgage", "-407600.00", conn: cedar, liability: true),
        account(11, "Car loan", "loan", "-14600.00", conn: nil, liability: true),
        account(12, "Home · Ottawa", "property", "860000.00", conn: nil),
    ]

    // A fixture builder: one argument per column keeps the connection table readable.
    // swiftlint:disable:next function_parameter_count
    static func connection(
        _ id: UUID, _ name: String, _ adapter: String, _ status: ConnectionStatus, accounts: [Int],
        risk: String = "0.00", lastSuccess: String, repair: RepairAction? = nil
    ) -> ConnectionSummary {
        ConnectionSummary(
            id: id, institutionName: name, adapter: adapter, status: status, statusSince: at(lastSuccess),
            lastSuccessAt: at(lastSuccess), accountIds: accounts.map(Self.id), balanceAtRisk: cad(risk), repair: repair)
    }

    static let relink = RepairAction(kind: .relink, reason: "Sign in to your bank again to resume syncing.")
    static let retry = RepairAction(kind: .retry, reason: "The bank's connection is down. We will keep retrying.")

    static let health = HealthCenter(
        connections: [
            connection(lakeshore, "Lakeshore Credit Union", "plaid", .needsReauth, accounts: [3], risk: "8400.00",
                       lastSuccess: "2026-12-10T14:05:00Z", repair: relink),
            connection(maplecard, "Maplecard", "plaid", .degraded, accounts: [4], risk: "3120.00",
                       lastSuccess: "2026-12-09T13:10:00Z", repair: retry),
            connection(
                northbank, "Northbank", "flinks", .healthy, accounts: [1, 2, 5], lastSuccess: "2026-12-12T14:33:00Z"),
            connection(
                summit, "Summit Invest", "plaid", .healthy, accounts: [6, 7, 8], lastSuccess: "2026-12-12T12:41:00Z"),
            connection(cedar, "Cedar Mortgage", "plaid", .healthy, accounts: [10], lastSuccess: "2026-12-11T14:41:00Z"),
        ],
        needsAttention: 2, balanceAtRisk: cad("11520.00"), asOf: at("2026-12-12T14:41:00Z"))

    static let lakeshoreDetail = ConnectionDetail(
        connection: health.connections[0],
        runs: [
            SyncRunSummary(id: id(201), trigger: "scheduled", startedAt: at("2026-12-12T08:05:00Z"), outcome: "failed",
                           errorCode: "auth_required"),
            SyncRunSummary(id: id(202), trigger: "scheduled", startedAt: at("2026-12-10T14:05:00Z"), outcome: "success",
                           errorCode: nil),
        ],
        notices: [])

    static let maplecardDetail = ConnectionDetail(
        connection: health.connections[1],
        runs: [
            SyncRunSummary(id: id(203), trigger: "scheduled", startedAt: at("2026-12-12T13:10:00Z"), outcome: "failed",
                           errorCode: "institution_down"),
        ],
        notices: [
            InstitutionNotice(
                id: id(301), severity: "warning", title: "Maplecard sync delays",
                body: "Maplecard is fixing an outage. Card transactions may arrive late."),
        ])

    static let visaDetail = AccountDetail(
        account: accounts[3],
        routes: [AccountRoute(connectionId: maplecard, adapter: "plaid", historyFrom: day("2025-12-12"))],
        findings: [])

    /// A TFSA the bank describes in a way the server doesn't know (spec M1.4 §3.1).
    static let guessedDetail: AccountDetail = {
        var tfsa = accounts[6]
        tfsa.registeredPlan = "TFSA"
        return AccountDetail(
            account: tfsa,
            routes: [AccountRoute(connectionId: summit, adapter: "plaid", historyFrom: day("2025-12-12"))],
            findings: [Finding(id: id(502), check: "unmapped_subtype", fixable: true)])
    }()

    static let visaTransactions: [BankTransaction] = [
        BankTransaction(id: id(401), postedOn: nil, authorizedAt: at("2026-12-12T13:02:00Z"), pending: true,
                    amount: cad("-6.45"), description: "BLUE DOOR COFFEE"),
        BankTransaction(id: id(402), postedOn: day("2026-12-11"), pending: false, amount: cad("-17.99"),
                    description: "STREAMFLIX", duplicateReviewId: id(501), duplicateStatus: .pending),
        BankTransaction(id: id(403), postedOn: day("2026-12-11"), pending: false, amount: cad("-17.99"),
                    description: "STREAMFLIX"),
        BankTransaction(id: id(404), postedOn: day("2026-12-09"), pending: false, amount: cad("-142.37"),
                    description: "FRESHCO OTTAWA"),
        BankTransaction(id: id(405), postedOn: day("2026-12-05"), pending: false, amount: cad("1500.00"),
                    description: "PAYMENT THANK YOU"),
    ]
}
