import DGDesign
import DGModels
import SwiftUI

// Budgets bound to the live model (spec M1.9 §7). The views they wrap take plain data.

/// Money › Budgets.
struct BudgetsScreen: View {
    let model: AppModel
    @State private var group: BudgetGroup?
    @State private var creating = false

    private var budgets: BudgetsModel { model.budgets }

    var body: some View {
        BudgetsListView(
            budgets: budgets.budgets, group: group, isLoading: !budgets.hasLoaded,
            isOffline: budgets.desk.isOffline, onGroup: { group = $0 }, onCreate: { creating = true },
            destination: { AnyView(BudgetDetailScreen(model: model, id: $0.id)) },
            archivedDestination: { AnyView(ArchivedBudgetsScreen(budgets: budgets)) }
        )
        .refreshable { await budgets.reload() }
        .task { await budgets.reload() }
        .sheet(isPresented: $creating) { BudgetEditorSheet(model: model, budget: nil) }
    }
}

struct ArchivedBudgetsScreen: View {
    let budgets: BudgetsModel
    @State private var archived: [Budget] = []
    @State private var isLoading = true
    @State private var message: String?

    var body: some View {
        ArchivedBudgetsView(budgets: archived, isLoading: isLoading, isBusy: budgets.isSaving, message: message) { b in
            Task {
                message = await budgets.update(b.id, BudgetSettings(archived: false))
                await load()
            }
        }
        .task { await load() }
    }

    private func load() async {
        archived = await budgets.archived()
        isLoading = false
    }
}

/// One budget in its current period, or in the earlier one that has `day`.
struct BudgetDetailScreen: View {
    let model: AppModel
    let id: UUID
    var day: Date?
    @State private var budget: Budget?
    @State private var past: [BudgetPeriod] = []
    @State private var message: String?
    @State private var editing = false
    @State private var renaming = false
    @State private var newName = ""
    @State private var archiving = false
    @State private var isLoading = true
    @Environment(\.dismiss) private var dismiss

    private var budgets: BudgetsModel { model.budgets }

    var body: some View {
        Group {
            if let budget {
                BudgetDetailView(
                    budget: budget, categories: model.ledger.categories, past: past, isCurrent: day == nil,
                    isOffline: budgets.desk.isOffline, isBusy: budgets.isSaving, message: message,
                    actions: actions(budget))
                    .toolbar {
                        if day == nil { Button("Edit") { editing = true } }
                    }
            } else if isLoading {
                ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity).background(DGColor.bg)
            } else {
                DGEmptyState(
                    symbol: "wifi.slash", title: "This needs a connection",
                    message: "Pull down to try again when you're online.")
                    .padding(DGSpace.l)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
                    .background(DGColor.bg)
            }
        }
        .refreshable { await load() }
        .task {
            if day == nil { budget = budget ?? budgets.savedBudget(id) }
            await load()
            if model.ledger.categories.isEmpty { await model.ledger.reloadCategories() }
        }
        .sheet(isPresented: $editing, onDismiss: { Task { await load() } }, content: {
            if let budget { BudgetEditorSheet(model: model, budget: budget) }
        })
        .alert("Rename the budget", isPresented: $renaming) {
            TextField("Name", text: $newName)
            Button("Save") { update(BudgetSettings(name: LedgerWords.trimmed(newName))) }
            Button("Cancel", role: .cancel) {}
        }
        .confirmationDialog("Archive this budget?", isPresented: $archiving, titleVisibility: .visible) {
            Button("Archive") {
                Task {
                    message = await budgets.update(id, BudgetSettings(archived: true))
                    if message == nil { dismiss() }
                }
            }
        } message: {
            Text("It stops, and its history is kept. You can bring it back from Archived budgets.")
        }
    }

    private func actions(_ budget: Budget) -> BudgetDetailActions {
        BudgetDetailActions(
            setOnHome: { update(BudgetSettings(onHome: $0)) },
            rename: {
                newName = budget.name
                renaming = true
            },
            archive: { archiving = true },
            transactions: { part in
                AnyView(
                    BudgetTransactionsScreen(
                        model: model, budget: budget, day: day, part: part, title: title(part, budget)))
            },
            review: { AnyView(ReviewScreen(model: model)) },
            past: { AnyView(BudgetDetailScreen(model: model, id: id, day: $0.start)) })
    }

    private func title(_ part: BudgetPart, _ budget: Budget) -> String {
        switch part {
        case .all: budget.name
        case .everythingElse: String(localized: "Everything else")
        case .line(let id):
            budget.period.lines.first { $0.id == id }.map { BudgetWords.name($0, model.ledger.categories) }
                ?? budget.name
        }
    }

    private func load() async {
        if let fresh = await budgets.budget(id, on: day) { budget = fresh }
        isLoading = false
        guard day == nil, let current = budget?.period.start else { return }
        past = await budgets.periods(id).filter { $0.start < current }
    }

    private func update(_ settings: BudgetSettings) {
        Task {
            message = await budgets.update(id, settings)
            await load()
        }
    }
}

