import DGModels
import DGStore
import Foundation
import Observation

/// Money › Transactions (spec M1.8 §7): search, one transaction, edits and entries typed by hand.
/// Every list first shows what was saved, then the server's answer.
@MainActor
@Observable
public final class LedgerModel {
    public private(set) var query = LedgerQuery()
    public private(set) var transactions: [LedgerTransaction] = []
    public private(set) var nextCursor: String?
    public private(set) var isLoading = false
    public private(set) var categories: [LedgerCategory] = []
    public private(set) var isSaving = false

    public let desk: LedgerDesk
    public let review: ReviewModel
    public let rules: RulesModel
    public let activity: LedgerActivityModel
    public let claude: ClaudeSuggestionsModel

    /// The manual entry being saved and its key, so a retry after a timeout never adds it twice.
    @ObservationIgnored private var pendingEntry: (entry: ManualEntry, key: String)?

    public init(api: any LedgerAPI, store: CacheStore, now: @escaping @Sendable () -> Date = Date.init) {
        let desk = LedgerDesk(api: api, store: store, now: now)
        self.desk = desk
        review = ReviewModel(desk: desk)
        rules = RulesModel(desk: desk)
        activity = LedgerActivityModel(desk: desk)
        claude = ClaudeSuggestionsModel(desk: desk)
    }

    typealias Key = CacheStore.ReadModelKey

    func loadSaved() {
        categories = desk.saved([LedgerCategory].self, Key.categories) ?? categories
        show(saved(query))
        review.loadSaved()
    }

    func clear() {
        query = LedgerQuery()
        transactions = []
        nextCursor = nil
        categories = []
        pendingEntry = nil
        desk.clear()
        review.clear()
        rules.clear()
        activity.clear()
        claude.clear()
    }

    // MARK: list

    /// Show what matches `query`: the saved rows at once, then the server's answer.
    public func load(_ wanted: LedgerQuery) async {
        if wanted != query || transactions.isEmpty {
            query = wanted
            show(saved(wanted))
        }
        isLoading = true
        let page = await fetch(wanted)
        // Someone typed on while this was under way: the newer search owns the list.
        guard query == wanted else { return }
        isLoading = false
        if let page { show(page) }
    }

    public func reload() async {
        await load(query)
    }

    public func loadMore() async {
        guard let cursor = nextCursor else { return }
        let wanted = query
        let page = await desk.read { api in try await api.search(wanted, before: cursor) }
        guard let page, query == wanted, nextCursor == cursor else { return }
        let known = Set(transactions.map(\.id))
        transactions += page.transactions.filter { !known.contains($0.id) }
        nextCursor = page.nextCursor
    }

    /// Rows that could be the other side of a transfer: same size, other direction. Typing
    /// searches all rows in that direction instead (a fee or another currency changes the size).
    public func partners(for transaction: LedgerTransaction, matching text: String) async -> [LedgerTransaction] {
        let direction: MoneyDirection = transaction.isOut ? .incoming : .outgoing
        var wanted = LedgerQuery(text: text, direction: direction)
        if wanted.words.isEmpty { wanted.size = transaction.amount }
        let page = await desk.read { api in try await api.search(wanted, before: nil) }
        return (page?.transactions ?? []).filter { $0.transferId == nil && $0.accountId != transaction.accountId }
    }

    private func fetch(_ wanted: LedgerQuery) async -> LedgerPage? {
        // Only the plain lists are kept; a search offline looks through those.
        let key = wanted.isPlain ? Key.ledger(wanted.view) : nil
        return await desk.read(key) { api in try await api.search(wanted, before: nil) }
    }

    private func saved(_ wanted: LedgerQuery) -> LedgerPage {
        let page = desk.saved(LedgerPage.self, Key.ledger(wanted.view))
        guard let page else { return LedgerPage(transactions: [], nextCursor: nil) }
        if wanted.isPlain { return page }
        return LedgerPage(transactions: page.transactions.filter { $0.mentions(wanted.words) }, nextCursor: nil)
    }

    private func show(_ page: LedgerPage) {
        transactions = page.transactions
        nextCursor = page.nextCursor
    }

    // MARK: one transaction

    /// What the phone knows already: the last opened copy, else the list's row without the rest.
    public func savedDetail(_ id: UUID) -> LedgerDetail? {
        if let saved = desk.saved(LedgerDetail.self, Key.ledgerDetail(id)) { return saved }
        return transactions.first { $0.id == id }.map { LedgerDetail(transaction: $0, why: "", splits: []) }
    }

