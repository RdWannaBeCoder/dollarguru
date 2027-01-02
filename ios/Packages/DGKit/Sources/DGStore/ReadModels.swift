import DGModels
import Foundation
import GRDB

struct ReadModelRow: Codable, FetchableRecord, PersistableRecord {
    static let databaseTableName = "readModel"
    var key: String
    var json: Data
    var savedAt: Date
}

/// A read model as last fetched, and when.
public struct Saved<Value: Sendable>: Sendable {
    public var value: Value
    public var savedAt: Date
}

extension CacheStore {
    public enum ReadModelKey {
        public static let accounts = "accounts"
        public static let healthCenter = "health-center"
        public static func account(_ id: UUID) -> String { "account:\(id.uuidString)" }
        public static func transactions(_ id: UUID) -> String { "transactions:\(id.uuidString)" }
        public static func connection(_ id: UUID) -> String { "connection:\(id.uuidString)" }
        // M1.8: the newest page of each Transactions filter, opened transactions, and Review.
        public static func ledger(_ view: LedgerQuery.View) -> String { "ledger:\(view.rawValue)" }
        public static func ledgerDetail(_ id: UUID) -> String { "ledger-txn:\(id.uuidString)" }
        public static func ledgerHistory(_ id: UUID) -> String { "ledger-history:\(id.uuidString)" }
        public static let review = "review"
        public static let rules = "rules"
        public static let categories = "categories"
        public static let activity = "activity"
        public static let claudeSuggestions = "claude-suggestions"
        // M1.9: the running budgets, each opened one in its current period, and its past periods.
        public static let budgets = "budgets"
        public static func budget(_ id: UUID) -> String { "budget:\(id.uuidString)" }
        public static func budgetPeriods(_ id: UUID) -> String { "budget-periods:\(id.uuidString)" }
    }

    /// Keep the server's answer so the screen opens offline. Amounts are encoded as their exact
    /// minor units (Money is Codable through Int64), never as Double.
    public func save(_ value: some Encodable & Sendable, as key: String, at now: Date) throws {
        let json = try JSONEncoder.cache.encode(value)
        try writer.write { db in try ReadModelRow(key: key, json: json, savedAt: now).upsert(db) }
    }

    public func load<Value: Decodable & Sendable>(_ type: Value.Type, key: String) throws -> Saved<Value>? {
        guard let row = try writer.read({ db in try ReadModelRow.fetchOne(db, key: key) }) else { return nil }
        // A model that no longer decodes (the app changed) is just a cache miss.
        guard let value = try? JSONDecoder.cache.decode(type, from: row.json) else { return nil }
        return Saved(value: value, savedAt: row.savedAt)
    }
}

extension JSONEncoder {
    fileprivate static var cache: JSONEncoder {
        let e = JSONEncoder()
        e.dateEncodingStrategy = .iso8601
        return e
    }
}

extension JSONDecoder {
    fileprivate static var cache: JSONDecoder {
        let d = JSONDecoder()
        d.dateDecodingStrategy = .iso8601
        return d
    }
}
