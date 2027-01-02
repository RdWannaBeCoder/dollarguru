import DGModels
import Foundation

/// The Rivera budgets at 2026-12-12, as the server answers them (seed expectations: $4,870.00 of
/// $10,000.00 in December, Groceries 56%, Dining out 91%, travel 75%). Fictional data only.
enum RiveraBudgets {
    static func id(_ n: Int) -> UUID { RiveraConnectivity.id(n) }
    static func cad(_ amount: String) -> Money { RiveraConnectivity.cad(amount) }
    static func day(_ text: String) -> Date { RiveraConnectivity.day(text) }

    static func figures(
        _ planned: String, spent: String, percent: Int?, projected: String? = nil, pending: String = "0.00",
        carried: String = "0.00", status: BudgetStatus = .onTrack
    ) -> BudgetFigures {
        let available = plus(cad(planned), cad(carried))
        let out = cad(spent)
        return BudgetFigures(
            planned: cad(planned), carriedIn: cad(carried), available: available, spent: out, pending: cad(pending),
            remaining: plus(available, cad("-" + spent)), usedPercent: percent, projected: projected.map(cad),
            status: status)
    }

    private static func plus(_ a: Money, _ b: Money) -> Money {
        Money(minorUnits: a.minorUnits + b.minorUnits, currency: a.currency, scale: a.scale)
    }

    static let groceries = BudgetLine(
        id: id(3001), name: nil, categoryIds: [RiveraLedger.groceries.id],
        carry: BudgetCarry(rollover: .unused, cap: cad("100.00")),
        figures: figures("1100.00", spent: "612.00", percent: 56, projected: "1164.41", status: .headingOver))
    static let dining = BudgetLine(
        id: id(3002), name: nil, categoryIds: [RiveraLedger.dining.id], carry: BudgetCarry(),
        figures: figures("500.00", spent: "455.00", percent: 91, projected: "849.20", status: .headingOver))

    static let december = BudgetPeriod(
        start: day("2026-12-01"), end: day("2026-12-31"), days: 31, daysElapsed: 12,
        total: figures("10000.00", spent: "4870.00", percent: 49, projected: "8312.60", pending: "3.00"),
        lines: [groceries, dining],
        everythingElse: figures("8400.00", spent: "3803.00", percent: 45, projected: "6298.99", pending: "3.00"),
        historyPeriods: 1, earlyEstimate: true, unsortedCount: 2, unsorted: cad("55.00"))
    static let november = BudgetPeriod(
        start: day("2026-11-01"), end: day("2026-11-30"), days: 30, daysElapsed: 30,
        total: figures("10000.00", spent: "9412.35", percent: 94, status: .near), lines: [],
        everythingElse: figures("10000.00", spent: "9412.35", percent: 94, status: .near), unsorted: cad("0.00"))
    static let october = BudgetPeriod(
        start: day("2026-10-01"), end: day("2026-10-31"), days: 31, daysElapsed: 31,
        total: figures("10000.00", spent: "10230.10", percent: 102, status: .over), lines: [],
        everythingElse: figures("10000.00", spent: "10230.10", percent: 102, status: .over), unsorted: cad("0.00"))
    static let periods = [december, november, october]

    static let household = Budget(
        id: id(3000), name: "Household budget", kind: .monthly, startOn: day("2026-01-01"), onHome: true, version: 3,
        period: december, unconvertedCount: 1)
    static let travel = Budget(
        id: id(3010), name: "Travel 2026", kind: .annual, startOn: day("2026-01-01"), endOn: day("2026-12-31"),
        filter: BudgetFilter(tags: ["travel"]),
        period: BudgetPeriod(
            start: day("2026-01-01"), end: day("2026-12-31"), days: 365, daysElapsed: 346,
            total: figures("12000.00", spent: "8940.00", percent: 75), lines: [],
            everythingElse: figures("12000.00", spent: "8940.00", percent: 75), unsorted: cad("0.00")))
    static let party = Budget(
        id: id(3020), name: "Maya's birthday", kind: .event, startOn: day("2026-12-05"), endOn: day("2026-12-20"),
        filter: BudgetFilter(byHand: true),
        period: BudgetPeriod(
            start: day("2026-12-05"), end: day("2026-12-20"), days: 16, daysElapsed: 8,
            total: figures("300.00", spent: "318.45", percent: 106, status: .over), lines: [],
            everythingElse: figures("300.00", spent: "318.45", percent: 106, status: .over), unsorted: cad("0.00")))
    static let all = [household, travel, party]

    static let transactions = BudgetTransactionPage(
        transactions: [
            BudgetTransaction(transaction: RiveraLedger.payqx, counted: cad("1.00")),
            BudgetTransaction(transaction: RiveraLedger.lakeview, counted: cad("186.42")),
            BudgetTransaction(transaction: RiveraLedger.bistro, counted: cad("80.00"), byHand: true),
        ], total: 41, nextOffset: 3)

    static let countsIn = [
        CountsIn(
            id: household.id, name: household.name, counted: cad("186.42"), periodStart: day("2026-12-01")),
        CountsIn(id: travel.id, name: travel.name, counted: nil, periodStart: nil),
        CountsIn(id: party.id, name: party.name, counted: nil, periodStart: nil, choice: .removed),
    ]

    static let suggestions = BudgetSuggestions(
        months: 1, total: cad("9412.35"),
        categories: [
            .init(categoryId: RiveraLedger.groceries.id, amount: cad("1131.20")),
            .init(categoryId: RiveraLedger.dining.id, amount: cad("742.10")),
            .init(categoryId: RiveraLedger.food.id, amount: cad("20.00")),
        ])
}
