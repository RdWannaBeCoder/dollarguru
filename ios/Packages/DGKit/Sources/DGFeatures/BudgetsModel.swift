import DGModels
import DGStore
import Foundation
import Observation

/// Money › Budgets, the Home card and "Counts in" (spec M1.9 §7). The server works out every
/// number; this keeps its last answers so the screens open offline. Changes need a connection.
@MainActor
@Observable
public final class BudgetsModel {
    /// The running budgets, in the server's order.
    public private(set) var budgets: [Budget] = []
    public private(set) var hasLoaded = false
    public private(set) var isSaving = false

    @ObservationIgnored private let api: any BudgetsAPI
    @ObservationIgnored let desk: LedgerDesk
    /// The budget being created and its key, so a retry after a timeout never makes it twice.
    @ObservationIgnored private var pendingNew: (budget: NewBudget, key: String)?

    /// Shares the transactions' desk: one offline flag, one notice and one wording per failure.
    init(api: any BudgetsAPI, desk: LedgerDesk) {
        self.api = api
        self.desk = desk
    }

    typealias Key = CacheStore.ReadModelKey

    /// The one budget shown on Home.
    public var home: Budget? { budgets.first(where: \.onHome) }

    func loadSaved() {
        budgets = desk.saved([Budget].self, Key.budgets) ?? budgets
    }

    func clear() {
        budgets = []
        hasLoaded = false
        pendingNew = nil
    }

    // MARK: reading

    public func reload() async {
        if budgets.isEmpty { loadSaved() }
        let api = api
        if let fresh = await desk.read(Key.budgets, { _ in try await api.budgets(archived: false) }) {
            budgets = fresh
        }
        hasLoaded = true
    }

    /// The archived ones; empty while offline.
    public func archived() async -> [Budget] {
        let api = api
        let all = await desk.read { _ in try await api.budgets(archived: true) }
        return (all ?? []).filter(\.archived)
    }

    /// The last opened copy in its current period, else the list's.
    public func savedBudget(_ id: UUID) -> Budget? {
        budgets.first { $0.id == id } ?? desk.saved(Budget.self, Key.budget(id))
    }

    /// One budget in the period that has `day`; without a day, the current one.
    public func budget(_ id: UUID, on day: Date? = nil) async -> Budget? {
        let api = api
        // Only the current period is kept: a past one must never be shown as today's.
        let fresh = await desk.read(day == nil ? Key.budget(id) : nil) { _ in try await api.budget(id, on: day) }
        if day == nil, let fresh { replace(fresh) }
        return fresh
    }

    public func periods(_ id: UUID) async -> [BudgetPeriod] {
        let api = api
        let key = Key.budgetPeriods(id)
        let fresh = await desk.read(key) { _ in try await api.periods(id) }
        return fresh ?? desk.saved([BudgetPeriod].self, key) ?? []
    }

    public func transactions(_ id: UUID, on day: Date?, part: BudgetPart) async -> BudgetTransactionPage? {
        let api = api
        return await desk.read { _ in try await api.transactions(id, on: day, part: part, offset: 0) }
    }

    /// `page` with the next rows added, or as it is when they can't be fetched.
    public func more(
        after page: BudgetTransactionPage, _ id: UUID, on day: Date?, part: BudgetPart
    ) async -> BudgetTransactionPage {
        guard let offset = page.nextOffset else { return page }
        let api = api
        let next = await desk.read { _ in try await api.transactions(id, on: day, part: part, offset: offset) }
        guard let next else { return page }
        let known = Set(page.transactions.map(\.id))
        return BudgetTransactionPage(
            transactions: page.transactions + next.transactions.filter { !known.contains($0.id) },
            total: next.total, nextOffset: next.nextOffset)
    }

    public func suggestions() async -> BudgetSuggestions? {
        let api = api
        return await desk.read { _ in try await api.suggestions() }
    }

    /// Where a transaction counts; nil when that can't be fetched.
    public func countsIn(_ transaction: UUID) async -> [CountsIn]? {
        let api = api
        return await desk.read { _ in try await api.countsIn(transaction: transaction) }
    }

    // MARK: changing

    public enum SaveOutcome: Equatable, Sendable {
        case saved(Budget)
        /// Someone changed it meanwhile: nothing was overwritten, this is the latest.
        case changedMeanwhile(Budget?, String)
        case failed(String)
    }

    public func create(_ new: NewBudget) async -> SaveOutcome {
        let key = key(for: new)
        isSaving = true
        defer { isSaving = false }
        do {
            let made = try await api.create(new, key: key)
            pendingNew = nil
            await reload()
            return .saved(made)
        } catch {
            return .failed(desk.message(for: error))
        }
    }

    public func change(_ budget: Budget, _ plan: BudgetPlanDraft, applies: BudgetApplies) async -> SaveOutcome {
        isSaving = true
        defer { isSaving = false }
        do {
            let fresh = try await api.changePlan(
                budget.id, version: budget.version, applies: applies, plan, key: UUID().uuidString)
            keep(fresh)
            return .saved(fresh)
        } catch LedgerError.conflict(code: "conflict", _) {
            let latest = await self.budget(budget.id)
            return .changedMeanwhile(
                latest, String(localized: "This changed in the meantime. Here is the latest; please try again."))
        } catch {
            return .failed(desk.message(for: error))
        }
    }

    /// Rename, show on Home, archive or bring back. Returns what went wrong, or nil.
    public func update(_ id: UUID, _ settings: BudgetSettings) async -> String? {
        let api = api
        return await write { key in _ = try await api.update(id, settings, key: key) }
    }

    public enum Choice: Equatable, Sendable {
        /// Count it, in the period that has the day when one is given.
        case add(countOn: Date?)
        case takeOut
        case letThePlanDecide
    }

    public func choose(_ choice: Choice, _ transaction: UUID, in budget: UUID) async -> String? {
        let api = api
        return await write { key in
            switch choice {
            case .add(let day):
                try await api.pick(budget, transaction: transaction, included: true, countOn: day, key: key)
            case .takeOut:
                try await api.pick(budget, transaction: transaction, included: false, countOn: nil, key: key)
            case .letThePlanDecide:
                try await api.unpick(budget, transaction: transaction, key: key)
            }
        }
    }

    private func write(_ work: (String) async throws -> Void) async -> String? {
        isSaving = true
        defer { isSaving = false }
        if let problem = await desk.write({ _, key in try await work(key) }) { return problem }
        await reload()
        return nil
    }

    private func keep(_ budget: Budget) {
        desk.save(budget, Key.budget(budget.id))
        replace(budget)
    }

    private func replace(_ budget: Budget) {
        guard let i = budgets.firstIndex(where: { $0.id == budget.id }) else { return }
        budgets[i] = budget
    }

    private func key(for new: NewBudget) -> String {
        if let pendingNew, pendingNew.budget == new { return pendingNew.key }
        let key = UUID().uuidString
        pendingNew = (new, key)
        return key
    }
}
