import Foundation

// Budgets (spec M1.9 §5 and §7). Every number is worked out by the server from the ledger as it is
// now; the app shows them and sends back what the person planned. Money spent is positive here,
// unlike a transaction's amount.

public enum BudgetKind: String, Sendable, Codable, Hashable, CaseIterable {
    case monthly, quarterly, annual, biweekly, semimonthly, event
}

public enum BudgetStatus: String, Sendable, Codable, Hashable {
    case onTrack = "on_track"
    case near
    case headingOver = "heading_over"
    case over
}

/// What moves to the next period, at most `cap` either way.
public struct BudgetCarry: Sendable, Codable, Hashable {
    public enum Rollover: String, Sendable, Codable, Hashable, CaseIterable {
        case none, unused, overspent, both
    }

    public var rollover: Rollover
    public var cap: Money?

    public init(rollover: Rollover = .none, cap: Money? = nil) {
        self.rollover = rollover
        self.cap = cap
    }
}

/// One line, Everything else, or the whole budget, in one period.
public struct BudgetFigures: Sendable, Codable, Hashable {
    public var planned: Money
    public var carriedIn: Money
    public var available: Money
    public var spent: Money
    /// Not in `spent`, but in `projected`.
    public var pending: Money
    public var remaining: Money
    /// nil when nothing is available.
    public var usedPercent: Int?
    /// At the end of the period; nil without history to go by.
    public var projected: Money?
    public var status: BudgetStatus

    public init(
        planned: Money, carriedIn: Money, available: Money, spent: Money, pending: Money, remaining: Money,
        usedPercent: Int?, projected: Money?, status: BudgetStatus
    ) {
        self.planned = planned
        self.carriedIn = carriedIn
        self.available = available
        self.spent = spent
        self.pending = pending
        self.remaining = remaining
        self.usedPercent = usedPercent
        self.projected = projected
        self.status = status
    }
}

public struct BudgetLine: Sendable, Codable, Hashable, Identifiable {
    public var id: UUID
    /// nil: it goes by its category's name.
    public var name: String?
    public var categoryIds: [UUID]
    public var carry: BudgetCarry
    public var figures: BudgetFigures

    public init(id: UUID, name: String?, categoryIds: [UUID], carry: BudgetCarry, figures: BudgetFigures) {
        self.id = id
        self.name = name
        self.categoryIds = categoryIds
        self.carry = carry
        self.figures = figures
    }
}

/// Which transactions a budget looks at. Empty means all spending.
public struct BudgetFilter: Sendable, Codable, Hashable {
    public var accountIds: [UUID]
    public var tags: [String]
    public var merchantKeys: [String]
    public var withoutTags: [String]
    /// Count business and rental too.
    public var business: Bool
    /// Count only what someone adds.
    public var byHand: Bool

    public init(
        accountIds: [UUID] = [], tags: [String] = [], merchantKeys: [String] = [], withoutTags: [String] = [],
        business: Bool = false, byHand: Bool = false
    ) {
        self.accountIds = accountIds
        self.tags = tags
        self.merchantKeys = merchantKeys
        self.withoutTags = withoutTags
        self.business = business
        self.byHand = byHand
    }
}

public struct BudgetPeriod: Sendable, Codable, Hashable, Identifiable {
    public var start: Date  // calendar days (midnight UTC)
    public var end: Date
    public var days: Int
    public var daysElapsed: Int
    public var total: BudgetFigures
    public var lines: [BudgetLine]
    public var everythingElse: BudgetFigures
    public var everythingElseCarry: BudgetCarry
    /// Earlier periods the projection rests on.
    public var historyPeriods: Int
    public var earlyEstimate: Bool
    public var unsortedCount: Int
    public var unsorted: Money

    public var id: Date { start }

