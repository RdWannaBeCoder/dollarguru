import Foundation

/// Rows the app caches from `GET /v1/sync` (spec M0.7 §3.3). Field names follow the API.

public struct Household: Sendable, Hashable, Codable, Identifiable {
    public var id: UUID
    public var name: String
    public var baseCurrency: String
    public var homeJurisdiction: String

    public init(id: UUID, name: String, baseCurrency: String, homeJurisdiction: String) {
        self.id = id
        self.name = name
        self.baseCurrency = baseCurrency
        self.homeJurisdiction = homeJurisdiction
    }
}

public struct Person: Sendable, Hashable, Codable, Identifiable {
    public var id: UUID
    public var displayName: String
    public var relationship: String
    public var userId: UUID?

    public init(id: UUID, displayName: String, relationship: String, userId: UUID?) {
        self.id = id
        self.displayName = displayName
        self.relationship = relationship
        self.userId = userId
    }
}

public struct CurrencyInfo: Sendable, Hashable, Codable, Identifiable {
    public var code: String
    public var name: String
    public var minorUnits: Int
    public var id: String { code }

    public init(code: String, name: String, minorUnits: Int) {
        self.code = code
        self.name = name
        self.minorUnits = minorUnits
    }
}

/// A Bank of Canada rate: 1 `base` = `rate` `quote` on `asOf`. Rates are Decimal parsed from the
/// API's string, never Double.
public struct FxRate: Sendable, Hashable, Codable {
    public var base: String
    public var quote: String
    public var asOf: Date  // a calendar day, stored as midnight UTC
    public var rate: Decimal
    public var source: String

    public init(base: String, quote: String, asOf: Date, rate: Decimal, source: String) {
        self.base = base
        self.quote = quote
        self.asOf = asOf
        self.rate = rate
        self.source = source
    }

    /// Exact parse of "1.3712000000"; nil for anything that is not a plain decimal.
    public static func parseRate(_ text: String) -> Decimal? {
        guard !text.isEmpty, text.allSatisfy({ $0.isASCIIDigit || $0 == "." }),
            text.filter({ $0 == "." }).count <= 1
        else { return nil }
        return Decimal(string: text, locale: Locale(identifier: "en_US_POSIX"))
    }
}

public struct Account: Sendable, Hashable, Codable, Identifiable {
    public var id: UUID
    public var name: String
    public var kind: String
    public var currency: String
    public var status: String

    public init(id: UUID, name: String, kind: String, currency: String, status: String) {
        self.id = id
        self.name = name
        self.kind = kind
        self.currency = currency
        self.status = status
    }
}

/// What Home shows: everything comes from the cache, so it renders offline.
public struct HomeSnapshot: Sendable, Equatable {
    public var household: Household?
    public var usdCad: FxRate?
    public var accountCount: Int
    public var lastSynced: Date?

    public init(household: Household?, usdCad: FxRate?, accountCount: Int, lastSynced: Date?) {
        self.household = household
        self.usdCad = usdCad
        self.accountCount = accountCount
        self.lastSynced = lastSynced
    }
}

public struct DeviceSummary: Sendable, Hashable, Identifiable {
    public var id: String
    public var name: String
    public var lastSeen: Date
    public var isThisDevice: Bool

    public init(id: String, name: String, lastSeen: Date, isThisDevice: Bool) {
        self.id = id
        self.name = name
        self.lastSeen = lastSeen
        self.isThisDevice = isThisDevice
    }
}
