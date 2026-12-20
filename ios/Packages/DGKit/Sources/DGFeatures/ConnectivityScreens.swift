import DGDesign
import DGModels
import SwiftUI

// Screens bound to the live model. The views they wrap take plain data, so snapshot tests render
// those directly with Rivera data.

struct MoneyScreen: View {
    let model: AppModel

    var body: some View {
        NavigationStack {
            AccountsListView(
                accounts: model.connectivity.accounts, savedAt: model.connectivity.accountsSavedAt,
                isOffline: model.isOffline
            ) { account in
                AnyView(AccountDetailScreen(model: model, accountId: account.id))
            }
            .refreshable { await model.refresh() }
            .toolbar {
                Menu {
                    Button("Import a statement", systemImage: "square.and.arrow.down") { model.showImport() }
                } label: {
                    Image(systemName: "ellipsis.circle").accessibilityLabel(Text("More"))
                }
            }
        }
    }
}

struct AccountDetailScreen: View {
    let model: AppModel
    let accountId: UUID
    @State private var detail: AccountDetail?
    @State private var transactions: [BankTransaction] = []
    @State private var nextCursor: String?
    @State private var updatingBalance = false

    private var connectivity: ConnectivityModel { model.connectivity }

    var body: some View {
        Group {
            if let detail {
                AccountDetailView(
                    detail: detail, transactions: transactions, hasMore: nextCursor != nil,
                    onDecide: { txn, confirm in Task { await decide(txn, confirm: confirm) } },
                    onLoadMore: { Task { await loadMore() } },
                    onUpdateBalance: detail.takesManualBalance ? { updatingBalance = true } : nil,
                    onImport: detail.takesManualBalance ? { model.showImport(account: accountId) } : nil)
                    .sheet(isPresented: $updatingBalance) {
                        UpdateBalanceScreen(model: model, account: detail.account) {
                            Task {
                                await load()
                                await connectivity.reloadAccounts()
                            }
                        }
                    }
            } else {
                ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity).background(DGColor.bg)
            }
        }
        .refreshable { await load() }
        .task {
            detail = connectivity.savedAccount(accountId)
            if let saved = connectivity.savedTransactions(accountId) {
                transactions = saved.transactions
                nextCursor = saved.nextCursor
            }
            await load()
        }
    }

    private func load() async {
        if let fresh = await connectivity.account(accountId) { detail = fresh }
        if let page = await connectivity.transactions(accountId) {
            transactions = page.transactions
            nextCursor = page.nextCursor
        }
    }

    private func loadMore() async {
        guard let cursor = nextCursor, let page = await connectivity.transactions(accountId, before: cursor) else {
            return
        }
        transactions += page.transactions
        nextCursor = page.nextCursor
    }

    private func decide(_ txn: BankTransaction, confirm: Bool) async {
        if await connectivity.decideDuplicate(txn, confirm: confirm) { await load() }
    }
}

struct HealthCenterScreen: View {
    let model: AppModel

    var body: some View {
        HealthCenterView(health: model.connectivity.health, isOffline: model.isOffline) { connection in
            AnyView(ConnectionDetailScreen(model: model, connectionId: connection.id))
        }
        .refreshable { await model.refresh() }
        .task { await model.connectivity.reloadHealth() }
    }
}

struct ConnectionDetailScreen: View {
    let model: AppModel
    let connectionId: UUID
    @State private var detail: ConnectionDetail?

    private var connectivity: ConnectivityModel { model.connectivity }

    var body: some View {
        Group {
            if let detail {
                ConnectionDetailView(
                    detail: detail, notice: connectivity.notice,
                    onSyncNow: { Task { await act { await connectivity.syncNow(connectionId) } } },
                    onRepair: { Task { await act { await repair() } } })
            } else {
                ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity).background(DGColor.bg)
            }
        }
        .refreshable { await load() }
        .task {
            connectivity.notice = nil
            detail = connectivity.savedConnection(connectionId)
            await load()
        }
    }

    private func load() async {
        if let fresh = await connectivity.connection(connectionId) { detail = fresh }
    }

    /// FR-323: when the bank can't sync, the repair is importing a statement for its accounts.
    private func repair() async {
        let action = await connectivity.repair(connectionId)
        if action?.kind == .importFallback {
            model.showImport(account: detail?.connection.accountIds.first)
        }
    }

    private func act(_ action: () async -> Void) async {
        await action()
        await load()
    }
}
