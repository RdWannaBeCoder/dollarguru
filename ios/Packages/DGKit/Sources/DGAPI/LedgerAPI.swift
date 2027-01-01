import DGModels
import Foundation
import OpenAPIRuntime

/// `/v1/transactions`, `/v1/transfers` and `/v1/merchants` (spec M1.8 §4), mapped to app models.
/// Review, rules and the rest are in LedgerReviewAPI.swift.
public struct LiveLedgerAPI: LedgerAPI {
    let client: Client
    public static let pageSize = 50

    public init(client: Client) {
        self.client = client
    }

    /// `LedgerErrorMiddleware` has turned refusals into errors, so an answer here is the good one.
    func call<T: Sendable>(_ work: () async throws -> T) async throws -> T {
        try await LedgerErrorMiddleware.calling(work)
    }

    /// An answer that doesn't map to the app's models.
    static func required<T>(_ value: T?) throws -> T {
        guard let value else { throw LedgerError.server(status: 200) }
        return value
    }

    // MARK: transactions

    public func search(_ query: LedgerQuery, before cursor: String?) async throws -> LedgerPage {
        let size = query.size.map { String($0.decimalString.drop { $0 == "-" }) }
        let words = query.words
        let body = try await call {
            try await client.searchTransactions(
                query: .init(
                    q: words.isEmpty ? nil : String(words.prefix(200)), amountMin: size, amountMax: size,
                    direction: query.direction.flatMap { .init(rawValue: $0.rawValue) },
                    view: .init(rawValue: query.view.rawValue), before: cursor, limit: Self.pageSize)
            ).ok.body.json
        }
        return LedgerPage(transactions: body.transactions.compactMap(Self.map), nextCursor: body.nextCursor)
    }

    public func detail(_ id: UUID) async throws -> LedgerDetail {
        let body = try await call {
            try await client.getTransaction(path: .init(transactionId: Wire.pathId(id))).ok.body.json
        }
        return try Self.required(Self.map(body))
    }

    public func history(_ id: UUID) async throws -> [LedgerVersion] {
        let body = try await call {
            try await client.getTransactionHistory(path: .init(transactionId: Wire.pathId(id))).ok.body.json
        }
        return body.versions.map { v in
            LedgerVersion(
                id: v.version, at: v.at, by: v.by, why: v.why, categories: v.categories.compactMap(Self.map),
                tags: v.tags, note: v.note, excluded: v.excluded)
        }
    }

    public func edit(_ id: UUID, version: Int, _ change: LedgerChange, key: String) async throws -> LedgerDetail {
        let splits = change.splits?.map { s in
            Components.Schemas.SplitIn(
                categoryId: Wire.pathId(s.categoryId), amount: Self.wire(s.amount), memo: s.memo)
        }
        let edit = Components.Schemas.TxnEditIn(
            expectedVersion: version, categoryId: change.categoryId.map(Wire.pathId), splits: splits,
            tags: change.tags, note: change.note, excluded: change.excluded)
        let body = try await call {
            try await client.editTransaction(
                path: .init(transactionId: Wire.pathId(id)), headers: .init(idempotencyKey: key), body: .json(edit)
            ).ok.body.json
        }
        return try Self.required(Self.map(body.transaction))
    }

    public func applyToSimilar(merchant: String, category: UUID, key: String) async throws -> LedgerEditResult {
        let body = try await call {
            try await client.bulkEditTransactions(
                headers: .init(idempotencyKey: key),
                body: .json(.init(categoryId: Wire.pathId(category), merchantKey: merchant))
            ).ok.body.json
        }
        return Self.map(body)
    }

    public func add(_ entry: ManualEntry, key: String) async throws -> UUID {
        let body = try await call {
            try await client.addManualTransaction(
                path: .init(accountId: Wire.pathId(entry.account)), headers: .init(idempotencyKey: key),
                body: .json(
                    .init(
                        postedOn: Wire.dayString(entry.day), amount: Self.wire(entry.amount),
                        description: entry.merchant))
            ).created.body.json
        }
        return try Self.required(Wire.uuid(body.id))
    }

