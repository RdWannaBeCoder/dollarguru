import DGModels
import Foundation
import OpenAPIRuntime

/// `/v1/budgets` and what hangs off it (spec M1.9 §5), mapped to app models. Refusals arrive as
/// `LedgerError`s, as for transactions.
public struct LiveBudgetsAPI: BudgetsAPI {
    typealias Schemas = Components.Schemas

    private let client: Client

    public init(client: Client) {
        self.client = client
    }

    private func call<T: Sendable>(_ work: () async throws -> T) async throws -> T {
        try await LedgerErrorMiddleware.calling(work)
    }

    private static func required<T>(_ value: T?) throws -> T { try LiveLedgerAPI.required(value) }

    // MARK: reading

    public func budgets(archived: Bool) async throws -> [Budget] {
        let body = try await call { try await client.listBudgets(query: .init(archived: archived)).ok.body.json }
        return body.budgets.compactMap(Self.map)
    }

    public func budget(_ id: UUID, on day: Date?) async throws -> Budget {
        let body = try await call {
            try await client.getBudget(
                path: .init(budgetId: Wire.pathId(id)), query: .init(on: day.map(Wire.dayString))
            ).ok.body.json
        }
        return try Self.required(Self.map(body))
    }

    public func periods(_ id: UUID) async throws -> [BudgetPeriod] {
        let body = try await call {
            try await client.listBudgetPeriods(path: .init(budgetId: Wire.pathId(id))).ok.body.json
        }
        return body.periods.compactMap(Self.map)
    }

    public func transactions(
        _ id: UUID, on day: Date?, part: BudgetPart, offset: Int
    ) async throws -> BudgetTransactionPage {
        let line: String? =
            switch part {
            case .all: nil
            case .line(let id): Wire.pathId(id)
            case .everythingElse: "rest"
            }
        let body = try await call {
            try await client.listBudgetTransactions(
                path: .init(budgetId: Wire.pathId(id)),
                query: .init(
                    on: day.map(Wire.dayString), line: line, offset: offset, limit: LiveLedgerAPI.pageSize)
            ).ok.body.json
        }
        return BudgetTransactionPage(
            transactions: body.transactions.compactMap { t in
                guard let transaction = LiveLedgerAPI.map(t.transaction), let counted = Self.money(t.counted) else {
                    return nil
                }
                return BudgetTransaction(transaction: transaction, counted: counted, byHand: t.byHand)
            },
            total: body.total, nextOffset: body.nextOffset)
    }

    public func suggestions() async throws -> BudgetSuggestions {
        let body = try await call { try await client.getBudgetSuggestions().ok.body.json }
        return BudgetSuggestions(
            months: body.months, total: try Self.required(Self.money(body.total)),
            categories: body.categories.compactMap { c in
                guard let id = Wire.uuid(c.categoryId), let amount = Self.money(c.amount) else { return nil }
                return .init(categoryId: id, amount: amount)
            })
    }

    public func countsIn(transaction: UUID) async throws -> [CountsIn] {
        let body = try await call {
            try await client.listTransactionBudgets(path: .init(transactionId: Wire.pathId(transaction))).ok.body.json
        }
        return body.budgets.compactMap { b in
            Wire.uuid(b.budgetId).map { id in
                CountsIn(
                    id: id, name: b.name, counted: Self.money(b.counted), periodStart: b.periodStart.flatMap(Wire.day),
                    choice: b.choice.flatMap { .init(rawValue: $0.rawValue) })
            }
        }
    }

    // MARK: writing

    public func create(_ new: NewBudget, key: String) async throws -> Budget {
        let kind = try Self.required(Schemas.PeriodKind(rawValue: new.kind.rawValue))
        let sent = Schemas.BudgetIn(
            name: new.name, periodType: kind, startOn: Wire.dayString(new.startOn),
            endOn: new.endOn.map(Wire.dayString), secondDay: new.secondDay, onHome: new.onHome,
            plan: Self.wire(new.plan))
        let body = try await call {
            try await client.createBudget(headers: .init(idempotencyKey: key), body: .json(sent)).created.body.json
        }
        return try Self.required(Self.map(body))
    }

    public func changePlan(
        _ id: UUID, version: Int, applies: BudgetApplies, _ plan: BudgetPlanDraft, key: String
    ) async throws -> Budget {
        let sent = Schemas.PlanChangeIn(
            expectedVersion: version, applies: try Self.required(.init(rawValue: applies.rawValue)),
            plan: Self.wire(plan))
        let body = try await call {
            try await client.changeBudgetPlan(
                path: .init(budgetId: Wire.pathId(id)), headers: .init(idempotencyKey: key), body: .json(sent)
            ).ok.body.json
        }
        return try Self.required(Self.map(body))
    }

