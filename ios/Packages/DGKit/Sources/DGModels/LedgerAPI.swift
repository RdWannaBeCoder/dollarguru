import Foundation

/// The transactions API (spec M1.8 §4); tests substitute a fake. Every call throws `LedgerError`.
/// Writes take an idempotency key that stays the same across retries of one attempt.
public protocol LedgerAPI: Sendable {
    // Transactions
    func search(_ query: LedgerQuery, before cursor: String?) async throws -> LedgerPage
    func detail(_ id: UUID) async throws -> LedgerDetail
    func history(_ id: UUID) async throws -> [LedgerVersion]
    /// `version` is the one the person was looking at.
    func edit(_ id: UUID, version: Int, _ change: LedgerChange, key: String) async throws -> LedgerDetail
    /// One category for a merchant's transactions that nobody decided by hand.
    func applyToSimilar(merchant: String, category: UUID, key: String) async throws -> LedgerEditResult
    func add(_ entry: ManualEntry, key: String) async throws -> UUID
    func merchants(matching text: String) async throws -> [Merchant]

    // Transfers
    func linkTransfer(out: UUID, in incoming: UUID, key: String) async throws -> LedgerEditResult
    func confirmTransfer(_ id: UUID, key: String) async throws -> LedgerEditResult
    /// Not a transfer: the pair is never linked or suggested again.
    func unlinkTransfer(_ id: UUID, key: String) async throws -> LedgerEditResult

    // Review
    func review() async throws -> ReviewQueue
    func decide(_ ids: [UUID], category: UUID, always: Bool, key: String) async throws -> LedgerEditResult

    // Rules, in the order they are tried
    func rules() async throws -> [LedgerRule]
    func createRule(_ draft: RuleDraft, key: String) async throws
    func updateRule(_ id: UUID, _ draft: RuleDraft, key: String) async throws
    func setRule(_ id: UUID, status: LedgerRule.Status, key: String) async throws
    func previewRule(_ draft: RuleDraft) async throws -> RulePreview
    func orderRules(_ ids: [UUID], key: String) async throws -> [LedgerRule]

    // Categories
    func categories() async throws -> [LedgerCategory]
    func createCategory(name: String, parent: UUID, key: String) async throws
    func updateCategory(_ id: UUID, name: String?, hidden: Bool?, key: String) async throws

    // Activity
    func activity(before cursor: ActivityPage.Cursor?) async throws -> ActivityPage
    func undo(_ edit: UUID, key: String) async throws -> LedgerEditResult

    // Claude suggestions
    func claudeSuggestions() async throws -> ClaudeSuggestions
    func setClaudeAgreed(_ agreed: Bool, key: String) async throws
    func setClaudeExcluded(account: UUID, _ excluded: Bool, key: String) async throws
}