    public init(
        start: Date, end: Date, days: Int, daysElapsed: Int, total: BudgetFigures, lines: [BudgetLine],
        everythingElse: BudgetFigures, everythingElseCarry: BudgetCarry = BudgetCarry(), historyPeriods: Int = 0,
        earlyEstimate: Bool = false, unsortedCount: Int = 0, unsorted: Money
    ) {
        self.start = start
        self.end = end
        self.days = days
        self.daysElapsed = daysElapsed
        self.total = total
        self.lines = lines
        self.everythingElse = everythingElse
        self.everythingElseCarry = everythingElseCarry
        self.historyPeriods = historyPeriods
        self.earlyEstimate = earlyEstimate
        self.unsortedCount = unsortedCount
        self.unsorted = unsorted
    }
}

public struct Budget: Sendable, Codable, Hashable, Identifiable {
    public var id: UUID
    public var name: String
    public var kind: BudgetKind
    public var startOn: Date
    public var endOn: Date?
    public var secondDay: Int?
    public var onHome: Bool
    public var archived: Bool
    /// Sent back with a change of plan, so one made meanwhile is never overwritten.
    public var version: Int
    public var thresholds: [Int]
    public var filter: BudgetFilter
    public var period: BudgetPeriod
    /// Transactions without an exchange rate. They are in no number here.
    public var unconvertedCount: Int

    public init(
        id: UUID, name: String, kind: BudgetKind, startOn: Date, endOn: Date? = nil, secondDay: Int? = nil,
        onHome: Bool = false, archived: Bool = false, version: Int = 1, thresholds: [Int] = [80, 100],
        filter: BudgetFilter = BudgetFilter(), period: BudgetPeriod, unconvertedCount: Int = 0
    ) {
        self.id = id
        self.name = name
        self.kind = kind
        self.startOn = startOn
        self.endOn = endOn
        self.secondDay = secondDay
        self.onHome = onHome
        self.archived = archived
        self.version = version
        self.thresholds = thresholds
        self.filter = filter
        self.period = period
        self.unconvertedCount = unconvertedCount
    }
}

/// A part of a budget whose transactions can be listed.
public enum BudgetPart: Sendable, Hashable {
    case all
    case line(UUID)
    case everythingElse
}

public struct BudgetTransaction: Sendable, Codable, Hashable, Identifiable {
    public var transaction: LedgerTransaction
    /// What the budget counts of it.
    public var counted: Money
    /// Someone added it or moved it here.
    public var byHand: Bool
    public var id: UUID { transaction.id }

    public init(transaction: LedgerTransaction, counted: Money, byHand: Bool = false) {
        self.transaction = transaction
        self.counted = counted
        self.byHand = byHand
    }
}

public struct BudgetTransactionPage: Sendable, Codable, Hashable {
    public var transactions: [BudgetTransaction]
    public var total: Int
    public var nextOffset: Int?

    public init(transactions: [BudgetTransaction], total: Int, nextOffset: Int? = nil) {
        self.transactions = transactions
        self.total = total
        self.nextOffset = nextOffset
    }
}

/// One budget as a transaction's page shows it: does the transaction count there?
public struct CountsIn: Sendable, Codable, Hashable, Identifiable {
    public enum Choice: String, Sendable, Codable, Hashable { case added, removed }

    public var id: UUID  // the budget
    public var name: String
    /// nil: not in this budget.
    public var counted: Money?
    public var periodStart: Date?
    /// What someone chose by hand; nil: the plan decides.
    public var choice: Choice?

    public init(id: UUID, name: String, counted: Money?, periodStart: Date?, choice: Choice? = nil) {
        self.id = id
        self.name = name
        self.counted = counted
        self.periodStart = periodStart
        self.choice = choice
    }
}

/// The usual month, to start a budget from.
public struct BudgetSuggestions: Sendable, Codable, Hashable {
    public struct Usual: Sendable, Codable, Hashable {
        public var categoryId: UUID
        public var amount: Money

        public init(categoryId: UUID, amount: Money) {
            self.categoryId = categoryId
            self.amount = amount
        }
    }

    /// Full months it rests on; 0: no history yet.
    public var months: Int
    public var total: Money
    public var categories: [Usual]