    public func detail(_ id: UUID) async -> LedgerDetail? {
        let fresh = await desk.read(Key.ledgerDetail(id)) { api in try await api.detail(id) }
        if let fresh { replaceRow(fresh.transaction) }
        return fresh
    }

    public func history(_ id: UUID) async -> [LedgerVersion] {
        let key = Key.ledgerHistory(id)
        let fresh = await desk.read(key) { api in try await api.history(id) }
        return fresh ?? desk.saved([LedgerVersion].self, key) ?? []
    }

    // MARK: edits

    public enum EditOutcome: Equatable, Sendable {
        case saved(LedgerDetail)
        /// Someone changed it meanwhile: nothing was overwritten, this is the latest.
        case changedMeanwhile(LedgerDetail?, String)
        case failed(String)
    }

    public func edit(_ transaction: LedgerTransaction, _ change: LedgerChange) async -> EditOutcome {
        isSaving = true
        defer { isSaving = false }
        do {
            let fresh = try await desk.api.edit(
                transaction.id, version: transaction.version, change, key: UUID().uuidString)
            keep(fresh)
            return .saved(fresh)
        } catch LedgerError.conflict(code: "version_conflict", _) {
            let latest = await detail(transaction.id)
            return .changedMeanwhile(
                latest, String(localized: "This changed in the meantime. Here is the latest; please try again."))
        } catch {
            return .failed(desk.message(for: error))
        }
    }

    /// After a category was chosen: the same for the merchant's other transactions, and a rule for
    /// the ones to come. Returns what went wrong, or nil.
    public func followUp(
        _ transaction: LedgerTransaction, category: UUID, similar: Bool, always: Bool
    ) async -> String? {
        guard let merchant = transaction.merchantKey else { return nil }
        isSaving = true
        defer { isSaving = false }
        if similar {
            do {
                let done = try await desk.api.applyToSimilar(
                    merchant: merchant, category: category, key: UUID().uuidString)
                desk.notice = LedgerNotice(text: LedgerWords.changed(done), editId: done.editId)
            } catch {
                return desk.message(for: error)
            }
        }
        if always {
            // Review's "always" makes the merchant's rule and takes back a proposal for the same one.
            let problem = await desk.write { api, key in
                _ = try await api.decide([transaction.id], category: category, always: true, key: key)
            }
            if let problem { return problem }
        }
        await refreshLists()
        return nil
    }

    public func link(_ transaction: LedgerTransaction, with other: LedgerTransaction) async -> String? {
        let (out, incoming) = transaction.isOut ? (transaction, other) : (other, transaction)
        return await change { api, key in try await api.linkTransfer(out: out.id, in: incoming.id, key: key) }
    }

    public func decideTransfer(_ id: UUID, isTransfer: Bool) async -> String? {
        await change { api, key in
            isTransfer ? try await api.confirmTransfer(id, key: key) : try await api.unlinkTransfer(id, key: key)
        }
    }

    /// Undo one action, then refresh what it may have changed.
    public func undo(_ edit: UUID) async {
        do {
            let done = try await desk.api.undo(edit, key: UUID().uuidString)
            desk.notice = LedgerNotice(text: LedgerWords.undone(done))
        } catch {
            desk.notice = LedgerNotice(text: desk.message(for: error))
        }
        await refreshLists()
        await activity.reload()
    }

    /// The list and the review queue after something changed more than one row.
    public func refreshLists() async {
        async let list: Void = reload()
        async let queue: Void = review.reload()
        _ = await (list, queue)
    }

    private func change(_ work: (any LedgerAPI, String) async throws -> LedgerEditResult) async -> String? {
        isSaving = true
        defer { isSaving = false }
        do {
            _ = try await work(desk.api, UUID().uuidString)
        } catch {
            return desk.message(for: error)
        }
        await refreshLists()
        return nil
    }

    private func keep(_ detail: LedgerDetail) {
        desk.save(detail, Key.ledgerDetail(detail.transaction.id))
        replaceRow(detail.transaction)
    }

    private func replaceRow(_ transaction: LedgerTransaction) {
        guard let i = transactions.firstIndex(where: { $0.id == transaction.id }) else { return }
        transactions[i] = transaction
    }
}

// MARK: categories