struct BudgetTransactionsScreen: View {
    let model: AppModel
    let budget: Budget
    let day: Date?
    let part: BudgetPart
    let title: String
    @State private var page: BudgetTransactionPage?
    @State private var isLoading = true

    private var budgets: BudgetsModel { model.budgets }

    var body: some View {
        BudgetTransactionsView(
            title: title, page: page, accounts: model.connectivity.accountNames, isLoading: isLoading,
            isOffline: budgets.desk.isOffline,
            onLoadMore: {
                Task { if let page { self.page = await budgets.more(after: page, budget.id, on: day, part: part) } }
            },
            destination: { AnyView(LedgerDetailScreen(model: model, id: $0.id)) }
        )
        .refreshable { await load() }
        .task { await load() }
    }

    private func load() async {
        page = await budgets.transactions(budget.id, on: day, part: part) ?? page
        isLoading = false
    }
}

/// Make a budget (`budget` nil), or change the plan of one.
struct BudgetEditorSheet: View {
    let model: AppModel
    @State private var budget: Budget?
    @State private var form: BudgetForm
    @State private var suggestions: BudgetSuggestions?
    @State private var replacesLaterPlan = false
    @State private var message: String?
    @Environment(\.dismiss) private var dismiss

    init(model: AppModel, budget: Budget?) {
        self.model = model
        _budget = State(initialValue: budget)
        let currency = model.home.household?.baseCurrency ?? "CAD"
        let today = UpdateBalanceView.calendarDay(Date())
        _form = State(initialValue: budget.map { BudgetForm($0) } ?? BudgetForm(currency: currency, today: today))
    }

    private var budgets: BudgetsModel { model.budgets }

    var body: some View {
        NavigationStack {
            BudgetEditorView(
                form: $form, categories: model.ledger.categories,
                accounts: model.connectivity.accounts.filter { !$0.hidden }, suggestions: suggestions,
                replacesLaterPlan: replacesLaterPlan, isBusy: budgets.isSaving, message: message,
                onSave: { Task { await save() } }
            )
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
            }
        }
        .interactiveDismissDisabled(budgets.isSaving)
        .task {
            if model.ledger.categories.isEmpty { await model.ledger.reloadCategories() }
            suggestions = await budgets.suggestions()
            await lookAhead()
        }
    }

    /// Does the next period have another plan? Saving from now on would replace it.
    private func lookAhead() async {
        guard let budget, budget.kind != .event else { return }
        let next = BudgetForm.calendar.date(byAdding: .day, value: 1, to: budget.period.end)
        guard let next, let later = await budgets.budget(budget.id, on: next) else { return }
        replacesLaterPlan = BudgetForm(later).plan != BudgetForm(budget).plan
    }

    private func save() async {
        let outcome: BudgetsModel.SaveOutcome
        if let budget {
            guard let plan = form.plan else { return }
            outcome = await budgets.change(budget, plan, applies: form.applies)
        } else {
            guard let new = form.newBudget else { return }
            outcome = await budgets.create(new)
        }
        switch outcome {
        case .saved: dismiss()
        case .changedMeanwhile(let latest, let reason):
            if let latest {
                budget = latest
                form = BudgetForm(latest)
            }
            message = reason
        case .failed(let reason): message = reason
        }
    }
}

/// "Counts in" of a transaction's page.
struct CountsInSheet: View {
    let budgets: BudgetsModel
    let transaction: UUID
    let entry: CountsIn
    @State private var message: String?
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            CountsInView(
                entry: entry, today: UpdateBalanceView.calendarDay(Date()), isBusy: budgets.isSaving, message: message
            ) { choice in
                Task {
                    message = await budgets.choose(choice, transaction, in: entry.id)
                    if message == nil { dismiss() }
                }
            }
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
            }
        }
    }
}
