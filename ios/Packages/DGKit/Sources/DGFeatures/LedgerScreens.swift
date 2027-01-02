import DGDesign
import DGModels
import SwiftUI

// Transactions and Review bound to the live models (spec M1.8 §7). The views they wrap take plain
// data, so snapshot tests render those directly.

extension ConnectivityModel {
    /// Names for the accounts that transactions refer to by id.
    var accountNames: [UUID: String] {
        Dictionary(accounts.map { ($0.id, $0.displayName) }, uniquingKeysWith: { first, _ in first })
    }
}

/// Money › Transactions.
struct LedgerScreen: View {
    let model: AppModel
    @State private var text = ""
    @State private var filter = LedgerQuery.View.all

    private var ledger: LedgerModel { model.ledger }
    private var wanted: LedgerQuery { LedgerQuery(view: filter, text: text) }

    var body: some View {
        LedgerListView(
            transactions: ledger.transactions, accounts: model.connectivity.accountNames, filter: filter,
            isSearching: !wanted.words.isEmpty, isLoading: ledger.isLoading, isOffline: ledger.desk.isOffline,
            hasMore: ledger.nextCursor != nil, reviewCount: ledger.review.transactionCount,
            onFilter: { filter = $0 },
            onLoadMore: { Task { await ledger.loadMore() } },
            destination: { AnyView(LedgerDetailScreen(model: model, id: $0.id)) },
            reviewDestination: { AnyView(ReviewScreen(model: model)) }
        )
        .searchable(text: $text, prompt: "Shop, note, tag or amount")
        .refreshable { await ledger.refreshLists() }
        .ledgerNotice(ledger)
        .task(id: wanted) {
            // Wait for a pause in the typing before asking the server.
            if !wanted.words.isEmpty { try? await Task.sleep(for: .milliseconds(300)) }
            guard !Task.isCancelled else { return }
            await ledger.load(wanted)
        }
        .task {
            await ledger.reloadCategories()
            await ledger.review.reload()
        }
    }
}

struct LedgerDetailScreen: View {
    let model: AppModel
    let id: UUID
    @State private var detail: LedgerDetail?
    @State private var budgets: [CountsIn] = []
    @State private var changing: CountsIn?
    @State private var message: String?
    @State private var sheet: Sheet?

    private enum Sheet: String, Identifiable {
        case category, split, note, transfer
        var id: String { rawValue }
    }

    private var ledger: LedgerModel { model.ledger }

    var body: some View {
        Group {
            if let detail {
                LedgerDetailView(
                    detail: detail, accounts: model.connectivity.accountNames, budgets: budgets,
                    isOffline: ledger.desk.isOffline, isBusy: ledger.isSaving, message: message,
                    actions: actions(detail),
                    history: { AnyView(LedgerHistoryScreen(ledger: ledger, id: id)) })
            } else {
                ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity).background(DGColor.bg)
            }
        }
        .refreshable { await load() }
        .ledgerNotice(ledger, onUndone: load)
        .task {
            detail = detail ?? ledger.savedDetail(id)
            await load()
        }
        .sheet(item: $sheet, onDismiss: { Task { await load() } }, content: content)
        .sheet(item: $changing, onDismiss: { Task { await load() } }, content: { entry in
            CountsInSheet(budgets: model.budgets, transaction: id, entry: entry)
        })
    }

    @ViewBuilder private func content(_ sheet: Sheet) -> some View {
        if let detail {
            switch sheet {
            case .category: ChangeCategorySheet(model: model, transaction: detail.transaction)
            case .split: SplitSheet(ledger: ledger, detail: detail)
            case .note: NoteSheet(ledger: ledger, transaction: detail.transaction)
            case .transfer: TransferPartnerSheet(model: model, transaction: detail.transaction)
            }
        }
    }

    private func actions(_ detail: LedgerDetail) -> LedgerDetailActions {
        LedgerDetailActions(
            changeCategory: { sheet = .category },
            split: { sheet = .split },
            editNote: { sheet = .note },
            setExcluded: { excluded in
                Task { apply(await ledger.edit(detail.transaction, LedgerChange(excluded: excluded))) }
            },
            linkTransfer: { sheet = .transfer },
            decideTransfer: { transfer, isTransfer in
                Task {
                    message = await ledger.decideTransfer(transfer, isTransfer: isTransfer)
                    await load()
                }
            },
            changeBudget: { changing = $0 })
    }

    private func load() async {
        if let fresh = await ledger.detail(id) { detail = fresh }
        budgets = await model.budgets.countsIn(id) ?? budgets
    }

    private func apply(_ outcome: LedgerModel.EditOutcome) {
        switch outcome {
        case .saved(let fresh):
            detail = fresh
            message = nil
            Task { budgets = await model.budgets.countsIn(id) ?? budgets }
        case .changedMeanwhile(let latest, let reason):
            detail = latest ?? detail
            message = reason
        case .failed(let reason):
            message = reason
        }
    }
}

