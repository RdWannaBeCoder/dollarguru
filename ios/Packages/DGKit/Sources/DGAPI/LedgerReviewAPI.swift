import DGModels
import Foundation

/// `/v1/review`, `/v1/rules`, `/v1/categories`, `/v1/edits` and the Claude switch (spec M1.8 §4).
extension LiveLedgerAPI {
    // MARK: review

    public func review() async throws -> ReviewQueue {
        let body = try await call { try await client.getReviewQueue().ok.body.json }
        return ReviewQueue(cards: body.cards.compactMap(Self.map), transactionCount: body.transactionCount)
    }

    public func decide(_ ids: [UUID], category: UUID, always: Bool, key: String) async throws -> LedgerEditResult {
        let body = try await call {
            try await client.decideReview(
                headers: .init(idempotencyKey: key),
                body: .json(
                    .init(
                        transactionIds: ids.map(Wire.pathId), categoryId: Wire.pathId(category), always: always))
            ).ok.body.json
        }
        return LedgerEditResult(editId: body.editId.flatMap(Wire.uuid), changed: body.changed)
    }

    // MARK: rules

    public func rules() async throws -> [LedgerRule] {
        try await call { try await client.listRules().ok.body.json }.rules.compactMap(Self.map)
    }

    public func createRule(_ draft: RuleDraft, key: String) async throws {
        _ = try await call {
            try await client.createRule(
                headers: .init(idempotencyKey: key),
                body: .json(
                    .init(
                        name: draft.name.isEmpty ? nil : draft.name, conditions: Self.wire(draft.conditions),
                        actions: Self.wire(draft.actions), applyToPast: draft.applyToPast))
            ).created
        }
    }

    public func updateRule(_ id: UUID, _ draft: RuleDraft, key: String) async throws {
        _ = try await call {
            try await client.updateRule(
                path: .init(ruleId: Wire.pathId(id)), headers: .init(idempotencyKey: key),
                body: .json(
                    .init(
                        name: draft.name, conditions: Self.wire(draft.conditions), actions: Self.wire(draft.actions),
                        // Left out unless chosen: false would stop a rule that already covers the past.
                        applyToPast: draft.applyToPast ? true : nil))
            ).ok
        }
    }

    public func setRule(_ id: UUID, status: LedgerRule.Status, key: String) async throws {
        _ = try await call {
            try await client.updateRule(
                path: .init(ruleId: Wire.pathId(id)), headers: .init(idempotencyKey: key),
                body: .json(.init(status: .init(rawValue: status.rawValue)))
            ).ok
        }
    }

    public func previewRule(_ draft: RuleDraft) async throws -> RulePreview {
        let body = try await call {
            try await client.previewRule(
                body: .json(.init(conditions: Self.wire(draft.conditions), actions: Self.wire(draft.actions)))
            ).ok.body.json
        }
        return RulePreview(
            matches: body.matches, changes: body.changes, decidedByYou: body.decidedByYou,
            samples: body.samples.compactMap { s in
                Self.map(s.transaction).map { RulePreview.Sample(transaction: $0, changes: s.changes) }
            })
    }

    public func orderRules(_ ids: [UUID], key: String) async throws -> [LedgerRule] {
        try await call {
            try await client.orderRules(
                headers: .init(idempotencyKey: key), body: .json(.init(ruleIds: ids.map(Wire.pathId)))
            ).ok.body.json
        }.rules.compactMap(Self.map)
    }

    // MARK: categories

    public func categories() async throws -> [LedgerCategory] {
        try await call { try await client.listCategories().ok.body.json }.compactMap { c in
            Wire.uuid(c.id).map {
                LedgerCategory(
                    id: $0, key: c.key, name: c.name, group: c.group, parentId: c.parentId.flatMap(Wire.uuid),
                    system: c.system, hidden: c.archived)
            }
        }
    }

    public func createCategory(name: String, parent: UUID, key: String) async throws {
        _ = try await call {
            try await client.createCategory(
                headers: .init(idempotencyKey: key), body: .json(.init(name: name, parentId: Wire.pathId(parent)))
            ).created
        }
    }

    public func updateCategory(_ id: UUID, name: String?, hidden: Bool?, key: String) async throws {
        _ = try await call {
            try await client.updateCategory(
                path: .init(categoryId: Wire.pathId(id)), headers: .init(idempotencyKey: key),
                body: .json(.init(name: name, hidden: hidden))
            ).ok
        }
    }

    // MARK: activity

    public func activity(before cursor: ActivityPage.Cursor?) async throws -> ActivityPage {
        let body = try await call {
            try await client.listEdits(
                query: .init(before: cursor?.before, beforeId: cursor.map { Wire.pathId($0.id) }, limit: Self.pageSize)
            ).ok.body.json
        }
        var next: ActivityPage.Cursor?
        if let before = body.nextBefore, let id = body.nextBeforeId.flatMap(Wire.uuid) {
            next = .init(before: before, id: id)
        }
        let entries = body.edits.compactMap { e in
            Wire.uuid(e.id).map {
                ActivityEntry(
                    id: $0, by: e.by, action: e.action, transactions: e.transactions, at: e.at, undone: e.undone,
                    canUndo: e.canUndo)
            }
        }
        return ActivityPage(entries: entries, next: next)
    }

