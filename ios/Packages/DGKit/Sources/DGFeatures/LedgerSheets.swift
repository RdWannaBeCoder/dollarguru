import DGDesign
import DGModels
import SwiftUI

// The sheets of a transaction's page, bound to the live model (spec M1.8 §7).

/// Choose a category, then "Apply to N similar?" and "Always do this?".
struct ChangeCategorySheet: View {
    let model: AppModel
    @State var transaction: LedgerTransaction
    @State private var chosen: (category: LedgerCategory, similar: Int)?
    @State private var message: String?
    @Environment(\.dismiss) private var dismiss

    private var ledger: LedgerModel { model.ledger }

    var body: some View {
        NavigationStack {
            Group {
                if let chosen {
                    CategoryFollowUpView(
                        merchant: transaction.title, category: chosen.category.name, similarCount: chosen.similar,
                        isBusy: ledger.isSaving, message: message
                    ) { similar, always in
                        Task { await finish(chosen.category, similar: similar, always: always) }
                    }
                } else {
                    CategoryPickerView(
                        categories: ledger.categories, selected: transaction.category?.id, isBusy: ledger.isSaving,
                        message: message
                    ) { category in
                        Task { await choose(category) }
                    }
                }
            }
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(chosen == nil ? "Cancel" : "Close") { dismiss() }
                }
            }
        }
        .task { if ledger.categories.isEmpty { await ledger.reloadCategories() } }
    }

    private func choose(_ category: LedgerCategory) async {
        switch await ledger.edit(transaction, LedgerChange(categoryId: category.id)) {
        case .saved(let fresh):
            message = nil
            transaction = fresh.transaction
            if fresh.transaction.merchantKey == nil {
                dismiss()
            } else {
                chosen = (category, fresh.similarCount)
            }
            await ledger.review.reload()
        case .changedMeanwhile(let latest, let reason):
            transaction = latest?.transaction ?? transaction
            message = reason
        case .failed(let reason):
            message = reason
        }
    }

    private func finish(_ category: LedgerCategory, similar: Bool, always: Bool) async {
        message = await ledger.followUp(transaction, category: category.id, similar: similar, always: always)
        if message == nil { dismiss() }
    }
}

struct SplitSheet: View {
    let ledger: LedgerModel
    @State private var transaction: LedgerTransaction
    @State private var form: SplitForm
    @State private var message: String?
    @Environment(\.dismiss) private var dismiss

    init(ledger: LedgerModel, detail: LedgerDetail) {
        self.ledger = ledger
        _transaction = State(initialValue: detail.transaction)
        let now = detail.splits.map { SplitDraft(categoryId: $0.category.id, amount: $0.amount, memo: $0.memo) }
        _form = State(
            initialValue: SplitForm(
                total: detail.transaction.amount, splits: now, first: detail.transaction.category?.id))
    }

    var body: some View {
        NavigationStack {
            SplitEditorView(
                form: $form, categories: ledger.categories, isBusy: ledger.isSaving, message: message
            ) { drafts in
                Task { await save(drafts) }
            }
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
            }
        }
        .task { if ledger.categories.isEmpty { await ledger.reloadCategories() } }
    }

    private func save(_ drafts: [SplitDraft]) async {
        switch await ledger.edit(transaction, LedgerChange(splits: drafts)) {
        case .saved:
            dismiss()
        case .changedMeanwhile(let latest, let reason):
            transaction = latest?.transaction ?? transaction
            message = reason
        case .failed(let reason):
            message = reason
        }
    }
}

struct NoteSheet: View {
    let ledger: LedgerModel
    @State var transaction: LedgerTransaction
    @State private var message: String?
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            NoteEditorView(
                note: transaction.note, tags: transaction.tags, isBusy: ledger.isSaving, message: message
            ) { note, tags in
                Task { await save(note, tags) }
            }
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
            }
        }
    }

    private func save(_ note: String, _ tags: [String]) async {
        switch await ledger.edit(transaction, LedgerChange(tags: tags, note: note)) {
        case .saved:
            dismiss()
        case .changedMeanwhile(let latest, let reason):
            transaction = latest?.transaction ?? transaction
            message = reason
        case .failed(let reason):
            message = reason
        }
    }
}

struct TransferPartnerSheet: View {
    let model: AppModel
    let transaction: LedgerTransaction
    @State private var partners: [LedgerTransaction] = []
    @State private var text = ""
    @State private var isLoading = true
    @State private var message: String?
    @Environment(\.dismiss) private var dismiss

    private var ledger: LedgerModel { model.ledger }

    var body: some View {
        NavigationStack {
            TransferPartnerView(
                transaction: transaction, partners: partners, accounts: model.connectivity.accountNames, text: $text,
                isLoading: isLoading, isBusy: ledger.isSaving, message: message
            ) { partner in
                Task {
                    message = await ledger.link(transaction, with: partner)
                    if message == nil { dismiss() }
                }
            }
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
            }
        }
        .task(id: text) {
            if !text.isEmpty { try? await Task.sleep(for: .milliseconds(300)) }
            guard !Task.isCancelled else { return }
            isLoading = true
            let found = await ledger.partners(for: transaction, matching: text)
            guard !Task.isCancelled else { return }
            partners = found
            isLoading = false
        }
    }
}
