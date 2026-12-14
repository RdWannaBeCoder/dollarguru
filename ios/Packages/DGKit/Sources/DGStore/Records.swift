import DGModels
import Foundation
import GRDB

// GRDB records: thin row mappings. Rates and money go through text, never Double.

struct HouseholdRow: Codable, FetchableRecord, PersistableRecord {
    static let databaseTableName = "household"
    var id: String
    var name: String
    var baseCurrency: String
    var homeJurisdiction: String

    init(_ h: Household) {
        id = h.id.uuidString
        name = h.name
        baseCurrency = h.baseCurrency
        homeJurisdiction = h.homeJurisdiction
    }

    var model: Household? {
        UUID(uuidString: id).map {
            Household(id: $0, name: name, baseCurrency: baseCurrency, homeJurisdiction: homeJurisdiction)
        }
    }
}

struct PersonRow: Codable, FetchableRecord, PersistableRecord {
    static let databaseTableName = "person"
    var id: String
    var displayName: String
    var relationship: String
    var userId: String?

    init(_ p: Person) {
        id = p.id.uuidString
        displayName = p.displayName
        relationship = p.relationship
        userId = p.userId?.uuidString
    }
}

struct CurrencyRow: Codable, FetchableRecord, PersistableRecord {
    static let databaseTableName = "currency"
    var code: String
    var name: String
    var minorUnits: Int

    init(_ c: CurrencyInfo) {
        code = c.code
        name = c.name
        minorUnits = c.minorUnits
    }
}

struct FxRateRow: Codable, FetchableRecord, PersistableRecord {
    static let databaseTableName = "fxRate"
    var base: String
    var quote: String
    var asOf: Date
    var rate: String
    var source: String

    init(_ r: FxRate) {
        base = r.base
        quote = r.quote
        asOf = r.asOf
        rate = "\(r.rate)"  // Decimal's description is its exact base-10 digits
        source = r.source
    }

    var model: FxRate? {
        FxRate.parseRate(rate).map { FxRate(base: base, quote: quote, asOf: asOf, rate: $0, source: source) }
    }
}

struct AccountRow: Codable, FetchableRecord, PersistableRecord {
    static let databaseTableName = "account"
    var id: String
    var name: String
    var kind: String
    var currency: String
    var status: String

    init(_ a: Account) {
        id = a.id.uuidString
        name = a.name
        kind = a.kind
        currency = a.currency
        status = a.status
    }
}

struct SyncStateRow: Codable, FetchableRecord, PersistableRecord {
    static let databaseTableName = "syncState"
    var singleton = 1
    var cursor: String?
    var lastSynced: Date?
}
