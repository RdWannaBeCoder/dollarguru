import DGModels
import Foundation

/// A scripted transactions server: answers with Rivera data and keeps what it was asked.
actor FakeLedgerAPI: LedgerAPI {
    var failWith: LedgerError?
    /// Thrown once by each of the next edits, newest last.
    var editErrors: [LedgerError] = []
    private(set) var calls: [String] = []
    private(set) var keys: [String] = []
    private(set) var changes: [LedgerChange] = []
    private(set) var versions: [Int] = []
    private(set) var drafts: [RuleDraft] = []
    private(set) var queue = RiveraLedger.queue
    private var version = 1

    func set(failWith error: LedgerError?) { failWith = error }
    func set(editErrors errors: [LedgerError]) { editErrors = errors }
    func forget() { calls = [] }

    private func called(_ name: String, key: String? = nil) throws {
        calls.append(name)
        if let key { keys.append(key) }
        if let failWith { throw failWith }
    }

    func search(_ query: LedgerQuery, before cursor: String?) async throws -> LedgerPage {
        try called("search \(query.view.rawValue) '\(query.words)' \(query.size?.decimalString ?? "") \(cursor ?? "")")
        if cursor != nil { return LedgerPage(transactions: [RiveraLedger.bistro], nextCursor: nil) }
        if query.direction == .incoming {
            var free = RiveraLedger.transferIn
            free.transferId = nil
            return LedgerPage(transactions: [RiveraLedger.transferIn, free], nextCursor: nil)
        }
        return RiveraLedger.page
    }

    func detail(_ id: UUID) async throws -> LedgerDetail {
        try called("detail")
        version += 1
        var detail = RiveraLedger.lakeviewDetail
        detail.transaction.id = id
        detail.transaction.version = version
        return detail
    }

    func history(_ id: UUID) async throws -> [LedgerVersion] {
        try called("history")
        return RiveraLedger.history
    }

    func edit(_ id: UUID, version: Int, _ change: LedgerChange, key: String) async throws -> LedgerDetail {
        try called("edit", key: key)
        versions.append(version)
        if !editErrors.isEmpty { throw editErrors.removeFirst() }
        changes.append(change)
        var detail = RiveraLedger.lakeviewDetail
        detail.transaction.id = id
        detail.transaction.note = change.note
        return detail
    }

    func applyToSimilar(merchant: String, category: UUID, key: String) async throws -> LedgerEditResult {
        try called("similar \(merchant)", key: key)
        return LedgerEditResult(editId: RiveraLedger.id(950), changed: 12)
    }

    func add(_ entry: ManualEntry, key: String) async throws -> UUID {
        try called("add \(entry.merchant) \(entry.amount.decimalString)", key: key)
        return RiveraLedger.id(999)
    }

    func merchants(matching text: String) async throws -> [Merchant] {
        try called("merchants \(text)")
        return [Merchant(id: "sys:fixture_fithub", name: "FitHub Gym", count: 2, categoryId: RiveraLedger.fitness.id)]
    }

    func linkTransfer(out: UUID, in incoming: UUID, key: String) async throws -> LedgerEditResult {
        try called("link \(out == RiveraLedger.transferOut.id)", key: key)
        return LedgerEditResult(editId: RiveraLedger.id(951), changed: 2)
    }

    func confirmTransfer(_ id: UUID, key: String) async throws -> LedgerEditResult {
        try called("confirm", key: key)
        queue.cards.removeAll { $0.kind == .transfer }
        return LedgerEditResult(editId: RiveraLedger.id(952), changed: 2)
    }

    func unlinkTransfer(_ id: UUID, key: String) async throws -> LedgerEditResult {
        try called("unlink", key: key)
        return LedgerEditResult(editId: RiveraLedger.id(953), changed: 2)
    }

    func review() async throws -> ReviewQueue {
        try called("review")
        return queue
    }

    func decide(_ ids: [UUID], category: UUID, always: Bool, key: String) async throws -> LedgerEditResult {
        try called("decide \(ids.count) \(always)", key: key)
        queue.cards.removeAll { $0.transactionIds == ids }
        return LedgerEditResult(editId: RiveraLedger.id(954), changed: ids.count)
    }

    func rules() async throws -> [LedgerRule] {
        try called("rules")
        return RiveraLedger.rules
    }

    func createRule(_ draft: RuleDraft, key: String) async throws {
        try called("createRule", key: key)
        drafts.append(draft)
    }

    func updateRule(_ id: UUID, _ draft: RuleDraft, key: String) async throws {
        try called("updateRule", key: key)
        drafts.append(draft)
    }

    func setRule(_ id: UUID, status: LedgerRule.Status, key: String) async throws {
        try called("setRule \(status.rawValue)", key: key)
    }

    func previewRule(_ draft: RuleDraft) async throws -> RulePreview {
        try called("previewRule")
        return RiveraLedger.preview
    }

    func orderRules(_ ids: [UUID], key: String) async throws -> [LedgerRule] {
        try called("orderRules", key: key)
        return RiveraLedger.rules
    }

    func categories() async throws -> [LedgerCategory] {
        try called("categories")
        return RiveraLedger.categories
    }

    func createCategory(name: String, parent: UUID, key: String) async throws {
        try called("createCategory \(name)", key: key)
    }

    func updateCategory(_ id: UUID, name: String?, hidden: Bool?, key: String) async throws {
        try called("updateCategory", key: key)
    }

    func activity(before cursor: ActivityPage.Cursor?) async throws -> ActivityPage {
        try called("activity")
        return RiveraLedger.activity
    }

    func undo(_ edit: UUID, key: String) async throws -> LedgerEditResult {
        try called("undo", key: key)
        return LedgerEditResult(editId: RiveraLedger.id(955), changed: 11, skipped: 1)
    }

    func claudeSuggestions() async throws -> ClaudeSuggestions {
        try called("claude")
        return RiveraLedger.claude
    }

    func setClaudeAgreed(_ agreed: Bool, key: String) async throws { try called("agree \(agreed)", key: key) }

    func setClaudeExcluded(account: UUID, _ excluded: Bool, key: String) async throws {
        try called("exclude \(excluded)", key: key)
    }
}