    public func merchants(matching text: String) async throws -> [Merchant] {
        let body = try await call {
            try await client.searchMerchants(query: .init(q: String(text.prefix(100)), limit: 6)).ok.body.json
        }
        return body.merchants.map {
            Merchant(id: $0.key, name: $0.name, count: $0.count, categoryId: $0.categoryId.flatMap(Wire.uuid))
        }
    }

    // MARK: transfers

    public func linkTransfer(out: UUID, in incoming: UUID, key: String) async throws -> LedgerEditResult {
        let body = try await call {
            try await client.linkTransfer(
                headers: .init(idempotencyKey: key),
                body: .json(
                    .init(outTransactionId: Wire.pathId(out), inTransactionId: Wire.pathId(incoming)))
            ).created.body.json
        }
        return LedgerEditResult(editId: Wire.uuid(body.editId), changed: 2)
    }

    public func confirmTransfer(_ id: UUID, key: String) async throws -> LedgerEditResult {
        let body = try await call {
            try await client.confirmTransfer(
                path: .init(transferId: Wire.pathId(id)), headers: .init(idempotencyKey: key)
            ).ok.body.json
        }
        return LedgerEditResult(editId: Wire.uuid(body.editId), changed: 2)
    }

    public func unlinkTransfer(_ id: UUID, key: String) async throws -> LedgerEditResult {
        let body = try await call {
            try await client.unlinkTransfer(
                path: .init(transferId: Wire.pathId(id)), headers: .init(idempotencyKey: key)
            ).ok.body.json
        }
        return LedgerEditResult(editId: Wire.uuid(body.editId), changed: 2)
    }

    // MARK: mapping

    static func wire(_ money: Money) -> Components.Schemas.MoneyIn {
        .init(amount: money.decimalString, currency: money.currency)
    }

    static func map(_ c: Components.Schemas.CategoryRefOut) -> CategoryRef? {
        Wire.uuid(c.id).map { CategoryRef(id: $0, key: c.key, name: c.name, group: c.group) }
    }

    static func map(_ t: Components.Schemas.LedgerTxnOut) -> LedgerTransaction? {
        guard let id = Wire.uuid(t.id), let account = Wire.uuid(t.accountId),
            let amount = LiveConnectivityAPI.money(t.amount)
        else { return nil }
        return LedgerTransaction(
            id: id, accountId: account, postedOn: t.postedOn.flatMap(Wire.day), authorizedAt: t.authorizedAt,
            amount: amount, description: t.description, merchantKey: t.merchantKey, merchantName: t.merchantName,
            version: t.version, category: t.category.flatMap(map), splitCount: t.splitCount,
            step: t.step.flatMap { LedgerStep(rawValue: $0.rawValue) }, estimate: t.estimate,
            needsReview: t.needsReview, tags: t.tags, note: t.note, excluded: t.excluded,
            transferId: t.transferId.flatMap(Wire.uuid))
    }

    static func map(_ d: Components.Schemas.LedgerTxnDetail) -> LedgerDetail? {
        guard let transaction = map(d.transaction) else { return nil }
        return LedgerDetail(
            transaction: transaction, why: d.why,
            splits: d.splits.compactMap { s in
                guard let category = map(s.category), let amount = LiveConnectivityAPI.money(s.amount) else {
                    return nil
                }
                return LedgerSplit(category: category, amount: amount, memo: s.memo)
            },
            transfers: d.transfers.compactMap { x in
                guard let id = Wire.uuid(x.transferId), let other = map(x.other) else { return nil }
                return TransferSide(id: id, linked: x.status.rawValue == "linked", other: other, fxRate: x.fxRate)
            },
            similarCount: d.similarCount)
    }

    static func map(_ r: Components.Schemas.EditResultOut) -> LedgerEditResult {
        LedgerEditResult(editId: r.editId.flatMap(Wire.uuid), changed: r.changed, skipped: r.skipped)
    }
}
