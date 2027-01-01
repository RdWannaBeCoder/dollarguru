import DGModels
import SwiftUI
import Testing

@testable import DGFeatures

/// The M1.8 screens (spec §7) with Rivera data: transactions, review, rules and their sheets.
extension ScreenSnapshotTests {
    @Test func transactions() {
        let list = LedgerListView(
            transactions: RiveraLedger.page.transactions, accounts: RiveraLedger.accountNames, hasMore: true,
            reviewCount: 5)
        assertScreens(
            NavigationStack {
                list.safeAreaInset(edge: .top, spacing: 0) { MoneySectionPicker(section: .constant(.transactions)) }
            },
            named: "transactions")
        assertScreens(
            NavigationStack {
                LedgerListView(
                    transactions: [], accounts: [:], filter: .review, isSearching: true, isOffline: true)
            },
            named: "transactions-none-offline")
    }

    @Test func transactionDetail() {
        let names = RiveraLedger.accountNames
        assertScreens(
            NavigationStack { LedgerDetailView(detail: RiveraLedger.lakeviewDetail, accounts: names) },
            named: "transaction-detail")
        assertScreens(
            NavigationStack { LedgerDetailView(detail: RiveraLedger.bistroDetail, accounts: names) },
            named: "transaction-split")
        assertScreens(
            NavigationStack {
                LedgerDetailView(
                    detail: RiveraLedger.transferDetail, accounts: names,
                    message: "This changed in the meantime. Here is the latest; please try again.")
            },
            named: "transaction-transfer")
        assertScreens(
            NavigationStack { LedgerHistoryView(versions: RiveraLedger.history) }, named: "transaction-history")
    }

    @Test func changeCategory() {
        assertScreens(
            NavigationStack {
                CategoryPickerView(categories: RiveraLedger.categories, selected: RiveraLedger.groceries.id)
            },
            named: "category-picker")
        assertScreens(
            NavigationStack {
                CategoryFollowUpView(merchant: "Lakeview Grocer", category: "Groceries", similarCount: 12)
            },
            named: "category-follow-up")
    }

    @Test func transactionSheets() {
        let parts = RiveraLedger.bistroDetail.splits.map {
            SplitDraft(categoryId: $0.category.id, amount: $0.amount, memo: $0.memo)
        }
        assertScreens(
            NavigationStack {
                SplitEditorView(
                    form: .constant(SplitForm(total: RiveraLedger.bistro.amount, splits: parts)),
                    categories: RiveraLedger.categories)
            },
            named: "split-editor")
        assertScreens(
            NavigationStack { NoteEditorView(note: RiveraLedger.bistro.note, tags: ["shared", "family"]) },
            named: "note-editor")
        assertScreens(
            NavigationStack {
                TransferPartnerView(
                    transaction: RiveraLedger.transferOut, partners: [RiveraLedger.transferIn],
                    accounts: RiveraLedger.accountNames, text: .constant(""))
            },
            named: "transfer-partner")
    }

    @Test func review() {
        func screen(_ cards: [ReviewCard]) -> some View {
            NavigationStack {
                ReviewView(
                    cards: cards, transactionCount: RiveraLedger.queue.transactionCount,
                    categories: RiveraLedger.categories, accounts: RiveraLedger.accountNames)
            }
        }
        assertScreens(screen(RiveraLedger.queue.cards), named: "review-transfer")
        assertScreens(screen([RiveraLedger.suggestion, RiveraLedger.unknown]), named: "review-suggestion")
        assertScreens(screen([RiveraLedger.unknown]), named: "review-uncategorized")
        assertScreens(screen([]), named: "review-empty")
    }

    @Test func rules() {
        assertScreens(
            NavigationStack {
                RulesListView(
                    proposals: [RiveraLedger.gymRule], rules: [RiveraLedger.lunchRule, RiveraLedger.potteryRule])
            },
            named: "rules")
        assertScreens(
            NavigationStack {
                RuleEditorView(
                    form: .constant(RuleForm(RiveraLedger.lunchRule)), categories: RiveraLedger.categories,
                    accounts: RiveraConnectivity.accounts, preview: RiveraLedger.preview)
            },
            named: "rule-editor")
    }

    @Test func ledgerSettings() {
        assertScreens(
            NavigationStack { CategoriesView(categories: RiveraLedger.categories) }, named: "categories")
        assertScreens(
            NavigationStack { NewCategoryView(parents: NewCategoryView.parents(RiveraLedger.categories)) },
            named: "category-new")
        assertScreens(
            NavigationStack { ActivityView(entries: RiveraLedger.activity.entries) }, named: "activity")
        assertScreens(
            NavigationStack {
                ClaudeSuggestionsView(state: RiveraLedger.claude, accounts: RiveraConnectivity.accounts)
            },
            named: "claude-suggestions")
    }

    @Test func addTransaction() {
        var form = NewTransactionForm(accountId: RiveraLedger.visa, day: RiveraLedger.day(11))
        form.amount = "54.00"
        form.merchant = "Fit"
        assertScreens(
            NavigationStack {
                AddTransactionView(
                    form: .constant(form), accounts: RiveraConnectivity.accounts, categories: RiveraLedger.categories,
                    suggestions: [
                        Merchant(
                            id: "sys:fixture_fithub", name: "FitHub Gym", count: 2,
                            categoryId: RiveraLedger.fitness.id),
                    ],
                    today: Self.dec11)
            },
            named: "add-transaction")
    }

    @Test func notice() {
        assertScreens(
            LedgerNoticeBar(
                notice: LedgerNotice(text: "Changed 12 transactions.", editId: RiveraLedger.id(950))),
            named: "ledger-notice")
    }
}
