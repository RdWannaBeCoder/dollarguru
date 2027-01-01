import DGDesign
import DGModels
import SwiftUI

// Add a transaction by hand (M1.2's entry, spec M1.8 §7).

/// What is typed so far. The currency is always the account's.
struct NewTransactionForm: Equatable {
    var accountId: UUID?
    var isOut = true
    var amount = ""
    var day: Date
    var merchant = ""
    var categoryId: UUID?
    var splits: [SplitDraft] = []
    var note = ""

    /// The typed size with the sign of "out" or "in"; nil until it can be read.
    func signedAmount(in accounts: [AccountSummary]) -> Money? {
        guard let account = accounts.first(where: { $0.id == accountId }),
            let typed = ImportModel.parseAmount(amount, currency: account.currency), typed.minorUnits > 0
        else { return nil }
        return isOut ? Money(minorUnits: -typed.minorUnits, currency: typed.currency, scale: typed.scale) : typed
    }

    func transaction(in accounts: [AccountSummary]) -> NewTransaction? {
        guard let account = accounts.first(where: { $0.id == accountId }), let amount = signedAmount(in: accounts),
            !LedgerWords.trimmed(merchant).isEmpty
        else { return nil }
        return NewTransaction(
            account: account, day: UpdateBalanceView.calendarDay(day), amount: amount,
            merchant: String(LedgerWords.trimmed(merchant).prefix(200)), categoryId: categoryId, splits: splits,
            note: String(note.prefix(2000)))
    }
}

struct AddTransactionView: View {
    @Binding var form: NewTransactionForm
    let accounts: [AccountSummary]
    let categories: [LedgerCategory]
    var suggestions: [Merchant] = []
    var isBusy = false
    var message: String?
    /// Nothing can be dated after this.
    var today = Date()
    var onPickMerchant: (Merchant) -> Void = { _ in }
    var onSplit: (Money) -> Void = { _ in }
    var onSave: (NewTransaction) -> Void = { _ in }

    var body: some View {
        Form {
            Section {
                Picker("Account", selection: $form.accountId) {
                    Text("Choose").tag(UUID?.none)
                    ForEach(accounts) { Text($0.displayName).tag(UUID?.some($0.id)) }
                }
                Picker("Money", selection: $form.isOut) {
                    Text("Money out").tag(true)
                    Text("Money in").tag(false)
                }
                .pickerStyle(.segmented)
                HStack {
                    TextField("Amount", text: $form.amount).keyboardType(.decimalPad).font(.dgFigureSmall)
                    Text(currency).foregroundStyle(DGColor.muted)
                }
                DatePicker("Date", selection: $form.day, in: ...today, displayedComponents: .date)
            }
            Section {
                TextField("Shop or person", text: $form.merchant).autocorrectionDisabled()
                ForEach(suggestions) { merchant in
                    Button {
                        onPickMerchant(merchant)
                    } label: {
                        HStack {
                            Text(merchant.name).foregroundStyle(DGColor.accent)
                            Spacer()
                            if merchant.count > 0 {
                                Text(LedgerWords.times(merchant.count)).font(.caption).foregroundStyle(DGColor.muted)
                            }
                        }
                    }
                }
            }
            category
            Section {
                TextField("Note (optional)", text: $form.note, axis: .vertical).lineLimit(1...5)
            }
            if let message {
                Section { Text(message).font(.footnote).foregroundStyle(DGColor.negative) }
            }
            Section {
                Button("Save") { if let new = form.transaction(in: accounts) { onSave(new) } }
                    .disabled(form.transaction(in: accounts) == nil || isBusy)
            } footer: {
                Text("If the bank sends the same one later, you'll be asked whether it's a duplicate.")
            }
        }
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle("Add a transaction")
        // A split adds up to one amount, so another amount starts it over.
        .onChange(of: form.signedAmount(in: accounts)) { form.splits = [] }
    }

    private var category: some View {
        Section {
            if form.splits.isEmpty {
                NavigationLink {
                    CategoryPickerView(categories: categories, selected: form.categoryId, goesBack: true) {
                        form.categoryId = $0.id
                    }
                } label: {
                    LabeledContent("Category", value: categoryName)
                }
            } else {
                LabeledContent("Category", value: String(localized: "Split in \(form.splits.count)"))
                Button("Use one category instead") { form.splits = [] }
            }
            Button(form.splits.isEmpty ? "Split over categories" : "Change the split") {
                if let total = form.signedAmount(in: accounts) { onSplit(total) }
            }
            .disabled(form.signedAmount(in: accounts) == nil)
        } footer: {
            if form.categoryId == nil, form.splits.isEmpty {
                Text("Without one, DollarGuru looks for a category itself.")
            }
        }
    }

    private var categoryName: String {
        categories.first { $0.id == form.categoryId }?.name ?? String(localized: "Choose")
    }

    private var currency: String { accounts.first { $0.id == form.accountId }?.currency ?? "" }
}

struct AddTransactionSheet: View {
    let model: AppModel
    @Environment(\.dismiss) private var dismiss
    @State private var form: NewTransactionForm
    @State private var suggestions: [Merchant] = []
    /// The name that was picked from the list, which needs no more suggestions.
    @State private var picked: String?
    @State private var splitting = false
    @State private var splitForm: SplitForm?
    @State private var message: String?

    init(model: AppModel) {
        self.model = model
        let first = model.connectivity.accounts.first { !$0.hidden }
        _form = State(initialValue: NewTransactionForm(accountId: first?.id, day: Date()))
    }

    private var ledger: LedgerModel { model.ledger }

    var body: some View {
        NavigationStack {
            AddTransactionView(
                form: $form, accounts: model.connectivity.accounts.filter { !$0.hidden },
                categories: ledger.categories, suggestions: suggestions, isBusy: ledger.isSaving, message: message,
                onPickMerchant: pick,
                onSplit: { total in
                    splitForm = SplitForm(total: total, splits: form.splits, first: form.categoryId)
                    splitting = true
                },
                onSave: { new in Task { await save(new) } }
            )
            .navigationDestination(isPresented: $splitting) {
                if let binding = Binding($splitForm) {
                    SplitEditorView(form: binding, categories: ledger.categories) { drafts in
                        form.splits = drafts
                        splitting = false
                    }
                }
            }
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
            }
        }
        .interactiveDismissDisabled(ledger.isSaving)
        .task(id: form.merchant) {
            guard form.merchant != picked else {
                suggestions = []
                return
            }
            try? await Task.sleep(for: .milliseconds(250))
            guard !Task.isCancelled else { return }
            let found = await ledger.merchants(matching: form.merchant)
            if !Task.isCancelled { suggestions = found }
        }
        .task { if ledger.categories.isEmpty { await ledger.reloadCategories() } }
    }

    private func pick(_ merchant: Merchant) {
        picked = merchant.name
        form.merchant = merchant.name
        suggestions = []
        if form.categoryId == nil, form.splits.isEmpty { form.categoryId = merchant.categoryId }
    }

    private func save(_ new: NewTransaction) async {
        message = await ledger.add(new)
        guard message == nil else { return }
        dismiss()
        await model.connectivity.reload()
    }
}
