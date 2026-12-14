import DGModels
import Foundation
import Testing

@testable import DGStore

/// A scripted server: returns queued pages or errors in order and records the cursors it saw.
actor FakeSyncAPI: SyncAPI {
    var script: [Result<SyncPage, SyncError>]
    private(set) var cursors: [String?] = []

    init(_ script: [Result<SyncPage, SyncError>]) {
        self.script = script
    }

    func page(since cursor: String?, limit: Int) async throws -> SyncPage {
        cursors.append(cursor)
        return try script.removeFirst().get()
    }
}

let rivera = Household(
    id: UUID(uuidString: "35E6EA90-19FB-53E4-8D2A-CCDFF6208FA2")!, name: "Rivera household",
    baseCurrency: "CAD", homeJurisdiction: "CA-ON")

func day(_ y: Int, _ m: Int, _ d: Int) -> Date {
    var cal = Calendar(identifier: .gregorian)
    cal.timeZone = TimeZone(identifier: "UTC")!
    return cal.date(from: DateComponents(year: y, month: m, day: d))!
}

func rate(_ text: String, on date: Date) -> FxRate {
    FxRate(base: "USD", quote: "CAD", asOf: date, rate: Decimal(string: text)!, source: "boc_valet")
}

@Suite struct SyncEngineTests {
    @Test func pagesUntilDoneAndKeepsTheLatestRate() async throws {
        var p1 = SyncPage(cursor: "c1", hasMore: true)
        p1.households = [rivera]
        p1.fxRates = [rate("1.3700", on: day(2026, 12, 10))]
        var p2 = SyncPage(cursor: "c2", hasMore: false)
        p2.fxRates = [rate("1.3712", on: day(2026, 12, 11))]
        let api = FakeSyncAPI([.success(p1), .success(p2)])
        let store = try CacheStore.inMemory()
        try await SyncEngine(api: api, store: store).sync()

        #expect(await api.cursors == [nil, "c1"])
        #expect(try store.cursor() == "c2")
        let home = try store.homeSnapshot()
        #expect(home.household?.name == "Rivera household")
        #expect(home.usdCad?.rate == Decimal(string: "1.3712"))
    }

    @Test func resetRequiredWipesAndResyncsFromScratch() async throws {
        let store = try CacheStore.inMemory()
        var old = SyncPage(cursor: "old", hasMore: false)
        old.accounts = [Account(id: UUID(), name: "Gone", kind: "chequing", currency: "CAD", status: "active")]
        try store.apply(old, at: Date())

        var fresh = SyncPage(cursor: "new", hasMore: false)
        fresh.households = [rivera]
        let api = FakeSyncAPI([.failure(.resetRequired), .success(fresh)])
        try await SyncEngine(api: api, store: store).sync()

        #expect(await api.cursors == ["old", nil])
        #expect(try store.homeSnapshot().accountCount == 0)
        #expect(try store.cursor() == "new")
    }

    @Test func deletesRemoveRows() async throws {
        let store = try CacheStore.inMemory()
        let id = UUID()
        var add = SyncPage(cursor: "a", hasMore: false)
        add.accounts = [Account(id: id, name: "Chequing", kind: "chequing", currency: "CAD", status: "active")]
        try store.apply(add, at: Date())
        var remove = SyncPage(cursor: "b", hasMore: false)
        remove.deletedAccounts = [id]
        try store.apply(remove, at: Date())
        #expect(try store.homeSnapshot().accountCount == 0)
    }

    @Test func aFailedPageKeepsTheOldCursorAndData() async throws {
        let store = try CacheStore.inMemory()
        var first = SyncPage(cursor: "c1", hasMore: false)
        first.households = [rivera]
        try store.apply(first, at: Date())
        let api = FakeSyncAPI([.failure(.server(status: 503))])
        await #expect(throws: SyncError.server(status: 503)) {
            try await SyncEngine(api: api, store: store).sync()
        }
        #expect(try store.cursor() == "c1")
        #expect(try store.homeSnapshot().household == rivera)
    }

    @Test func ratesAreStoredAsExactText() async throws {
        let store = try CacheStore.inMemory()
        var page = SyncPage(cursor: "c", hasMore: false)
        page.fxRates = [rate("1.3712345678", on: day(2026, 12, 11))]
        try store.apply(page, at: Date())
        #expect(try store.homeSnapshot().usdCad?.rate == Decimal(string: "1.3712345678"))
    }
}
