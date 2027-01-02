import DGModels
import Foundation
import Testing

@testable import DGFeatures

@Suite struct BudgetWordsTests {
    static func period(_ start: String, _ end: String) -> String {
        BudgetWords.period(RiveraBudgets.day(start), RiveraBudgets.day(end))
    }

    @Test func periodsReadAsPeopleSayThem() {
        #expect(Self.period("2026-12-01", "2026-12-31") == "December 2026")
        #expect(Self.period("2027-02-01", "2027-02-28") == "February 2027")
        #expect(Self.period("2026-01-01", "2026-12-31") == "2026")
        #expect(Self.period("2026-12-15", "2027-01-14") == "Dec 15, 2026 – Jan 14, 2027")
        #expect(Self.period("2026-12-01", "2026-12-14") == "Dec 1, 2026 – Dec 14, 2026")
    }

    @Test func timeLeft() {
        #expect(BudgetWords.timeLeft(RiveraBudgets.december) == "19 days left")
        #expect(BudgetWords.timeLeft(RiveraBudgets.november) == "Ended")
        var last = RiveraBudgets.december
        last.daysElapsed = 30
        #expect(BudgetWords.timeLeft(last) == "1 day left")
        last.daysElapsed = 0
        #expect(BudgetWords.timeLeft(last) == "Starts Dec 1, 2026")
    }

    @Test func amountsInWords() {
        let december = RiveraBudgets.december
        #expect(BudgetWords.spent(december.total) == "$4,870.00 of $10,000.00")
        #expect(
            BudgetWords.projected(december.lines[0].figures, early: true) == "Heading for $1,164.41 (early estimate)")
        #expect(BudgetWords.projected(RiveraBudgets.november.total, early: false) == nil)
        #expect(BudgetWords.left(december.total) == "$5,130.00 left")
        #expect(BudgetWords.left(RiveraBudgets.october.total) == "$230.10 over")
        #expect(BudgetWords.carried(december.total) == nil)
        let carried = RiveraBudgets.figures("500.00", spent: "0.00", percent: 0, carried: "-45.00")
        #expect(BudgetWords.carried(carried) == "$500.00 planned, $45.00 overspent before")
        let more = RiveraBudgets.figures("500.00", spent: "0.00", percent: 0, carried: "45.00")
        #expect(BudgetWords.carried(more) == "$500.00 planned + $45.00 from before")
        #expect(BudgetWords.pending(december.total) == "+ $3.00 pending")
        #expect(BudgetWords.pending(more) == nil)
    }

    @Test func aLineGoesByItsNameOrItsCategories() {
        var line = RiveraBudgets.groceries
        #expect(BudgetWords.name(line, RiveraLedger.categories) == "Groceries")
        line.name = "Eating"
        #expect(BudgetWords.name(line, RiveraLedger.categories) == "Eating")
        line.name = nil
        #expect(BudgetWords.name(line, []) == "Category")
    }

    @Test func noticesCount() {
        #expect(
            BudgetWords.unsorted(RiveraBudgets.december)
                == "2 transactions ($55.00) aren't sorted yet, so lines may read low.")
        #expect(BudgetWords.unsorted(RiveraBudgets.november) == nil)
        #expect(
            BudgetWords.unconverted(1)
                == "1 transaction has no exchange rate yet, so it isn't counted.")
        #expect(
            BudgetWords.unconverted(3)
                == "3 transactions have no exchange rate yet, so they aren't counted.")
        #expect(BudgetWords.unconverted(0) == nil)
    }

    @Test func chipsOnlyForKindsThereAre() {
        #expect(BudgetGroup.present(in: RiveraBudgets.all) == [.monthly, .annual, .events])
        #expect(BudgetGroup.present(in: [RiveraBudgets.household]) == [])
        #expect(BudgetGroup.of(.semimonthly) == .payCheque)
        #expect(BudgetGroup.of(.biweekly) == .payCheque)
    }

    @Test func countsInReadsPlainly() {
        let texts = RiveraBudgets.countsIn.map(BudgetWords.countsIn)
        #expect(
            texts == ["$186.42 in the period from Dec 1, 2026", "Not in this budget", "Taken out by hand"])
    }
}
