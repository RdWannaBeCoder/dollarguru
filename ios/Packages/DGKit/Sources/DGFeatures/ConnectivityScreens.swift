import DGDesign
import DGModels
import SwiftUI

// Screens bound to the live model. The views they wrap take plain data, so snapshot tests render
// those directly with Rivera data.

struct MoneyScreen: View {
    let model: AppModel
    @State private var section = MoneySection.accounts
    @State private var adding = false
    @State private var planning = false

    var body: some View {
        NavigationStack {
            Group {
                switch section {
                case .accounts:
                    AccountsListView(
                        accounts: model.connectivity.accounts, savedAt: model.connectivity.accountsSavedAt,
                        isOffline: model.isOffline
                    ) { account in
                        AnyView(AccountDetailScreen(model: model, accountId: account.id))
                    }
                    .refreshable { await model.refresh() }
                case .transactions:
                    LedgerScreen(model: model)
                case .budgets:
                    BudgetsScreen(model: model)
                }
            }
            .moneySections($section)
            .toolbar {
                Menu {
                    Button("Connect a bank", systemImage: "building.columns") { model.showConnect() }
                    Button("Import a statement", systemImage: "square.and.arrow.down") { model.showImport() }
                    Button("Add a transaction", systemImage: "plus") { adding = true }
                        .disabled(model.connectivity.accounts.allSatisfy(\.hidden))
                    Button("Make a budget", systemImage: "chart.bar") { planning = true }
                } label: {
                    Image(systemName: "ellipsis.circle").accessibilityLabel(Text("More"))
                }
            }
            .sheet(isPresented: $adding) { AddTransactionSheet(model: model) }
            .sheet(isPresented: $planning) { BudgetEditorSheet(model: model, budget: nil) }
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
    @State private var editingType = false
    @State private var renaming = false
    @State private var newName = ""
    @State private var saveFailed = false
    @State private var saveProblem = ""

    private var connectivity: ConnectivityModel { model.connectivity }

    var body: some View {
        Group {
            if let detail {
                AccountDetailView(
                    detail: detail, transactions: transactions, hasMore: nextCursor != nil,
                    onDecide: { txn, confirm in Task { await decide(txn, confirm: confirm) } },
                    onLoadMore: { Task { await loadMore() } },
                    onUpdateBalance: detail.takesManualBalance ? { updatingBalance = true } : nil,
                    onImport: detail.takesManualBalance ? { model.showImport(account: accountId) } : nil,
                    onEditType: { editingType = true },
                    onConfirmType: { Task { await confirmType() } })
                    .toolbar {
                        Button("Rename") {
                            newName = detail.account.displayName
                            renaming = true
                        }
                    }
                    .alert("Rename account", isPresented: $renaming) {
                        TextField("Name", text: $newName)
                        Button("Save") { Task { await rename() } }
                        Button("Cancel", role: .cancel) {}
                    } message: {
                        Text("Leave it empty to go back to “\(detail.account.name)”.")
                    }
                    .alert("Couldn't save the change", isPresented: $saveFailed) {
                        Button("OK", role: .cancel) {}
                    } message: {
                        Text(saveProblem)
                    }
                    .sheet(isPresented: $editingType) {
                        AccountTypeScreen(model: model, account: detail.account) { Task { await load() } }
                    }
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

    private func rename() async {
        if let problem = await connectivity.rename(accountId, to: newName) {
            saveProblem = problem
            saveFailed = true
        } else {
            await load()
        }
    }

    private func confirmType() async {
        if let problem = await connectivity.confirmType(accountId) {
            saveProblem = problem
            saveFailed = true
        }
        await load()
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
        .toolbar {
            Button { model.showConnect() } label: {
                Image(systemName: "plus").accessibilityLabel(Text("Connect a bank"))
            }
        }
    }
}

struct ConnectionDetailScreen: View {
    let model: AppModel
    let connectionId: UUID
    @State private var detail: ConnectionDetail?
    @State private var alternatives: [AlternativeRoute] = []
    @State private var confirmDisconnect = false

    private var connectivity: ConnectivityModel { model.connectivity }

    var body: some View {
        Group {
            if let detail {
                ConnectionDetailView(
                    detail: detail, notice: connectivity.notice,
                    accounts: connectivity.accounts.filter { detail.connection.accountIds.contains($0.id) },
                    accountDestination: { account in
                        AnyView(AccountDetailScreen(model: model, accountId: account.id))
                    },
                    alternatives: alternatives,
                    onSyncNow: { Task { await act { await connectivity.syncNow(connectionId) } } },
                    onRepair: { Task { await act { await repair() } } },
                    onRoute: { route in follow(route) },
                    onDisconnect: { confirmDisconnect = true })
                    .confirmationDialog(
                        "Disconnect \(detail.connection.title)?", isPresented: $confirmDisconnect,
                        titleVisibility: .visible
                    ) {
                        Button("Disconnect", role: .destructive) { Task { await act { await disconnect() } } }
                    } message: {
                        Text(Self.disconnectMessage(detail.connection))
                    }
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
        alternatives = await model.linking.alternatives(for: connectionId)
    }

    /// FR-321/FR-323: sign in again through Plaid Link (update mode), or import a statement for the
    /// connection's accounts when the bank can't sync.
    private func repair() async {
        let action = await connectivity.repair(connectionId)
        switch action?.kind {
        case .importFallback?: model.showImport(account: detail?.connection.accountIds.first)
        case .relink?: model.showConnect(mode: .update, connection: connectionId)
        default: break
        }
    }

    private func follow(_ route: AlternativeRoute) {
        switch route.action {
        case .importStatement: model.showImport(account: detail?.connection.accountIds.first)
        case .connectPlaid: model.showConnect()
        }
    }

    private func disconnect() async {
        if await model.linking.disconnect(connectionId) {
            connectivity.notice = String(localized: "Disconnected. Your history is kept.")
        } else {
            connectivity.notice = String(localized: "Couldn't disconnect. Check your connection and try again.")
        }
        await connectivity.reload()
    }

    static func disconnectMessage(_ connection: ConnectionSummary) -> String {
        let base = String(localized: "Syncing stops. Your accounts and their history stay in DollarGuru.")
        guard connection.adapter == "plaid" else { return base }
        return base + " " + String(
            localized: "The bank's free Plaid connection isn't given back, so connecting it again uses another one.")
    }

    private func act(_ action: () async -> Void) async {
        await action()
        await load()
    }
}
