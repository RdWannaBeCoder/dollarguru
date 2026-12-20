import DGModels
import Foundation
import GRDB

/// The app's read cache (ADR-013, spec M0.7 §4.4): a GRDB database in the App Group container
/// with Data Protection `complete`, filled only from `/v1/sync`. The server stays authoritative;
/// wiping this file loses nothing.
public final class CacheStore: Sendable {
    let writer: any DatabaseWriter

    /// Opens (or creates) the cache at `url` with file protection `complete`.
    public static func open(at url: URL) throws -> CacheStore {
        try FileManager.default.createDirectory(
            at: url.deletingLastPathComponent(), withIntermediateDirectories: true,
            attributes: [.protectionKey: FileProtectionType.complete])
        var config = Configuration()
        config.prepareDatabase { db in
            // Deleted rows are zeroed on disk, not just unlinked.
            try db.execute(sql: "PRAGMA secure_delete = ON")
        }
        let pool = try DatabasePool(path: url.path, configuration: config)
        try FileManager.default.setAttributes(
            [.protectionKey: FileProtectionType.complete], ofItemAtPath: url.path)
        return try CacheStore(writer: pool)
    }

    /// An in-memory cache for previews and tests.
    public static func inMemory() throws -> CacheStore {
        try CacheStore(writer: DatabaseQueue())
    }

    init(writer: any DatabaseWriter) throws {
        self.writer = writer
        try Self.migrator.migrate(writer)
    }

    /// Bump `schemaVersion` with any table change: the app then wipes and resyncs.
    static let schemaVersion = 2

    static var migrator: DatabaseMigrator {
        var m = DatabaseMigrator()
        m.eraseDatabaseOnSchemaChange = true  // a cache: rebuilding from the server is always safe
        m.registerMigration("v1") { db in
            try db.create(table: "household") { t in
                t.primaryKey("id", .text)
                t.column("name", .text).notNull()
                t.column("baseCurrency", .text).notNull()
                t.column("homeJurisdiction", .text).notNull()
            }
            try db.create(table: "person") { t in
                t.primaryKey("id", .text)
                t.column("displayName", .text).notNull()
                t.column("relationship", .text).notNull()
                t.column("userId", .text)
            }
            try db.create(table: "currency") { t in
                t.primaryKey("code", .text)
                t.column("name", .text).notNull()
                t.column("minorUnits", .integer).notNull()
            }
            // Rates are stored as their exact decimal text, never REAL.
            try db.create(table: "fxRate") { t in
                t.column("base", .text).notNull()
                t.column("quote", .text).notNull()
                t.column("asOf", .date).notNull()
                t.column("rate", .text).notNull()
                t.column("source", .text).notNull()
                t.primaryKey(["base", "quote", "asOf", "source"])
            }
            try db.create(table: "account") { t in
                t.primaryKey("id", .text)
                t.column("name", .text).notNull()
                t.column("kind", .text).notNull()
                t.column("currency", .text).notNull()
                t.column("status", .text).notNull()
            }
            try db.create(table: "syncState") { t in
                t.primaryKey("singleton", .integer).check { $0 == 1 }
                t.column("cursor", .text)
                t.column("lastSynced", .datetime)
            }
        }
        // M1.1: the last answer of each read endpoint (accounts, Health Center, account and
        // connection detail), so those screens open offline. JSON of app models, keyed by screen.
        m.registerMigration("v2") { db in
            try db.create(table: "readModel") { t in
                t.primaryKey("key", .text)
                t.column("json", .blob).notNull()
                t.column("savedAt", .datetime).notNull()
            }
        }
        return m
    }
}
