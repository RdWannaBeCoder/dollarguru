import DGModels
import DGStore
import SwiftUI
import Testing

@testable import DGFeatures

/// The M1.9 screens (spec §7) with Rivera data: the list, one budget, the editor and "Counts in".
extension ScreenSnapshotTests {
    @Test func budgets() {
        assertScreens(
            NavigationStack {
                BudgetsListView(budgets: RiveraBudgets.all).moneySections(.constant(.budgets))
            },
            named: "budgets")
        assertScreens(
            NavigationStack { BudgetsListView(budgets: [], isOffline: true) }, named: "budgets-none-offline")
        assertScreens(
            NavigationStack { ArchivedBudgetsView(budgets: [RiveraBudgets.party]) }, named: "budgets-archived")
    }

    @Test func budgetDetail() {
        let past = Array(RiveraBudgets.periods.dropFirst())
        assertScreens(
            NavigationStack {
                BudgetDetailView(budget: RiveraBudgets.household, categories: RiveraLedger.categories, past: past)
            },
            named: "budget-detail")
        // Without lines there is room for the earlier periods and the settings.
        var plain = RiveraBudgets.travel
        plain.onHome = true
        assertScreens(
            NavigationStack {
                BudgetDetailView(budget: plain, categories: RiveraLedger.categories, past: past)
            },
            named: "budget-detail-no-lines")
        assertScreens(
            NavigationStack {
                BudgetTransactionsView(
                    title: "Household budget", page: RiveraBudgets.transactions, accounts: RiveraLedger.accountNames)
            },
            named: "budget-transactions")
    }

    @Test func budgetEditor() {
        func editor(_ form: BudgetForm) -> some View {
            NavigationStack {
                BudgetEditorView(
                    form: .constant(form), categories: RiveraLedger.categories, accounts: RiveraConnectivity.accounts,
                    suggestions: RiveraBudgets.suggestions)
            }
        }
        var new = BudgetForm(currency: "CAD", today: RiveraLedger.day(12))
        new.kind = .semimonthly
        new.name = "Pay cheque"
        assertScreens(editor(new), named: "budget-new")
        assertScreens(editor(BudgetForm(RiveraBudgets.household)), named: "budget-edit")
        assertScreens(
            NavigationStack {
                CategoryPicksView(
                    categories: BudgetForm.choices(RiveraLedger.categories, business: false),
                    picked: .constant([RiveraLedger.groceries.id, RiveraLedger.dining.id]))
            },
            named: "budget-line-categories")
    }

    @Test func countsIn() {
        assertScreens(
            NavigationStack {
                LedgerDetailView(
                    detail: RiveraLedger.lakeviewDetail, accounts: RiveraLedger.accountNames,
                    budgets: RiveraBudgets.countsIn)
            },
            named: "transaction-counts-in")
        assertScreens(
            NavigationStack {
                CountsInView(entry: RiveraBudgets.countsIn[0], today: RiveraLedger.day(12))
            },
            named: "counts-in")
    }

    @Test func homeWithABudget() {
        let snapshot = HomeSnapshot(household: Self.rivera, usdCad: nil, accountCount: 12, lastSynced: nil)
        assertScreens(
            NavigationStack {
                HomeView(snapshot: snapshot, isOffline: false, hasAccounts: true, budget: RiveraBudgets.household)
            },
            named: "home-budget")
    }

    @Test func aBudgetRowSaysWhatCounts() {
        let notes = RiveraBudgets.transactions.transactions.map(BudgetTransactionsView.note)
        #expect(notes == ["Pending", "Dec 11, 2026", "Dec 9, 2026 · counts as $80.00 · chosen by hand"])
    }
}
