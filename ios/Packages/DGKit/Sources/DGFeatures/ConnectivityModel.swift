import DGModels
import DGStore
import Foundation
import Observation

/// Accounts, transactions and the Connection Health Center (spec M1.1 §7). Every screen first
/// shows the last saved answer (offline, NFR-023), then the server's fresh one. The server
/// computes statuses and the balance at risk; this model never does arithmetic on money.
@MainActor
@Observable
public final class ConnectivityModel {
    public private(set) var accounts: [AccountSummary] = []
    public private(set) var accountsSavedAt: Date?
    public private(set) var health: HealthCenter?
    /// One plain-words message for the last action ("Syncing now", "Try again in a few minutes").
    public var notice: String?

    private let api: any ConnectivityAPI
    private let store: CacheStore
    private let now: @Sendable () -> Date
    /// Set by AppModel: a 401 that a token refresh could not fix ends the session.
    var onSignedOut: (@MainActor () -> Void)?

    public init(api: any ConnectivityAPI, store: CacheStore, now: @escaping @Sendable () -> Date = Date.init) {
        self.api = api
        self.store = store
        self.now = now
    }

    typealias Key = CacheStore.ReadModelKey

    func loadSaved() {
        if let saved = try? store.load([AccountSummary].self, key: Key.accounts) {
            accounts = saved.value
            accountsSavedAt = saved.savedAt
        }
        health = (try? store.load(HealthCenter.self, key: Key.healthCenter))?.value ?? health
    }

    func clear() {
        accounts = []
        accountsSavedAt = nil
        health = nil
        notice = nil
    }

    // MARK: lists

    /// App open, unlock and pull-to-refresh: ask the server to sync what is due, then reload.
    public func refreshAll() async {
        do {
            try await api.refreshAll(idempotencyKey: UUID().uuidString)
        } catch ConnectivityError.signedOut {
            onSignedOut?()
            return
        } catch {
            // 429 (refreshed a moment ago), 403 (a child's view) or offline: just reload.
        }
        await reload()
    }

    public func reload() async {
        async let accountsDone: Void = reloadAccounts()
        async let healthDone: Void = reloadHealth()
        _ = await (accountsDone, healthDone)
    }

    func reloadAccounts() async {
        guard let fresh = await call({ api in try await api.accounts() }) else { return }
        accounts = fresh
        accountsSavedAt = now()
        try? store.save(fresh, as: Key.accounts, at: now())
    }

    func reloadHealth() async {
        guard let fresh = await call({ api in try await api.healthCenter() }) else { return }
        health = fresh
        try? store.save(fresh, as: Key.healthCenter, at: now())
    }

    // MARK: details

    public func savedAccount(_ id: UUID) -> AccountDetail? {
        (try? store.load(AccountDetail.self, key: Key.account(id)))?.value
    }

    public func savedTransactions(_ id: UUID) -> TransactionPage? {
        (try? store.load(TransactionPage.self, key: Key.transactions(id)))?.value
    }

    public func account(_ id: UUID) async -> AccountDetail? {
        guard let fresh = await call({ api in try await api.account(id) }) else { return nil }
        try? store.save(fresh, as: Key.account(id), at: now())
        return fresh
    }

    /// The first page is saved for offline; later pages are fetched on demand.
    public func transactions(_ id: UUID, before cursor: String? = nil) async -> TransactionPage? {
        guard let page = await call({ api in try await api.transactions(account: id, before: cursor) }) else {
            return nil
        }
        if cursor == nil { try? store.save(page, as: Key.transactions(id), at: now()) }
        return page
    }

    public func savedConnection(_ id: UUID) -> ConnectionDetail? {
        (try? store.load(ConnectionDetail.self, key: Key.connection(id)))?.value
    }

    public func connection(_ id: UUID) async -> ConnectionDetail? {
        guard let fresh = await call({ api in try await api.connection(id) }) else { return nil }
        try? store.save(fresh, as: Key.connection(id), at: now())
        return fresh
    }

    // MARK: actions

    public func syncNow(_ connection: UUID) async {
        do {
            try await api.refresh(connection: connection, idempotencyKey: UUID().uuidString)
            notice = String(localized: "Syncing now. This can take a minute.")
        } catch {
            notice = message(for: error)
        }
        await reloadHealth()
    }

    /// FR-321: do what the server says fixes the connection. A retry queues a sync; the other
    /// repairs (sign in again, import a statement) arrive with Plaid (M1.3) and file import (M1.2).
    public func repair(_ connection: UUID) async -> RepairAction? {
        do {
            let action = try await api.repair(connection: connection, idempotencyKey: UUID().uuidString)
            notice = action.kind == .retry ? String(localized: "Trying again now.") : action.reason
            await reloadHealth()
            return action
        } catch {
            notice = message(for: error)
            return nil
        }
    }

    /// Confirm keeps the row out of totals; "Not a duplicate" counts it.
    public func decideDuplicate(_ txn: BankTransaction, confirm: Bool) async -> Bool {
        guard let review = txn.duplicateReviewId else { return false }
        do {
            try await api.decideDuplicate(review: review, confirm: confirm, idempotencyKey: UUID().uuidString)
            return true
        } catch {
            notice = message(for: error)
            return false
        }
    }

    /// Longest account name the server takes.
    static let nameLimit = 80

    /// Rename an account; an empty name goes back to the one it was created with. Returns what
    /// went wrong in plain words, or nil when it was saved.
    public func rename(_ account: UUID, to name: String) async -> String? {
        let typed = String(name.trimmingCharacters(in: .whitespacesAndNewlines).prefix(Self.nameLimit))
        do {
            try await api.rename(
                account: account, to: typed.isEmpty ? nil : typed, idempotencyKey: UUID().uuidString)
        } catch {
            return message(for: error)
        }
        await reloadAccounts()
        return nil
    }

    /// What the account is and which plan it belongs to. Linked contributions are then filed again
    /// by the server. Returns what went wrong in plain words, or nil when it was saved.
    public func setType(_ account: UUID, kind: String, plan: String?) async -> String? {
        let plan = AccountWords.canHavePlan(kind) ? plan : nil
        do {
            try await api.setType(account: account, kind: kind, plan: plan, idempotencyKey: UUID().uuidString)
        } catch {
            return message(for: error)
        }
        await reloadAccounts()
        return nil
    }

    /// The guessed type is right: the question goes away for good.
    public func confirmType(_ account: UUID) async -> String? {
        do {
            try await api.confirmType(account: account, idempotencyKey: UUID().uuidString)
            return nil
        } catch {
            return message(for: error)
        }
    }

    // MARK: helpers

    private func call<T: Sendable>(_ body: (any ConnectivityAPI) async throws -> T) async -> T? {
        do {
            return try await body(api)
        } catch ConnectivityError.signedOut {
            onSignedOut?()
            return nil
        } catch {
            return nil  // offline or server trouble: the saved answer stays on screen
        }
    }

    private func message(for error: any Error) -> String {
        switch error as? ConnectivityError {
        case .signedOut?:
            onSignedOut?()
            return String(localized: "Please sign in again.")
        case .tooSoon?:
            return String(localized: "It synced a moment ago. Try again in a few minutes.")
        case .forbidden?:
            return String(localized: "Only adults in the household can do that.")
        default:
            return String(localized: "Can't reach DollarGuru. Check your connection.")
        }
    }
}
