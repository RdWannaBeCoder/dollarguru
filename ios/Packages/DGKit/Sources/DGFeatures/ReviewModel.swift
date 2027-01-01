import DGModels
import DGStore
import Foundation
import Observation

/// The review queue (FR-440, spec M1.8 §3.8): one card at a time, biggest total first. A card that
/// was put off goes to the end until the app starts again.
@MainActor
@Observable
public final class ReviewModel {
    public private(set) var cards: [ReviewCard] = []
    public private(set) var transactionCount = 0
    public private(set) var hasLoaded = false
    public private(set) var isSaving = false
    public var problem: String?

    @ObservationIgnored private let desk: LedgerDesk
    @ObservationIgnored private var postponed: [String] = []

    init(desk: LedgerDesk) {
        self.desk = desk
    }

    func loadSaved() {
        if let saved = desk.saved(ReviewQueue.self, CacheStore.ReadModelKey.review) { show(saved) }
    }

    func clear() {
        cards = []
        transactionCount = 0
        hasLoaded = false
        postponed = []
        problem = nil
    }

    public func reload() async {
        let fresh = await desk.read(CacheStore.ReadModelKey.review) { api in try await api.review() }
        if let fresh { show(fresh) }
        hasLoaded = true
    }

    public func later(_ card: ReviewCard) {
        problem = nil
        postponed.removeAll { $0 == card.id }
        postponed.append(card.id)
        arrange(cards)
    }

    /// Accept the card's own category, or give it another one. `always` also makes the rule.
    public func decide(_ card: ReviewCard, category: UUID, always: Bool) async {
        await settle(card) { api, key in
            let done = try await api.decide(card.transactionIds, category: category, always: always, key: key)
            return LedgerNotice(text: LedgerWords.sorted(card.title, count: done.changed), editId: done.editId)
        }
    }

    public func confirm(_ candidate: ReviewCandidate, on card: ReviewCard) async {
        await settle(card) { api, key in
            let done = try await api.confirmTransfer(candidate.id, key: key)
            return LedgerNotice(text: String(localized: "Linked as a transfer."), editId: done.editId)
        }
    }

    /// None of the suggested partners is the other side.
    public func notTransfer(_ card: ReviewCard) async {
        await settle(card) { api, key in
            var last: UUID?
            for candidate in card.candidates {
                last = try await api.unlinkTransfer(candidate.id, key: "\(key)-\(candidate.id.uuidString)").editId
            }
            // Undo takes back one action, so it is offered only when there was one.
            return LedgerNotice(
                text: String(localized: "Not a transfer. It comes back here if it needs a category."),
                editId: card.candidates.count == 1 ? last : nil)
        }
    }

    private func settle(
        _ card: ReviewCard, _ work: (any LedgerAPI, String) async throws -> LedgerNotice
    ) async {
        guard !isSaving else { return }
        isSaving = true
        problem = nil
        do {
            desk.notice = try await work(desk.api, UUID().uuidString)
            cards.removeAll { $0.id == card.id }
        } catch {
            problem = desk.message(for: error)
        }
        isSaving = false
        // Deciding one card can change others (a transfer's other side, a merchant's new rule).
        await reload()
    }

    private func show(_ queue: ReviewQueue) {
        transactionCount = queue.transactionCount
        arrange(queue.cards)
    }

    private func arrange(_ queue: [ReviewCard]) {
        let fresh = queue.filter { !postponed.contains($0.id) }
        cards = fresh + postponed.compactMap { id in queue.first { $0.id == id } }
    }
}
