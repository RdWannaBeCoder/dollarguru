import DGModels
import DGStore
import Foundation
import Observation

/// Settings › Rules (spec M1.8 §3.4): tried from the top, the first match wins.
@MainActor
@Observable
public final class RulesModel {
    public private(set) var rules: [LedgerRule] = []
    public private(set) var hasLoaded = false
    public private(set) var isSaving = false
    public var problem: String?

    @ObservationIgnored private let desk: LedgerDesk

    init(desk: LedgerDesk) {
        self.desk = desk
    }

    public var proposals: [LedgerRule] { rules.filter { $0.status == .proposed } }
    /// The rules in use or switched off, in the order they are tried.
    public var ordered: [LedgerRule] { rules.filter { $0.status == .active || $0.status == .disabled } }

    func clear() {
        rules = []
        hasLoaded = false
        problem = nil
    }

    public func reload() async {
        let key = CacheStore.ReadModelKey.rules
        if rules.isEmpty { rules = desk.saved([LedgerRule].self, key) ?? [] }
        if let fresh = await desk.read(key, { api in try await api.rules() }) { rules = fresh }
        hasLoaded = true
    }

    /// Returns true when it was saved.
    public func save(_ draft: RuleDraft, as id: UUID?) async -> Bool {
        await write { api, key in
            if let id {
                try await api.updateRule(id, draft, key: key)
            } else {
                try await api.createRule(draft, key: key)
            }
        }
    }

    /// Accept or dismiss a proposal, or switch a rule on or off.
    public func set(_ rule: LedgerRule, _ status: LedgerRule.Status) async {
        _ = await write { api, key in try await api.setRule(rule.id, status: status, key: key) }
    }

    /// The new order shows at once; if the server refuses it, its own order comes back.
    public func reorder(_ ids: [UUID]) async {
        let moved = ids.compactMap { id in rules.first { $0.id == id } }
        rules = moved + rules.filter { !ids.contains($0.id) }
        _ = await write { api, key in _ = try await api.orderRules(ids, key: key) }
    }

    /// What the draft would do to past transactions; nil when it can't be tried (see `problem`).
    public func preview(_ draft: RuleDraft) async -> RulePreview? {
        problem = nil
        do {
            return try await desk.api.previewRule(draft)
        } catch is CancellationError {
            return nil
        } catch {
            problem = desk.message(for: error)
            return nil
        }
    }

    private func write(_ work: (any LedgerAPI, String) async throws -> Void) async -> Bool {
        isSaving = true
        defer { isSaving = false }
        let failed = await desk.write(work)
        await reload()
        problem = failed
        return failed == nil
    }
}

/// Settings › Activity: who changed what, newest first (FR-031). Undo is on `LedgerModel`, because
/// it changes the lists too.
@MainActor
@Observable
public final class LedgerActivityModel {
    public private(set) var entries: [ActivityEntry] = []
    public private(set) var next: ActivityPage.Cursor?
    public private(set) var hasLoaded = false

    @ObservationIgnored private let desk: LedgerDesk

    init(desk: LedgerDesk) {
        self.desk = desk
    }

    func clear() {
        entries = []
        next = nil
        hasLoaded = false
    }

    public func reload() async {
        let key = CacheStore.ReadModelKey.activity
        if entries.isEmpty, let saved = desk.saved(ActivityPage.self, key) { entries = saved.entries }
        if let page = await desk.read(key, { api in try await api.activity(before: nil) }) {
            entries = page.entries
            next = page.next
        }
        hasLoaded = true
    }

    public func loadMore() async {
        guard let cursor = next else { return }
        let page = await desk.read { api in try await api.activity(before: cursor) }
        guard let page, next == cursor else { return }
        entries += page.entries
        next = page.next
    }
}

/// Settings › Claude suggestions: each person's own yes, and the accounts kept out (spec §3.5).
@MainActor
@Observable
public final class ClaudeSuggestionsModel {
    public private(set) var state: ClaudeSuggestions?
    public private(set) var isSaving = false
    public var problem: String?

    @ObservationIgnored private let desk: LedgerDesk

    init(desk: LedgerDesk) {
        self.desk = desk
    }

    func clear() {
        state = nil
        problem = nil
    }

    public func reload() async {
        let key = CacheStore.ReadModelKey.claudeSuggestions
        state = state ?? desk.saved(ClaudeSuggestions.self, key)
        if let fresh = await desk.read(key, { api in try await api.claudeSuggestions() }) { state = fresh }
    }

    public func setAgreed(_ agreed: Bool) async {
        await write { api, key in try await api.setClaudeAgreed(agreed, key: key) }
    }

    public func setExcluded(_ account: UUID, _ excluded: Bool) async {
        await write { api, key in try await api.setClaudeExcluded(account: account, excluded, key: key) }
    }

    /// The switch moves only when the server says so: it is a consent, not a preference.
    private func write(_ work: (any LedgerAPI, String) async throws -> Void) async {
        isSaving = true
        defer { isSaving = false }
        problem = await desk.write(work)
        await reload()
    }
}
