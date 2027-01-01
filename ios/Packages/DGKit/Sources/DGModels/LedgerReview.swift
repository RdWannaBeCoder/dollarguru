import Foundation

// Review, rules, activity and the Claude switch (spec M1.8 §3.4, §3.5, §3.8).

public struct ReviewTransaction: Sendable, Codable, Hashable, Identifiable {
    public var id: UUID
    public var accountId: UUID
    public var day: Date?
    public var amount: Money
    public var description: String

    public init(id: UUID, accountId: UUID, day: Date?, amount: Money, description: String) {
        self.id = id
        self.accountId = accountId
        self.day = day
        self.amount = amount
        self.description = description
    }
}

/// A possible other side of a transfer.
public struct ReviewCandidate: Sendable, Codable, Hashable, Identifiable {
    public var id: UUID  // the transfer
    public var other: ReviewTransaction

    public init(id: UUID, other: ReviewTransaction) {
        self.id = id
        self.other = other
    }
}

public struct ReviewCard: Sendable, Codable, Hashable, Identifiable {
    public enum Kind: String, Sendable, Codable, Hashable {
        /// Claude's suggestion.
        case suggestion
        case uncategorized
        /// It has a category, but something needs a look.
        case check
        case transfer
    }

    public var kind: Kind
    public var title: String
    public var merchantKey: String?
    public var direction: MoneyDirection
    public var count: Int
    public var total: Money
    /// Suggested or set now; nil: nothing yet.
    public var categoryId: UUID?
    /// Sent back with the decision, so it applies to exactly what was on the card.
    public var transactionIds: [UUID]
    public var samples: [ReviewTransaction]
    public var candidates: [ReviewCandidate]

    public init(
        kind: Kind, title: String, merchantKey: String?, direction: MoneyDirection, count: Int, total: Money,
        categoryId: UUID?, transactionIds: [UUID], samples: [ReviewTransaction], candidates: [ReviewCandidate] = []
    ) {
        self.kind = kind
        self.title = title
        self.merchantKey = merchantKey
        self.direction = direction
        self.count = count
        self.total = total
        self.categoryId = categoryId
        self.transactionIds = transactionIds
        self.samples = samples
        self.candidates = candidates
    }

    public var id: String { kind.rawValue + (transactionIds.first?.uuidString ?? title) }
}

public struct ReviewQueue: Sendable, Codable, Hashable {
    public var cards: [ReviewCard]
    public var transactionCount: Int

    public init(cards: [ReviewCard], transactionCount: Int) {
        self.cards = cards
        self.transactionCount = transactionCount
    }
}

/// When a rule applies; everything that is set must match.
public struct RuleConditions: Sendable, Codable, Hashable {
    public enum TextMatch: String, Sendable, Codable, Hashable, CaseIterable {
        case contains
        case startsWith = "starts_with"
        case equals
    }

    public struct Words: Sendable, Codable, Hashable {
        public var match: TextMatch
        public var value: String

        public init(match: TextMatch, value: String) {
            self.match = match
            self.value = value
        }
    }

    public var merchantKey: String?
    public var words: Words?
    /// Sizes without a sign, as exact decimal text in the transaction's own currency.
    public var minSize: String?
    public var maxSize: String?
    public var accountIds: [UUID]
    public var direction: MoneyDirection?
    public var firstDayOfMonth: Int?
    public var lastDayOfMonth: Int?

    public init(
        merchantKey: String? = nil, words: Words? = nil, minSize: String? = nil, maxSize: String? = nil,
        accountIds: [UUID] = [], direction: MoneyDirection? = nil, firstDayOfMonth: Int? = nil,
        lastDayOfMonth: Int? = nil
    ) {
        self.merchantKey = merchantKey
        self.words = words
        self.minSize = minSize
        self.maxSize = maxSize
        self.accountIds = accountIds
        self.direction = direction
        self.firstDayOfMonth = firstDayOfMonth
        self.lastDayOfMonth = lastDayOfMonth
    }

    public var isEmpty: Bool { self == RuleConditions() }
}

public struct RuleActions: Sendable, Codable, Hashable {
    public var categoryId: UUID?
    public var tags: [String]
    public var transfer: Bool
    public var exclude: Bool
    public var business: Bool

