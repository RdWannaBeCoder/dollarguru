import DGModels
import Foundation
import GRDB

extension CacheStore {
    /// Apply one page atomically: rows, deletes and the new cursor commit together, so a crash
    /// mid-sync never leaves a cursor ahead of the data (spec M0.7 §4.4).
    public func apply(_ page: SyncPage, at now: Date) throws {
        try writer.write { db in
            for h in page.households { try HouseholdRow(h).upsert(db) }
            for p in page.persons { try PersonRow(p).upsert(db) }
            for c in page.currencies { try CurrencyRow(c).upsert(db) }
            for r in page.fxRates { try FxRateRow(r).upsert(db) }
            for a in page.accounts { try AccountRow(a).upsert(db) }
            for id in page.deletedHouseholds { _ = try HouseholdRow.deleteOne(db, key: id.uuidString) }
            for id in page.deletedPersons { _ = try PersonRow.deleteOne(db, key: id.uuidString) }
            for id in page.deletedAccounts { _ = try AccountRow.deleteOne(db, key: id.uuidString) }
            try SyncStateRow(cursor: page.cursor, lastSynced: now).upsert(db)
        }
    }

    public func cursor() throws -> String? {
        try writer.read { db in try SyncStateRow.fetchOne(db)?.cursor }
    }

    /// Forget everything (410 from the server, or sign-out).
    public func wipe() throws {
        try writer.write { db in
            for table in ["household", "person", "currency", "fxRate", "account", "syncState", "readModel"] {
                try db.execute(sql: "DELETE FROM \(table)")
            }
        }
    }

    /// Everything Home needs, read in one consistent snapshot.
    public func homeSnapshot() throws -> HomeSnapshot {
        try writer.read { db in
            let household = try HouseholdRow.fetchOne(db)?.model
            let usdCad = try FxRateRow
                .filter(Column("base") == "USD" && Column("quote") == "CAD")
                .order(Column("asOf").desc)
                .fetchOne(db)?.model
            let accounts = try AccountRow.fetchCount(db)
            let state = try SyncStateRow.fetchOne(db)
            return HomeSnapshot(
                household: household, usdCad: usdCad, accountCount: accounts, lastSynced: state?.lastSynced)
        }
    }
}

/// Pulls pages until the server says there is no more (spec M0.7 §4.4). One sync at a time.
public actor SyncEngine {
    private let api: any SyncAPI
    private let store: CacheStore
    private let now: @Sendable () -> Date
    private var running: Task<Void, any Error>?
    public static let pageSize = 500

    public init(api: any SyncAPI, store: CacheStore, now: @escaping @Sendable () -> Date = Date.init) {
        self.api = api
        self.store = store
        self.now = now
    }

    /// Joins a sync already in flight instead of starting a second one.
    public func sync() async throws {
        if let running {
            return try await running.value
        }
        let task = Task { try await self.run() }
        running = task
        defer { running = nil }
        try await task.value
    }

    private func run() async throws {
        var cursor = try store.cursor()
        var resets = 0
        while true {
            let page: SyncPage
            do {
                page = try await api.page(since: cursor, limit: Self.pageSize)
            } catch SyncError.resetRequired where resets == 0 {
                resets += 1
                try store.wipe()
                cursor = nil
                continue
            }
            try store.apply(page, at: now())
            cursor = page.cursor
            if !page.hasMore { return }
        }
    }
}
