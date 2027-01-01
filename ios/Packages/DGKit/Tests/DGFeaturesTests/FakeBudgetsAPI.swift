import DGModels
import Foundation

/// A scripted budgets server: answers with Rivera data and keeps what it was asked.
actor FakeBudgetsAPI: BudgetsAPI {
    var failWith: LedgerError?
    /// Thrown once by each of the next writes, in order.
    var writeErrors: [LedgerError] = []
    private(set) var calls: [String] = []
    private(set) var keys: [String] = []
    private(set) var plans: [BudgetPlanDraft] = []
    private(set) var made: [NewBudget] = []
    private var running = RiveraBudgets.all

    func set(failWith error: LedgerError?) { failWith = error }
    func set(writeErrors errors: [LedgerError]) { writeErrors = errors }
    func forget() { calls = [] }

    private func asked(_ name: String) throws {
        calls.append(name)
        if let failWith { throw failWith }
    }

    private func wrote(_ name: String, _ key: String) throws {
        keys.append(key)
        try asked(name)
        if !writeErrors.isEmpty { throw writeErrors.removeFirst() }
    }

    private func find(_ id: UUID) throws -> Budget {
        guard let found = running.first(where: { $0.id == id }) else { throw LedgerError.notFound }
        return found
    }

    func budgets(archived: Bool) async throws -> [Budget] {
        try asked("budgets \(archived)")
        return running.filter { archived || !$0.archived }
    }

    func budget(_ id: UUID, on day: Date?) async throws -> Budget {
        try asked("budget\(day == nil ? "" : " on a day")")
        var found = try find(id)
        if let day, let period = RiveraBudgets.periods.first(where: { $0.start <= day && day <= $0.end }) {
            found.period = period
        }
        return found
    }

    func periods(_ id: UUID) async throws -> [BudgetPeriod] {
        try asked("periods")
        return RiveraBudgets.periods
    }

    func transactions(
        _ id: UUID, on day: Date?, part: BudgetPart, offset: Int
    ) async throws -> BudgetTransactionPage {
        try asked("transactions \(offset)")
        if offset > 0 {
            // One row moved down a page meanwhile, and one is new.
            return BudgetTransactionPage(
                transactions: [
                    BudgetTransaction(transaction: RiveraLedger.bistro, counted: RiveraBudgets.cad("80.00")),
                    BudgetTransaction(transaction: RiveraLedger.fithub, counted: RiveraBudgets.cad("54.00")),
                ], total: 41)
        }
        return RiveraBudgets.transactions
    }

    func suggestions() async throws -> BudgetSuggestions {
        try asked("suggestions")
        return RiveraBudgets.suggestions
    }

    func create(_ new: NewBudget, key: String) async throws -> Budget {
        try wrote("create \(new.name)", key)
        made.append(new)
        var budget = RiveraBudgets.party
        budget.id = RiveraBudgets.id(3099)
        budget.name = new.name
        running.append(budget)
        return budget
    }

    func changePlan(
        _ id: UUID, version: Int, applies: BudgetApplies, _ plan: BudgetPlanDraft, key: String
    ) async throws -> Budget {
        try wrote("plan \(version) \(applies.rawValue)", key)
        plans.append(plan)
        var budget = try find(id)
        budget.version = version + 1
        replace(budget)
        return budget
    }

    func update(_ id: UUID, _ settings: BudgetSettings, key: String) async throws -> Budget {
        try wrote("update", key)
        var budget = try find(id)
        budget.name = settings.name ?? budget.name
        budget.archived = settings.archived ?? budget.archived
        if settings.onHome == true { for i in running.indices { running[i].onHome = false } }
        budget.onHome = (settings.onHome ?? budget.onHome) && !budget.archived
        replace(budget)
        return budget
    }

    private func replace(_ budget: Budget) {
        for i in running.indices where running[i].id == budget.id { running[i] = budget }
    }

    func countsIn(transaction: UUID) async throws -> [CountsIn] {
        try asked("countsIn")
        return RiveraBudgets.countsIn
    }

    func pick(_ id: UUID, transaction: UUID, included: Bool, countOn day: Date?, key: String) async throws {
        try wrote("pick \(included)\(day == nil ? "" : " on a day")", key)
    }

    func unpick(_ id: UUID, transaction: UUID, key: String) async throws { try wrote("unpick", key) }
}