    public func undo(_ edit: UUID, key: String) async throws -> LedgerEditResult {
        Self.map(
            try await call {
                try await client.undoEdit(
                    path: .init(editId: Wire.pathId(edit)), headers: .init(idempotencyKey: key)
                ).ok.body.json
            })
    }

    // MARK: Claude suggestions

    public func claudeSuggestions() async throws -> ClaudeSuggestions {
        let consent = try await call { try await client.getClaudeCategoriesConsent().ok.body.json }
        let excluded = try await call { try await client.listAiExclusions().ok.body.json }
        return ClaudeSuggestions(
            agreed: consent.agreed, everyoneAgreed: consent.everyoneAgreed,
            members: consent.people.compactMap { p in
                Wire.uuid(p.personId).map { .init(id: $0, name: p.displayName, agreed: p.agreedAt != nil) }
            },
            excludedAccounts: Wire.uuids(excluded.accountIds))
    }

    public func setClaudeAgreed(_ agreed: Bool, key: String) async throws {
        _ = try await call {
            try await client.setClaudeCategoriesConsent(
                headers: .init(idempotencyKey: key), body: .json(.init(agreed: agreed))
            ).ok
        }
    }

    public func setClaudeExcluded(account: UUID, _ excluded: Bool, key: String) async throws {
        _ = try await call {
            try await client.setAccountAiExclusion(
                path: .init(accountId: Wire.pathId(account)), headers: .init(idempotencyKey: key),
                body: .json(.init(excluded: excluded))
            ).ok
        }
    }

    // MARK: mapping

    static func map(_ t: Components.Schemas.ReviewTxnOut) -> ReviewTransaction? {
        guard let id = Wire.uuid(t.id), let account = Wire.uuid(t.accountId),
            let amount = LiveConnectivityAPI.money(t.amount)
        else { return nil }
        return ReviewTransaction(
            id: id, accountId: account, day: t.day.flatMap(Wire.day), amount: amount, description: t.description)
    }

    static func map(_ c: Components.Schemas.ReviewCardOut) -> ReviewCard? {
        guard let kind = ReviewCard.Kind(rawValue: c.kind.rawValue),
            let direction = MoneyDirection(rawValue: c.direction.rawValue),
            let total = LiveConnectivityAPI.money(c.total)
        else { return nil }
        return ReviewCard(
            kind: kind, title: c.title, merchantKey: c.merchantKey, direction: direction, count: c.count, total: total,
            categoryId: c.categoryId.flatMap(Wire.uuid), transactionIds: Wire.uuids(c.transactionIds),
            samples: c.samples.compactMap(map),
            candidates: c.candidates.compactMap { x in
                guard let id = Wire.uuid(x.transferId), let other = map(x.other) else { return nil }
                return ReviewCandidate(id: id, other: other)
            })
    }

    static func map(_ r: Components.Schemas.RuleOut) -> LedgerRule? {
        guard let id = Wire.uuid(r.id), let status = LedgerRule.Status(rawValue: r.status.rawValue) else { return nil }
        let c = r.conditions
        let words = c.description.flatMap { d in
            RuleConditions.TextMatch(rawValue: d.op.rawValue).map { RuleConditions.Words(match: $0, value: d.value) }
        }
        return LedgerRule(
            id: id, name: r.name, summary: r.summary,
            conditions: RuleConditions(
                merchantKey: c.merchantKey, words: words, minSize: c.amount?.min, maxSize: c.amount?.max,
                accountIds: Wire.uuids(c.accountIds ?? []),
                direction: c.direction.flatMap { MoneyDirection(rawValue: $0.rawValue) },
                firstDayOfMonth: c.dayOfMonth?.from, lastDayOfMonth: c.dayOfMonth?.to),
            actions: RuleActions(
                categoryId: r.actions.categoryId.flatMap(Wire.uuid), tags: r.actions.addTags ?? [],
                transfer: r.actions.transfer ?? false, exclude: r.actions.exclude ?? false,
                business: r.actions.business ?? false),
            status: status, usable: r.usable, hits: r.hits)
    }

    static func wire(_ c: RuleConditions) -> Components.Schemas.RuleConditions {
        var days: Components.Schemas.DayRange?
        if let first = c.firstDayOfMonth, let last = c.lastDayOfMonth { days = .init(from: first, to: last) }
        let words = c.words.flatMap { w in
            Components.Schemas.DescriptionMatch.OpPayload(rawValue: w.match.rawValue).map {
                Components.Schemas.DescriptionMatch(op: $0, value: w.value)
            }
        }
        return .init(
            merchantKey: c.merchantKey, description: words,
            amount: c.minSize == nil && c.maxSize == nil ? nil : .init(min: c.minSize, max: c.maxSize),
            accountIds: c.accountIds.isEmpty ? nil : c.accountIds.map(Wire.pathId),
            direction: c.direction.flatMap { .init(rawValue: $0.rawValue) }, dayOfMonth: days)
    }

    static func wire(_ a: RuleActions) -> Components.Schemas.RuleActions {
        .init(
            categoryId: a.categoryId.map(Wire.pathId), addTags: a.tags.isEmpty ? nil : a.tags, transfer: a.transfer,
            exclude: a.exclude, business: a.business)
    }
}