extension LedgerModel {
    public func reloadCategories() async {
        if let fresh = await desk.read(Key.categories, { api in try await api.categories() }) { categories = fresh }
    }

    public func addCategory(name: String, under parent: UUID) async -> String? {
        let problem = await desk.write { api, key in
            try await api.createCategory(name: LedgerWords.trimmed(name), parent: parent, key: key)
        }
        await reloadCategories()
        return problem
    }

    public func changeCategory(_ id: UUID, name: String? = nil, hidden: Bool? = nil) async -> String? {
        let problem = await desk.write { api, key in
            try await api.updateCategory(id, name: name.map(LedgerWords.trimmed), hidden: hidden, key: key)
        }
        await reloadCategories()
        return problem
    }
}

// MARK: entries typed by hand

/// A transaction being typed in.
public struct NewTransaction: Sendable, Equatable {
    public var account: AccountSummary
    public var day: Date
    /// Signed: negative is money out.
    public var amount: Money
    public var merchant: String
    public var categoryId: UUID?
    public var splits: [SplitDraft]
    public var note: String

    public init(
        account: AccountSummary, day: Date, amount: Money, merchant: String, categoryId: UUID? = nil,
        splits: [SplitDraft] = [], note: String = ""
    ) {
        self.account = account
        self.day = day
        self.amount = amount
        self.merchant = merchant
        self.categoryId = categoryId
        self.splits = splits
        self.note = note
    }

    /// What the entry itself can't carry, sent as an edit right after it.
    var extras: LedgerChange {
        let note = LedgerWords.trimmed(note)
        return LedgerChange(
            categoryId: splits.isEmpty ? categoryId : nil, splits: splits.isEmpty ? nil : splits,
            note: note.isEmpty ? nil : note)
    }
}

extension LedgerModel {
    public func merchants(matching text: String) async -> [Merchant] {
        let words = LedgerWords.trimmed(text)
        guard words.count >= 2 else { return [] }
        return await desk.read { api in try await api.merchants(matching: words) } ?? []
    }

    /// Save a typed-in transaction, then its category, splits and note. Returns what went wrong,
    /// or nil when the transaction is in (a failed second step is told in the notice).
    public func add(_ new: NewTransaction) async -> String? {
        let entry = ManualEntry(
            account: new.account.id, day: new.day, amount: new.amount, merchant: LedgerWords.trimmed(new.merchant))
        let key = entryKey(for: entry)
        setSaving(true)
        defer { setSaving(false) }
        do {
            let id = try await desk.api.add(entry, key: key)
            entrySaved()
            desk.notice = LedgerNotice(text: String(localized: "Added \(entry.merchant)."))
            if !new.extras.isEmpty, let problem = await addExtras(new.extras, to: id) {
                desk.notice = LedgerNotice(
                    text: String(localized: "Added \(entry.merchant), but not its details: \(problem)"))
            }
        } catch {
            return desk.message(for: error)
        }
        await refreshLists()
        return nil
    }

    /// The server sorts a new row by itself, so its version can move between reading and saving.
    private func addExtras(_ extras: LedgerChange, to id: UUID) async -> String? {
        for attempt in 1...3 {
            do {
                let current = try await desk.api.detail(id).transaction
                _ = try await desk.api.edit(id, version: current.version, extras, key: UUID().uuidString)
                return nil
            } catch LedgerError.conflict(code: "version_conflict", _) where attempt < 3 {
                continue
            } catch {
                return desk.message(for: error)
            }
        }
        return nil
    }
}

extension LedgerModel {
    fileprivate func entryKey(for entry: ManualEntry) -> String {
        if let pendingEntry, pendingEntry.entry == entry { return pendingEntry.key }
        let key = UUID().uuidString
        pendingEntry = (entry, key)
        return key
    }

    fileprivate func entrySaved() { pendingEntry = nil }
    fileprivate func setSaving(_ saving: Bool) { isSaving = saving }
}

extension LedgerQuery {
    /// One of the four lists as they are, without a search.
    var isPlain: Bool { words.isEmpty && direction == nil && size == nil }
}

extension LedgerTransaction {
    /// The offline search: every word in the shop, wording, category, note, tags or amount.
    func mentions(_ words: String) -> Bool {
        let text = [title, description, category?.name ?? "", note ?? "", amount.decimalString]
            .joined(separator: " ") + " " + tags.joined(separator: " ")
        return words.split(separator: " ").allSatisfy { text.localizedCaseInsensitiveContains($0) }
    }
}
