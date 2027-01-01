import Foundation

// Bank connections, accounts and the Connection Health Center (spec M1.1 §7). These mirror the
// server's read models: the server computes statuses, staleness and the balance at risk (with FX)
// in its engines, and the app only shows them. Amounts stay exact `Money`.

public enum AccountStatus: String, Sendable, Codable, Hashable {
    case syncing, synced, needsAttention = "needs_attention", disconnected, manual
}

public enum ConnectionStatus: String, Sendable, Codable, Hashable {
    case healthy, degraded, needsReauth = "needs_reauth", broken, disabled

    public var needsAttention: Bool { self != .healthy }
}

public enum RepairKind: String, Sendable, Codable, Hashable {
    case retry, relink, importFallback = "import_fallback", contactInstitution = "contact_institution"
}

public struct RepairAction: Sendable, Codable, Hashable {
    public var kind: RepairKind
    /// Plain words from the server, never a raw provider message.
    public var reason: String

    public init(kind: RepairKind, reason: String) {
        self.kind = kind
        self.reason = reason
    }
}

public struct AccountSummary: Sendable, Codable, Hashable, Identifiable {
    public var id: UUID
    public var name: String
    public var nickname: String?
    public var kind: String
    /// "TFSA", "RESP", ...: only investment and GIC accounts have one (spec M1.4 §3.1).
    public var registeredPlan: String?
    public var isLiability: Bool
    public var currency: String
    public var balance: Money?
    public var balanceAsOf: Date?
    public var stale: Bool
    public var status: AccountStatus
    public var hidden: Bool
    public var connectionIds: [UUID]

    public init(
        id: UUID, name: String, nickname: String? = nil, kind: String, isLiability: Bool,
        currency: String, balance: Money?, balanceAsOf: Date?, stale: Bool, status: AccountStatus,
        hidden: Bool = false, connectionIds: [UUID] = [], registeredPlan: String? = nil
    ) {
        self.id = id
        self.name = name
        self.nickname = nickname
        self.kind = kind
        self.registeredPlan = registeredPlan
        self.isLiability = isLiability
        self.currency = currency
        self.balance = balance
        self.balanceAsOf = balanceAsOf
        self.stale = stale
        self.status = status
        self.hidden = hidden
        self.connectionIds = connectionIds
    }

    public var displayName: String { nickname ?? name }
}

public struct AccountRoute: Sendable, Codable, Hashable {
    public var connectionId: UUID
    public var adapter: String
    /// The earliest transaction the provider can return (FR-004).
    public var historyFrom: Date?

    public init(connectionId: UUID, adapter: String, historyFrom: Date?) {
        self.connectionId = connectionId
        self.adapter = adapter
        self.historyFrom = historyFrom
    }
}

public struct Finding: Sendable, Codable, Hashable, Identifiable {
    public var id: UUID
    public var check: String
    public var fixable: Bool

    public init(id: UUID, check: String, fixable: Bool) {
        self.id = id
        self.check = check
        self.fixable = fixable
    }
}

public struct AccountDetail: Sendable, Codable, Hashable {
    public var account: AccountSummary
    public var routes: [AccountRoute]
    public var findings: [Finding]

    public init(account: AccountSummary, routes: [AccountRoute], findings: [Finding]) {
        self.account = account
        self.routes = routes
        self.findings = findings
    }

    /// The bank describes the account in a way the server doesn't know, so its type is a guess
    /// until someone confirms or changes it (spec M1.4 §3.1).
    public var typeIsGuessed: Bool { findings.contains { $0.check == "unmapped_subtype" } }

    public var historyFrom: Date? { routes.compactMap(\.historyFrom).min() }

    /// Manual and statement-imported accounts: the person keeps the balance current
    /// ("Update balance", "Import a statement").
    public var takesManualBalance: Bool {
        account.status == .manual || (!routes.isEmpty && routes.allSatisfy { $0.adapter == "file" })
    }
}

public struct BankTransaction: Sendable, Codable, Hashable, Identifiable {
    public enum Review: String, Sendable, Codable, Hashable { case pending, confirmed, dismissed }

    public var id: UUID
    public var postedOn: Date?  // a calendar day (midnight UTC); nil while pending
    public var authorizedAt: Date?
    public var pending: Bool
    public var amount: Money
    public var description: String
    /// Set when this row may duplicate another one (spec Q4: held out of totals until decided).
    public var duplicateReviewId: UUID?
    public var duplicateStatus: Review?

    public init(
        id: UUID, postedOn: Date?, authorizedAt: Date? = nil, pending: Bool, amount: Money,
        description: String, duplicateReviewId: UUID? = nil, duplicateStatus: Review? = nil
    ) {
        self.id = id
        self.postedOn = postedOn
        self.authorizedAt = authorizedAt
        self.pending = pending
        self.amount = amount
        self.description = description
        self.duplicateReviewId = duplicateReviewId
        self.duplicateStatus = duplicateStatus
    }

    public var needsDuplicateDecision: Bool { duplicateReviewId != nil && duplicateStatus == .pending }
}

public struct TransactionPage: Sendable, Codable, Hashable {
    public var transactions: [BankTransaction]
    public var nextCursor: String?

    public init(transactions: [BankTransaction], nextCursor: String?) {
        self.transactions = transactions
        self.nextCursor = nextCursor
    }
}

public struct ConnectionSummary: Sendable, Codable, Hashable, Identifiable {
    public var id: UUID
    public var institutionName: String?
    public var adapter: String
    public var displayName: String?
    public var status: ConnectionStatus
    public var statusSince: Date
    public var lastSuccessAt: Date?
    public var syncing: Bool
    public var accountIds: [UUID]
    public var balanceAtRisk: Money
    public var repair: RepairAction?

