import DGModels
import Foundation
import Testing

@testable import DGFeatures

@Suite struct BudgetFormTests {
    static func cad(_ amount: String) -> Money { RiveraBudgets.cad(amount) }

    static func new(_ change: (inout BudgetForm) -> Void = { _ in }) -> BudgetForm {
        var form = BudgetForm(currency: "CAD", today: RiveraBudgets.day("2026-12-12"))
        form.name = " Household "
        form.total = "$1,000"
        change(&form)
        return form
    }

    @Test func aNewBudgetStartsOnTheFirstOfTheMonth() throws {
        let made = try #require(Self.new().newBudget)
        #expect(made.name == "Household")
        #expect(made.kind == .monthly)
        #expect(made.startOn == RiveraBudgets.day("2026-12-01"))
        #expect(made.endOn == nil)
        #expect(made.secondDay == nil)
        #expect(made.plan.total == Self.cad("1000.00"))
        #expect(made.plan.thresholds == [80, 100])
    }

    @Test func datesFollowTheKind() throws {
        let annual = try #require(Self.new { $0.kind = .annual }.newBudget)
        #expect(annual.startOn == RiveraBudgets.day("2026-01-01"))
        let event = Self.new { $0.kind = .event }
        #expect(event.startOn == RiveraBudgets.day("2026-12-12"))
        #expect(event.newBudget?.endOn == event.endOn)
        #expect(Self.new {
            $0.kind = .event
            $0.endOn = RiveraBudgets.day("2026-12-01")
        }.problem == "The last day is before the first.")
        // A day the person chose stays when the kind changes.
        #expect(Self.new {
            $0.startOn = RiveraBudgets.day("2026-11-15")
            $0.kind = .biweekly
        }.startOn == RiveraBudgets.day("2026-11-15"))
    }

    @Test(arguments: [(15, 31, true), (15, 15, false), (28, 30, false), (30, 15, true)])
    func twiceAMonthNeedsTwoDays(first: Int, second: Int, good: Bool) {
        let form = Self.new {
            $0.kind = .semimonthly
            $0.startOn = RiveraBudgets.day(String(format: "2026-12-%02d", first))
            $0.secondDay = second
        }
        #expect((form.newBudget?.secondDay == second) == good)
    }

    @Test func linesTakeTheUsualAmount() throws {
        var form = Self.new()
        form.add(RiveraLedger.groceries.id, usual: Self.cad("610.20"))
        form.add(RiveraLedger.dining.id, usual: nil)
        #expect(form.problem == "Enter an amount for every line.")
        form.lines[1].amount = "300"
        form.lines[1].rollover = .both
        form.lines[1].cap = "50"
        let plan = try #require(form.plan)
        #expect(plan.lines.map(\.planned) == [Self.cad("610.20"), Self.cad("300.00")])
        #expect(plan.lines.allSatisfy { $0.id == nil })
        #expect(plan.lines[1].carry == BudgetCarry(rollover: .both, cap: Self.cad("50.00")))
        #expect(form.leftForEverythingElse == Self.cad("89.80"))
    }

    @Test func whatTheServerWouldRefuseIsSaidFirst() {
        #expect(Self.new { $0.name = " " }.problem == "Give it a name.")
        #expect(Self.new { $0.total = "" }.problem == "Enter the total.")
        #expect(Self.new { $0.total = "-5" }.problem == "Enter the total.")
        #expect(Self.new { $0.total = "1.234" }.problem == "Enter the total.")
        #expect(Self.new { $0.lines = [.init(amount: "5")] }.problem == "Choose a category for every line.")
        let two = [RiveraLedger.groceries.id, RiveraLedger.dining.id]
        #expect(
            Self.new { $0.lines = [.init(categoryIds: two, amount: "5")] }.problem
                == "A line with several categories needs a name.")
        #expect(
            Self.new {
                $0.lines = [.init(categoryIds: [two[0]], amount: "5"), .init(categoryIds: [two[0]], amount: "6")]
            }.problem == "A category can be in only one line.")
        #expect(
            Self.new { $0.lines = [.init(categoryIds: [two[0]], amount: "1000.01")] }.problem
                == "The lines add up to $1,000.01, more than the total.")
        for marks in ["80, x", "0", "501", "1,2,3,4,5,6"] {
            #expect(Self.new { $0.thresholds = marks }.problem == "Warn at up to five percentages from 1 to 500.")
        }
        #expect(Self.new { $0.thresholds = "100, 50,50 " }.plan?.thresholds == [50, 100])
        #expect(Self.new { $0.thresholds = "" }.plan?.thresholds == [])
    }

    @Test func editingKeepsWhatTheFormDoesNotShow() throws {
        var budget = RiveraBudgets.household
        budget.filter.merchantKeys = ["sys:fixture_fithub"]
        budget.filter.withoutTags = ["work"]
        var form = BudgetForm(budget)
        #expect(!form.isNew)
        #expect(form.total == "10000.00")
        #expect(form.lines.map(\.amount) == ["1100.00", "500.00"])
        #expect(form.lines[0].cap == "100.00")
        form.lines.removeLast()
        let plan = try #require(form.plan)
        #expect(plan.filter == budget.filter)
        #expect(plan.lines.map(\.id) == [RiveraBudgets.groceries.id])
        #expect(plan.lines[0].carry == RiveraBudgets.groceries.carry)
    }

    @Test func aCapWithoutRolloverIsNotSent() {
        let form = Self.new {
            $0.restRollover = .none
            $0.restCap = "nonsense"
        }
        #expect(form.plan?.everythingElse == BudgetCarry())
        #expect(Self.new {
            $0.restRollover = .unused
            $0.restCap = "nonsense"
        }.problem == "Check the most that rolls over.")
    }

    @Test func anEventHasNoNextPeriod() {
        #expect(BudgetForm(RiveraBudgets.party).appliesChoices == [])
        #expect(BudgetForm(RiveraBudgets.household).appliesChoices == BudgetApplies.allCases)
        #expect(Self.new().appliesChoices == [])
    }

    @Test func aLineCoversSpendingOnly() {
        let shop = RiveraLedger.parent(690, "business", "Business", "business")
        let all = RiveraLedger.categories + [shop]
        let groups = { Set(BudgetForm.choices(all, business: $0).map(\.group)) }
        #expect(groups(false) == ["essential", "discretionary"])
        #expect(groups(true) == ["essential", "discretionary", "business"])
    }

    @Test func aParentsUsualAmountIncludesWhatIsUnderIt() {
        let usual = { BudgetForm.usual($0, RiveraBudgets.suggestions, RiveraLedger.categories) }
        #expect(usual([RiveraLedger.dining.id]) == Self.cad("742.10"))
        #expect(usual([RiveraLedger.food.id]) == Self.cad("1893.30"))
        #expect(usual([RiveraLedger.food.id, RiveraLedger.dining.id]) == Self.cad("1893.30"))
        #expect(usual([RiveraLedger.fitness.id]) == nil)
    }
}