    public init(months: Int, total: Money, categories: [Usual]) {
        self.months = months
        self.total = total
        self.categories = categories
    }
}

// MARK: what is sent

public struct BudgetLineDraft: Sendable, Hashable {
    /// Of a line to keep, so what rolled over follows it; nil for a new one.
    public var id: UUID?
    public var name: String?
    public var categoryIds: [UUID]
    public var planned: Money
    public var carry: BudgetCarry

    public init(id: UUID?, name: String?, categoryIds: [UUID], planned: Money, carry: BudgetCarry = BudgetCarry()) {
        self.id = id
        self.name = name
        self.categoryIds = categoryIds
        self.planned = planned
        self.carry = carry
    }
}

public struct BudgetPlanDraft: Sendable, Hashable {
    public var total: Money
    public var lines: [BudgetLineDraft]
    public var filter: BudgetFilter
    public var thresholds: [Int]
    public var everythingElse: BudgetCarry

    public init(
        total: Money, lines: [BudgetLineDraft], filter: BudgetFilter = BudgetFilter(), thresholds: [Int] = [80, 100],
        everythingElse: BudgetCarry = BudgetCarry()
    ) {
        self.total = total
        self.lines = lines
        self.filter = filter
        self.thresholds = thresholds
        self.everythingElse = everythingElse
    }
}

public struct NewBudget: Sendable, Hashable {
    public var name: String
    public var kind: BudgetKind
    public var startOn: Date
    public var endOn: Date?
    public var secondDay: Int?
    public var onHome: Bool
    public var plan: BudgetPlanDraft

    public init(
        name: String, kind: BudgetKind, startOn: Date, endOn: Date? = nil, secondDay: Int? = nil, onHome: Bool = false,
        plan: BudgetPlanDraft
    ) {
        self.name = name
        self.kind = kind
        self.startOn = startOn
        self.endOn = endOn
        self.secondDay = secondDay
        self.onHome = onHome
        self.plan = plan
    }
}

/// When a change of plan starts. Periods before it keep the plan they had.
public enum BudgetApplies: String, Sendable, Hashable, CaseIterable {
    case fromThisPeriod = "from_this_period"
    case thisPeriodOnly = "this_period_only"
    case fromNextPeriod = "from_next_period"
}

public struct BudgetSettings: Sendable, Hashable {
    public var name: String?
    public var onHome: Bool?
    public var archived: Bool?

    public init(name: String? = nil, onHome: Bool? = nil, archived: Bool? = nil) {
        self.name = name
        self.onHome = onHome
        self.archived = archived
    }
}

/// `/v1/budgets`. It throws `LedgerError`, like the transactions it reads. Each `key` makes a
/// write safe to repeat. `on` is any day of the period; nil is today.
public protocol BudgetsAPI: Sendable {
    func budgets(archived: Bool) async throws -> [Budget]
    func budget(_ id: UUID, on day: Date?) async throws -> Budget
    /// The current period and the ones before it, newest first.
    func periods(_ id: UUID) async throws -> [BudgetPeriod]
    func transactions(
        _ id: UUID, on day: Date?, part: BudgetPart, offset: Int
    ) async throws -> BudgetTransactionPage
    func suggestions() async throws -> BudgetSuggestions

    func create(_ new: NewBudget, key: String) async throws -> Budget
    /// `version` is the one the person was looking at.
    func changePlan(
        _ id: UUID, version: Int, applies: BudgetApplies, _ plan: BudgetPlanDraft, key: String
    ) async throws -> Budget
    func update(_ id: UUID, _ settings: BudgetSettings, key: String) async throws -> Budget

    /// Every running budget, and whether the transaction counts in it.
    func countsIn(transaction: UUID) async throws -> [CountsIn]
    /// Add a transaction, in the period that has `day` when given, or take it out.
    func pick(_ id: UUID, transaction: UUID, included: Bool, countOn day: Date?, key: String) async throws
    /// Forget the choice: the plan decides again.
    func unpick(_ id: UUID, transaction: UUID, key: String) async throws
}