    public init(
        id: UUID, institutionName: String?, adapter: String, displayName: String? = nil,
        status: ConnectionStatus, statusSince: Date, lastSuccessAt: Date?, syncing: Bool = false,
        accountIds: [UUID], balanceAtRisk: Money, repair: RepairAction?
    ) {
        self.id = id
        self.institutionName = institutionName
        self.adapter = adapter
        self.displayName = displayName
        self.status = status
        self.statusSince = statusSince
        self.lastSuccessAt = lastSuccessAt
        self.syncing = syncing
        self.accountIds = accountIds
        self.balanceAtRisk = balanceAtRisk
        self.repair = repair
    }

    public var title: String { displayName ?? institutionName ?? adapter.capitalized }

    /// The route, in plain words ("Plaid", "Statement import").
    public var routeName: String {
        switch adapter {
        case "plaid": "Plaid"
        case "flinks": "Flinks"
        case "file": String(localized: "Statement import")
        case "email": String(localized: "Bank alert emails")
        case "wallet": String(localized: "Apple Wallet")
        case "fixture": String(localized: "Sample data")
        default: adapter.capitalized
        }
    }
}

public struct HealthCenter: Sendable, Codable, Hashable {
    public var connections: [ConnectionSummary]
    public var needsAttention: Int
    public var balanceAtRisk: Money
    public var asOf: Date

    public init(connections: [ConnectionSummary], needsAttention: Int, balanceAtRisk: Money, asOf: Date) {
        self.connections = connections
        self.needsAttention = needsAttention
        self.balanceAtRisk = balanceAtRisk
        self.asOf = asOf
    }

    public var attention: [ConnectionSummary] { connections.filter(\.status.needsAttention) }
    public var healthy: [ConnectionSummary] { connections.filter { !$0.status.needsAttention } }
}

public struct SyncRunSummary: Sendable, Codable, Hashable, Identifiable {
    public var id: UUID
    public var trigger: String
    public var startedAt: Date
    public var outcome: String?
    public var errorCode: String?

    public init(id: UUID, trigger: String, startedAt: Date, outcome: String?, errorCode: String?) {
        self.id = id
        self.trigger = trigger
        self.startedAt = startedAt
        self.outcome = outcome
        self.errorCode = errorCode
    }
}

public struct InstitutionNotice: Sendable, Codable, Hashable, Identifiable {
    public var id: UUID
    public var severity: String
    public var title: String
    public var body: String

    public init(id: UUID, severity: String, title: String, body: String) {
        self.id = id
        self.severity = severity
        self.title = title
        self.body = body
    }
}

public struct ConnectionDetail: Sendable, Codable, Hashable {
    public var connection: ConnectionSummary
    public var runs: [SyncRunSummary]
    public var notices: [InstitutionNotice]

    public init(connection: ConnectionSummary, runs: [SyncRunSummary], notices: [InstitutionNotice]) {
        self.connection = connection
        self.runs = runs
        self.notices = notices
    }
}

public enum ConnectivityError: Error, Equatable {
    case signedOut
    /// 429 inside the adapter's minimum refresh interval.
    case tooSoon(retryAfterSeconds: Int?)
    case notFound
    case forbidden
    case server(status: Int)
}

/// The accounts and connections API (`/v1/accounts`, `/v1/connections`); tests substitute a fake.
/// Every write takes an idempotency key that stays the same across retries of one attempt.
public protocol ConnectivityAPI: Sendable {
    func accounts() async throws -> [AccountSummary]
    func account(_ id: UUID) async throws -> AccountDetail
    func transactions(account: UUID, before cursor: String?) async throws -> TransactionPage
    func healthCenter() async throws -> HealthCenter
    func connection(_ id: UUID) async throws -> ConnectionDetail
    /// App open: the server queues a sync only for connections due for one.
    func refreshAll(idempotencyKey: String) async throws
    func refresh(connection: UUID, idempotencyKey: String) async throws
    func repair(connection: UUID, idempotencyKey: String) async throws -> RepairAction
    func decideDuplicate(review: UUID, confirm: Bool, idempotencyKey: String) async throws
    /// The household's own name for an account; nil goes back to the name it was created with.
    func rename(account: UUID, to nickname: String?, idempotencyKey: String) async throws
    /// What the account is; `plan` nil means it is no registered plan. A sync never changes it back.
    func setType(account: UUID, kind: String, plan: String?, idempotencyKey: String) async throws
    /// The server's guess is right.
    func confirmType(account: UUID, idempotencyKey: String) async throws
}

extension Money {
    /// Formatted for display with the currency symbol, from the exact Decimal (never Double).
    public func formatted(locale: Locale = Locale(identifier: "en_CA")) -> String {
        decimal.formatted(.currency(code: currency).locale(locale))
    }

    /// Scale for a currency code when the server sends a decimal string (ISO 4217).
    public static func minorUnits(for code: String) -> Int {
        switch code {
        case "JPY", "KRW", "CLP", "ISK", "VND": 0
        case "BHD", "KWD", "OMR", "JOD", "TND", "IQD", "LYD": 3
        default: 2
        }
    }

    /// Parse the API's `{amount, currency}` pair, choosing the scale from the currency.
    public static func api(amount: String, currency: String) -> Money? {
        try? Money(decimalString: amount, currency: currency, scale: minorUnits(for: currency))
    }
}