    public func update(_ id: UUID, _ settings: BudgetSettings, key: String) async throws -> Budget {
        let body = try await call {
            try await client.updateBudget(
                path: .init(budgetId: Wire.pathId(id)), headers: .init(idempotencyKey: key),
                body: .json(.init(name: settings.name, onHome: settings.onHome, archived: settings.archived))
            ).ok.body.json
        }
        return try Self.required(Self.map(body))
    }

    public func pick(_ id: UUID, transaction: UUID, included: Bool, countOn day: Date?, key: String) async throws {
        _ = try await call {
            try await client.pickBudgetTransaction(
                path: .init(budgetId: Wire.pathId(id), transactionId: Wire.pathId(transaction)),
                headers: .init(idempotencyKey: key),
                body: .json(.init(included: included, countOn: day.map(Wire.dayString)))
            ).ok
        }
    }

    public func unpick(_ id: UUID, transaction: UUID, key: String) async throws {
        _ = try await call {
            try await client.resetBudgetTransaction(
                path: .init(budgetId: Wire.pathId(id), transactionId: Wire.pathId(transaction)),
                headers: .init(idempotencyKey: key)
            ).ok
        }
    }

    // MARK: mapping

    private static func money(_ m: Schemas.MoneyOut?) -> Money? { LiveConnectivityAPI.money(m) }

    static func wire(_ plan: BudgetPlanDraft) -> Schemas.PlanIn {
        .init(
            total: LiveLedgerAPI.wire(plan.total),
            lines: plan.lines.map { x in
                .init(
                    id: x.id.map(Wire.pathId), name: x.name, categoryIds: x.categoryIds.map(Wire.pathId),
                    planned: LiveLedgerAPI.wire(x.planned), carry: wire(x.carry))
            },
            filter: .init(
                accountIds: plan.filter.accountIds.map(Wire.pathId), tags: plan.filter.tags,
                merchantKeys: plan.filter.merchantKeys, withoutTags: plan.filter.withoutTags,
                business: plan.filter.business, byHand: plan.filter.byHand),
            thresholds: plan.thresholds, everythingElseCarry: wire(plan.everythingElse))
    }

    private static func wire(_ carry: BudgetCarry) -> Schemas.CarryIn {
        .init(rollover: .init(rawValue: carry.rollover.rawValue), cap: carry.cap.map(LiveLedgerAPI.wire))
    }

    private static func map(_ c: Schemas.CarryOut) -> BudgetCarry {
        BudgetCarry(rollover: .init(rawValue: c.rollover.rawValue) ?? .none, cap: money(c.cap))
    }

    private static func map(_ f: Schemas.FiguresOut) -> BudgetFigures? {
        guard let planned = money(f.planned), let carriedIn = money(f.carriedIn), let available = money(f.available),
            let spent = money(f.spent), let pending = money(f.pending), let remaining = money(f.remaining),
            let status = BudgetStatus(rawValue: f.status.rawValue)
        else { return nil }
        return BudgetFigures(
            planned: planned, carriedIn: carriedIn, available: available, spent: spent, pending: pending,
            remaining: remaining, usedPercent: f.usedPercent, projected: money(f.projected), status: status)
    }

    /// nil when any part doesn't map: a budget with a line missing would show a wrong sum.
    static func map(_ p: Schemas.BudgetPeriodOut) -> BudgetPeriod? {
        let lines = p.lines.compactMap { x -> BudgetLine? in
            guard let id = Wire.uuid(x.id), let figures = map(x.figures) else { return nil }
            return BudgetLine(
                id: id, name: x.name, categoryIds: Wire.uuids(x.categoryIds), carry: map(x.carry), figures: figures)
        }
        guard lines.count == p.lines.count, let start = Wire.day(p.start), let end = Wire.day(p.end),
            let total = map(p.total), let rest = map(p.everythingElse), let unsorted = money(p.unsorted)
        else { return nil }
        return BudgetPeriod(
            start: start, end: end, days: p.days, daysElapsed: p.daysElapsed, total: total, lines: lines,
            everythingElse: rest, everythingElseCarry: map(p.everythingElseCarry), historyPeriods: p.historyPeriods,
            earlyEstimate: p.earlyEstimate, unsortedCount: p.unsortedCount, unsorted: unsorted)
    }

    static func map(_ b: Schemas.BudgetDetail) -> Budget? {
        guard let id = Wire.uuid(b.id), let kind = BudgetKind(rawValue: b.periodType.rawValue),
            let start = Wire.day(b.startOn), let period = map(b.period)
        else { return nil }
        return Budget(
            id: id, name: b.name, kind: kind, startOn: start, endOn: b.endOn.flatMap(Wire.day), secondDay: b.secondDay,
            onHome: b.onHome, archived: b.archived, version: b.version, thresholds: b.thresholds,
            filter: BudgetFilter(
                accountIds: Wire.uuids(b.filter.accountIds), tags: b.filter.tags, merchantKeys: b.filter.merchantKeys,
                withoutTags: b.filter.withoutTags, business: b.filter.business, byHand: b.filter.byHand),
            period: period, unconvertedCount: b.unconvertedCount)
    }
}