struct LedgerHistoryScreen: View {
    let ledger: LedgerModel
    let id: UUID
    @State private var versions: [LedgerVersion] = []
    @State private var isLoading = true

    var body: some View {
        LedgerHistoryView(versions: versions, isLoading: isLoading)
            .task {
                versions = await ledger.history(id)
                isLoading = false
            }
    }
}

// MARK: review

struct ReviewScreen: View {
    let model: AppModel
    @State private var changing: Changing?

    private struct Changing: Identifiable {
        let card: ReviewCard
        let always: Bool
        var id: String { card.id }
    }

    private var ledger: LedgerModel { model.ledger }
    private var review: ReviewModel { model.ledger.review }

    var body: some View {
        ReviewView(
            cards: review.cards, transactionCount: review.transactionCount, categories: ledger.categories,
            accounts: model.connectivity.accountNames, isLoading: !review.hasLoaded, isBusy: review.isSaving,
            isOffline: ledger.desk.isOffline, message: review.problem,
            actions: ReviewActions(
                accept: { card, always in
                    guard let category = card.categoryId else { return }
                    Task { await review.decide(card, category: category, always: always) }
                },
                change: { card, always in changing = Changing(card: card, always: always) },
                later: { card in review.later(card) },
                confirm: { candidate, card in Task { await review.confirm(candidate, on: card) } },
                notTransfer: { card in Task { await review.notTransfer(card) } })
        )
        .refreshable { await review.reload() }
        .ledgerNotice(ledger)
        .task {
            await review.reload()
            if ledger.categories.isEmpty { await ledger.reloadCategories() }
        }
        .onDisappear { Task { await ledger.reload() } }
        .sheet(item: $changing) { item in
            NavigationStack {
                CategoryPickerView(categories: ledger.categories, selected: item.card.categoryId) { category in
                    changing = nil
                    Task { await review.decide(item.card, category: category.id, always: item.always) }
                }
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("Cancel") { changing = nil }
                    }
                }
            }
        }
    }
}

// MARK: what was just done

private struct LedgerNoticeModifier: ViewModifier {
    let ledger: LedgerModel
    let onUndone: @MainActor () async -> Void

    func body(content: Content) -> some View {
        content.safeAreaInset(edge: .bottom) {
            if let notice = ledger.desk.notice {
                LedgerNoticeBar(
                    notice: notice,
                    onUndo: { edit in
                        Task {
                            await ledger.undo(edit)
                            await onUndone()
                        }
                    },
                    onClose: { ledger.desk.notice = nil }
                )
                .task(id: notice) {
                    // Undo stays available in Settings › Activity.
                    try? await Task.sleep(for: .seconds(10))
                    if !Task.isCancelled { ledger.desk.notice = nil }
                }
            }
        }
    }
}

extension View {
    /// Show what was just done, with Undo, at the bottom of a transactions screen.
    func ledgerNotice(_ ledger: LedgerModel, onUndone: @escaping @MainActor () async -> Void = {}) -> some View {
        modifier(LedgerNoticeModifier(ledger: ledger, onUndone: onUndone))
    }
}
