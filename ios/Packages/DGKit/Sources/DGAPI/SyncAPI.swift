import DGModels
import Foundation
import OpenAPIRuntime

public struct LiveSyncAPI: SyncAPI {
    private let client: Client

    public init(client: Client) {
        self.client = client
    }

    public func page(since cursor: String?, limit: Int) async throws -> SyncPage {
        let output = try await client.sync(query: .init(since: cursor, limit: limit))
        switch output {
        case .ok(let ok):
            return try Self.map(ok.body.json)
        case .gone:
            throw SyncError.resetRequired
        case .unauthorized:
            throw SyncError.signedOut
        case .conflict:
            throw SyncError.householdRequired
        case .badRequest:
            throw SyncError.resetRequired  // a cursor this server never issued: start over
        default:
            throw SyncError.server(status: 0)
        }
    }

    static func map(_ body: Components.Schemas.SyncResponse) throws -> SyncPage {
        var page = SyncPage(cursor: body.cursor, hasMore: body.hasMore)
        let c = body.changes
        page.households = (c.household ?? []).compactMap { h in
            guard let id = Wire.uuid(h.id) else { return nil }
            return Household(
                id: id, name: h.name, baseCurrency: h.baseCurrency, homeJurisdiction: h.homeJurisdiction)
        }
        page.persons = (c.person ?? []).compactMap { p in
            guard let id = Wire.uuid(p.id) else { return nil }
            return Person(
                id: id, displayName: p.displayName, relationship: p.relationship,
                userId: p.userId.flatMap(Wire.uuid))
        }
        page.currencies = (c.currency ?? []).map {
            CurrencyInfo(code: $0.code, name: $0.name, minorUnits: $0.minorUnits)
        }
        page.fxRates = (c.fxRate ?? []).compactMap { r in
            guard let day = Wire.day(r.asOf), let rate = FxRate.parseRate(r.rate) else { return nil }
            return FxRate(base: r.base, quote: r.quote, asOf: day, rate: rate, source: r.source)
        }
        page.accounts = (c.account ?? []).compactMap { a in
            guard let id = Wire.uuid(a.id) else { return nil }
            return Account(id: id, name: a.name, kind: a.kind, currency: a.currency, status: a.status)
        }
        let d = body.deletes
        page.deletedHouseholds = Wire.ids(d.household)
        page.deletedPersons = Wire.ids(d.person)
        page.deletedAccounts = Wire.ids(d.account)
        return page
    }
}

/// Tolerant converters: the generator maps `format: uuid` / `format: date` to either Foundation
/// types or String depending on its version, and these overloads accept both.
enum Wire {
    static func uuid(_ s: String) -> UUID? { UUID(uuidString: s) }
    static func uuid(_ u: UUID) -> UUID? { u }

    static func day(_ d: Date) -> Date? { d }
    static func day(_ s: String) -> Date? {
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = TimeZone(identifier: "UTC") ?? .gmt
        let parts = s.split(separator: "-").compactMap { Int($0) }
        guard parts.count == 3 else { return nil }
        return cal.date(from: DateComponents(year: parts[0], month: parts[1], day: parts[2]))
    }

    static func ids(_ keys: [Components.Schemas.SyncKey]?) -> [UUID] {
        (keys ?? []).compactMap { $0.id.flatMap(UUID.init(uuidString:)) }
    }
}
