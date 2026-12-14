import Foundation

/// One page of `GET /v1/sync`, mapped to app models (spec M0.7 §3.3, §4.4).
public struct SyncPage: Sendable, Equatable {
    public var cursor: String
    public var hasMore: Bool
    public var households: [Household] = []
    public var persons: [Person] = []
    public var currencies: [CurrencyInfo] = []
    public var fxRates: [FxRate] = []
    public var accounts: [Account] = []
    public var deletedHouseholds: [UUID] = []
    public var deletedPersons: [UUID] = []
    public var deletedAccounts: [UUID] = []

    public init(cursor: String, hasMore: Bool) {
        self.cursor = cursor
        self.hasMore = hasMore
    }
}

public enum SyncError: Error, Equatable {
    /// 410: drop the cache and start again without a cursor.
    case resetRequired
    case signedOut
    /// 409 household_required: a new user has no household yet (or several and none selected).
    case householdRequired
    case server(status: Int)
}

/// The seam DGStore's sync engine uses; tests substitute a fake.
public protocol SyncAPI: Sendable {
    func page(since cursor: String?, limit: Int) async throws -> SyncPage
}

/// Creating the first household after sign-in (`POST /v1/households`); tests substitute a fake.
public protocol HouseholdAPI: Sendable {
    /// `idempotencyKey` stays the same across retries of one attempt, so a retry never creates two.
    func create(name: String, myDisplayName: String?, idempotencyKey: String) async throws
}

public enum HouseholdError: Error, Equatable {
    case signedOut
    case server(status: Int)
}
