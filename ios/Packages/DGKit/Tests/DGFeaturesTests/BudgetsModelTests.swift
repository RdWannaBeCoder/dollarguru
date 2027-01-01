import DGModels
import DGStore
import Foundation
import Testing

@testable import DGFeatures

@MainActor
@Suite struct BudgetsModelTests {
    let api = FakeBudgetsAPI()
    let store: CacheStore
    let desk: LedgerDesk
    let model: BudgetsModel

    init() throws {
        store = try CacheStore.inMemory()
        desk = LedgerDesk(api: FakeLedgerAPI(), store: store, now: { Date() })
        model = BudgetsModel(api: api, desk: desk)
    }

    private var household: Budget { RiveraBudgets.household }

    @Test func everythingOpensOfflineFromTheLastAnswer() async {
        await model.reload()
        _ = await model.budget(household.id)
        _ = await model.periods(household.id)
        #expect(model.home?.id == household.id)

        await api.set(failWith: .unreachable)
        let offline = BudgetsModel(api: api, desk: desk)
        offline.loadSaved()
        #expect(offline.budgets == RiveraBudgets.all)
        await offline.reload()
        #expect(desk.isOffline)
        #expect(offline.budgets.count == 3)
        #expect(offline.savedBudget(household.id) == household)
        #expect(await offline.periods(household.id) == RiveraBudgets.periods)
        #expect(offline.savedBudget(RiveraBudgets.travel.id) == RiveraBudgets.travel)  // from the list
    }

    @Test func anEarlierPeriodNeverReplacesTheCurrentOne() async {
        await model.reload()
        let past = await model.budget(household.id, on: RiveraBudgets.november.start)
        #expect(past?.period == RiveraBudgets.november)
        #expect(model.savedBudget(household.id)?.period == RiveraBudgets.december)
        #expect(model.home?.period == RiveraBudgets.december)
    }

    @Test func aFailedCreateIsRepeatedWithTheSameKey() async throws {
        let plan = BudgetPlanDraft(total: RiveraBudgets.cad("300.00"), lines: [])
        let new = NewBudget(name: "Trip", kind: .monthly, startOn: RiveraBudgets.day("2026-12-01"), plan: plan)
        await api.set(writeErrors: [.unreachable])
        #expect(await model.create(new) == .failed("Can't reach DollarGuru. Changes need a connection."))
        guard case .saved = await model.create(new) else {
            Issue.record("not saved")
            return
        }
        _ = await model.create(new)  // the same again, on purpose: a new budget
        let keys = await api.keys
        #expect(keys[0] == keys[1])
        #expect(keys[1] != keys[2])
        #expect(model.budgets.contains { $0.name == "Trip" })
    }

    @Test func aPlanChangedMeanwhileIsNotOverwritten() async {
        await model.reload()
        let plan = BudgetPlanDraft(total: RiveraBudgets.cad("1.00"), lines: [])
        await api.set(writeErrors: [.conflict(code: "conflict", message: "the budget changed")])
        guard case .changedMeanwhile(let latest, _) = await model.change(household, plan, applies: .fromThisPeriod)
        else {
            Issue.record("no conflict")
            return
        }
        #expect(latest == household)
        #expect(await api.plans.isEmpty)
        guard case .saved(let fresh) = await model.change(household, plan, applies: .fromNextPeriod) else {
            Issue.record("not saved")
            return
        }
        #expect(fresh.version == 4)
        #expect(await api.calls.contains("plan 3 from_next_period"))
        #expect(model.budgets.first?.version == 4)
    }

    @Test func oneBudgetIsOnHomeAndAnArchivedOneLeavesTheList() async {
        await model.reload()
        #expect(await model.update(RiveraBudgets.travel.id, BudgetSettings(onHome: true)) == nil)
        #expect(model.budgets.filter(\.onHome).map(\.id) == [RiveraBudgets.travel.id])
        #expect(await model.update(RiveraBudgets.travel.id, BudgetSettings(archived: true)) == nil)
        #expect(!model.budgets.contains { $0.id == RiveraBudgets.travel.id })
        #expect(model.home == nil)
        #expect(await model.archived().map(\.id) == [RiveraBudgets.travel.id])
        await api.set(failWith: .forbidden)
        #expect(
            await model.update(household.id, BudgetSettings(name: "x")) == "Only adults in the household can do that.")
    }

    @Test func aChoiceOnATransactionRefreshesTheBudgets() async {
        let id = RiveraLedger.lakeview.id
        #expect(await model.countsIn(id) == RiveraBudgets.countsIn)
        await api.forget()
        #expect(await model.choose(.add(countOn: RiveraBudgets.day("2026-11-20")), id, in: household.id) == nil)
        #expect(await model.choose(.takeOut, id, in: household.id) == nil)
        #expect(await model.choose(.letThePlanDecide, id, in: household.id) == nil)
        #expect(
            await api.calls == ["pick true on a day", "budgets false", "pick false", "budgets false", "unpick",
                "budgets false"])
        await api.set(writeErrors: [.invalid(message: "the budget has no period on that day")])
        #expect(await model.choose(.add(countOn: nil), id, in: household.id) == "The budget has no period on that day.")
    }

    @Test func moreTransactionsAreAddedOnce() async {
        let first = await model.transactions(household.id, on: nil, part: .all)
        #expect(first?.transactions.count == 3)
        let more = await model.more(after: first ?? RiveraBudgets.transactions, household.id, on: nil, part: .all)
        #expect(more.transactions.map(\.id).suffix(1) == [RiveraLedger.fithub.id])
        #expect(more.transactions.count == 4)
        #expect(more.nextOffset == nil)
    }

    @Test func signingOutForgetsThem() async {
        await model.reload()
        model.clear()
        #expect(model.budgets.isEmpty)
        #expect(!model.hasLoaded)
    }
}