    public init(
        categoryId: UUID? = nil, tags: [String] = [], transfer: Bool = false, exclude: Bool = false,
        business: Bool = false
    ) {
        self.categoryId = categoryId
        self.tags = tags
        self.transfer = transfer
        self.exclude = exclude
        self.business = business
    }

    public var isEmpty: Bool { self == RuleActions() }
}

public struct LedgerRule: Sendable, Codable, Hashable, Identifiable {
    public enum Status: String, Sendable, Codable, Hashable { case proposed, active, disabled, dismissed }

    public var id: UUID
    public var name: String?
    /// The rule in one readable line.
    public var summary: String
    public var conditions: RuleConditions
    public var actions: RuleActions
    public var status: Status
    /// false: its category no longer exists, so it is skipped.
    public var usable: Bool
    public var hits: Int

    public init(
        id: UUID, name: String?, summary: String, conditions: RuleConditions, actions: RuleActions,
        status: Status = .active, usable: Bool = true, hits: Int = 0
    ) {
        self.id = id
        self.name = name
        self.summary = summary
        self.conditions = conditions
        self.actions = actions
        self.status = status
        self.usable = usable
        self.hits = hits
    }
}

/// A new rule, or an existing one's changed parts.
public struct RuleDraft: Sendable, Hashable {
    public var name: String
    public var conditions: RuleConditions
    public var actions: RuleActions
    public var applyToPast: Bool

    public init(
        name: String = "", conditions: RuleConditions = .init(), actions: RuleActions = .init(),
        applyToPast: Bool = false
    ) {
        self.name = name
        self.conditions = conditions
        self.actions = actions
        self.applyToPast = applyToPast
    }
}

/// What a rule would do to past transactions if it were tried first. Changes nothing.
public struct RulePreview: Sendable, Hashable {
    public struct Sample: Sendable, Hashable, Identifiable {
        public var transaction: ReviewTransaction
        public var changes: Bool
        public var id: UUID { transaction.id }

        public init(transaction: ReviewTransaction, changes: Bool) {
            self.transaction = transaction
            self.changes = changes
        }
    }

    public var matches: Int
    public var changes: Int
    public var decidedByYou: Int
    public var samples: [Sample]

    public init(matches: Int, changes: Int, decidedByYou: Int, samples: [Sample]) {
        self.matches = matches
        self.changes = changes
        self.decidedByYou = decidedByYou
        self.samples = samples
    }
}

/// One line of the activity log.
public struct ActivityEntry: Sendable, Codable, Hashable, Identifiable {
    public var id: UUID
    public var by: String?
    public var action: String
    public var transactions: Int
    public var at: Date
    public var undone: Bool
    public var canUndo: Bool

    public init(
        id: UUID, by: String?, action: String, transactions: Int, at: Date, undone: Bool = false,
        canUndo: Bool = false
    ) {
        self.id = id
        self.by = by
        self.action = action
        self.transactions = transactions
        self.at = at
        self.undone = undone
        self.canUndo = canUndo
    }
}

public struct ActivityPage: Sendable, Codable, Hashable {
    public struct Cursor: Sendable, Codable, Hashable {
        public var before: Date
        public var id: UUID

        public init(before: Date, id: UUID) {
            self.before = before
            self.id = id
        }
    }

    public var entries: [ActivityEntry]
    public var next: Cursor?

    public init(entries: [ActivityEntry], next: Cursor?) {
        self.entries = entries
        self.next = next
    }
}

/// Who agreed that Claude may be asked about shop names nothing else recognizes, and which
/// accounts stay out of it.
public struct ClaudeSuggestions: Sendable, Codable, Hashable {
    public struct Member: Sendable, Codable, Hashable, Identifiable {
        public var id: UUID
        public var name: String
        public var agreed: Bool

        public init(id: UUID, name: String, agreed: Bool) {
            self.id = id
            self.name = name
            self.agreed = agreed
        }
    }

    /// Whether the person signed in on this iPhone agreed.
    public var agreed: Bool
    public var everyoneAgreed: Bool
    public var members: [Member]
    public var excludedAccounts: [UUID]

    public init(agreed: Bool, everyoneAgreed: Bool, members: [Member], excludedAccounts: [UUID] = []) {
        self.agreed = agreed
        self.everyoneAgreed = everyoneAgreed
        self.members = members
        self.excludedAccounts = excludedAccounts
    }
}
