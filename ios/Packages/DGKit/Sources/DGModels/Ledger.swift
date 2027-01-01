import Foundation

// Transactions, categories and edits across every account (spec M1.8 §4 and §7). Names carry the
// `Ledger` prefix because `Transaction` is SwiftUI's. The server decides categories, reviews and
// totals; the app shows them and sends back what the person chose.

/// The category shown next to a transaction.
public struct CategoryRef: Sendable, Codable, Hashable, Identifiable {
    public var id: UUID
    /// nil for the household's own categories.
    public var key: String?
    public var name: String
    public var group: String

    public init(id: UUID, key: String?, name: String, group: String) {
        self.id = id
        self.key = key
        self.name = name
        self.group = group
    }
}

/// A category that can be chosen, with its place in the tree.
public struct LedgerCategory: Sendable, Codable, Hashable, Identifiable {
    public var id: UUID
    public var key: String?
    public var name: String
    public var group: String
    public var parentId: UUID?
    /// true: DollarGuru's own list; false: made by the household, so it can be renamed or hidden.
    public var system: Bool
    public var hidden: Bool

    public init(
        id: UUID, key: String?, name: String, group: String, parentId: UUID? = nil, system: Bool = true,
        hidden: Bool = false
    ) {
        self.id = id
        self.key = key
        self.name = name
        self.group = group
        self.parentId = parentId
        self.system = system
        self.hidden = hidden
    }
}

/// What decided a category.
public enum LedgerStep: String, Sendable, Codable, Hashable {
    case person, transfer, rule, wording, merchant, provider, claude, none
}

public struct LedgerTransaction: Sendable, Codable, Hashable, Identifiable {
    public var id: UUID
    public var accountId: UUID
    public var postedOn: Date?  // a calendar day (midnight UTC); nil while pending
    public var authorizedAt: Date?
    public var amount: Money
    public var description: String
    public var merchantKey: String?
    public var merchantName: String?
    /// Sent back with an edit, so a change someone else made meanwhile is never overwritten.
    public var version: Int
    public var category: CategoryRef?
    public var splitCount: Int
    public var step: LedgerStep?
    /// Plaid's or Claude's word, not a rule or a person.
    public var estimate: Bool
    public var needsReview: Bool
    public var tags: [String]
    public var note: String?
    public var excluded: Bool
    public var transferId: UUID?

    public init(
        id: UUID, accountId: UUID, postedOn: Date?, authorizedAt: Date? = nil, amount: Money, description: String,
        merchantKey: String? = nil, merchantName: String? = nil, version: Int = 1, category: CategoryRef? = nil,
        splitCount: Int = 1, step: LedgerStep? = nil, estimate: Bool = false, needsReview: Bool = false,
        tags: [String] = [], note: String? = nil, excluded: Bool = false, transferId: UUID? = nil
    ) {
        self.id = id
        self.accountId = accountId
        self.postedOn = postedOn
        self.authorizedAt = authorizedAt
        self.amount = amount
        self.description = description
        self.merchantKey = merchantKey
        self.merchantName = merchantName
        self.version = version
        self.category = category
        self.splitCount = splitCount
        self.step = step
        self.estimate = estimate
        self.needsReview = needsReview
        self.tags = tags
        self.note = note
        self.excluded = excluded
        self.transferId = transferId
    }

    public var title: String { merchantName ?? description }
    public var pending: Bool { postedOn == nil }
    public var isOut: Bool { amount.minorUnits < 0 }
}

public struct LedgerPage: Sendable, Codable, Hashable {
    public var transactions: [LedgerTransaction]
    public var nextCursor: String?

    public init(transactions: [LedgerTransaction], nextCursor: String?) {
        self.transactions = transactions
        self.nextCursor = nextCursor
    }
}

public enum MoneyDirection: String, Sendable, Codable, Hashable {
    case incoming = "in"
    case outgoing = "out"

    public var opposite: MoneyDirection { self == .incoming ? .outgoing : .incoming }
}

/// What the Transactions list asks for.
public struct LedgerQuery: Sendable, Hashable {
    public enum View: String, Sendable, Hashable, CaseIterable { case all, review, income, transfers }

    public var view: View
    /// Words or an amount.
    public var text: String
    public var direction: MoneyDirection?
    /// Only amounts of exactly this size, whatever their sign.
    public var size: Money?

    public init(view: View = .all, text: String = "", direction: MoneyDirection? = nil, size: Money? = nil) {
        self.view = view
        self.text = text
        self.direction = direction
        self.size = size
    }

    public var words: String { text.trimmingCharacters(in: .whitespacesAndNewlines) }
}

public struct LedgerSplit: Sendable, Codable, Hashable {
    public var category: CategoryRef
    public var amount: Money
    public var memo: String?

    public init(category: CategoryRef, amount: Money, memo: String? = nil) {
        self.category = category
        self.amount = amount
        self.memo = memo
    }
}

/// The other side of a transfer, linked or only suggested.
public struct TransferSide: Sendable, Codable, Hashable, Identifiable {
    public var id: UUID
    public var linked: Bool
    public var other: LedgerTransaction
    /// Received per unit sent, as the server's exact text, for two currencies.
    public var fxRate: String?

    public init(id: UUID, linked: Bool, other: LedgerTransaction, fxRate: String? = nil) {
        self.id = id
        self.linked = linked
        self.other = other
        self.fxRate = fxRate
    }
}

public struct LedgerDetail: Sendable, Codable, Hashable {
    public var transaction: LedgerTransaction
    /// Why this category, in one sentence.
    public var why: String
    public var splits: [LedgerSplit]
    public var transfers: [TransferSide]
    /// Others of this merchant that nobody decided by hand.
    public var similarCount: Int

    public init(
        transaction: LedgerTransaction, why: String, splits: [LedgerSplit], transfers: [TransferSide] = [],
        similarCount: Int = 0
    ) {
        self.transaction = transaction
        self.why = why
        self.splits = splits
        self.transfers = transfers
        self.similarCount = similarCount
    }
}

/// One past state of a transaction. Nothing is ever overwritten.
public struct LedgerVersion: Sendable, Codable, Hashable, Identifiable {
    public var id: Int  // the version number
    public var at: Date
    /// The member's name; nil when DollarGuru decided.
    public var by: String?
    public var why: String
    public var categories: [CategoryRef]
    public var tags: [String]
    public var note: String?
    public var excluded: Bool

    public init(
        id: Int, at: Date, by: String?, why: String, categories: [CategoryRef], tags: [String] = [],
        note: String? = nil, excluded: Bool = false
    ) {
        self.id = id
        self.at = at
        self.by = by
        self.why = why
        self.categories = categories
        self.tags = tags
        self.note = note
        self.excluded = excluded
    }
}

public struct SplitDraft: Sendable, Hashable {
    public var categoryId: UUID
    public var amount: Money
    public var memo: String?

    public init(categoryId: UUID, amount: Money, memo: String? = nil) {
        self.categoryId = categoryId
        self.amount = amount
        self.memo = memo
    }
}

/// What changes on one transaction; nil fields stay as they are.
public struct LedgerChange: Sendable, Hashable {
    public var categoryId: UUID?
    public var splits: [SplitDraft]?
    public var tags: [String]?
    /// "" removes the note.
    public var note: String?
    public var excluded: Bool?

    public init(
        categoryId: UUID? = nil, splits: [SplitDraft]? = nil, tags: [String]? = nil, note: String? = nil,
        excluded: Bool? = nil
    ) {
        self.categoryId = categoryId
        self.splits = splits
        self.tags = tags
        self.note = note
        self.excluded = excluded
    }

    public var isEmpty: Bool { self == LedgerChange() }
}

/// A change to several transactions, logged and undone as one.
public struct LedgerEditResult: Sendable, Hashable {
    public var editId: UUID?
    public var changed: Int
    public var skipped: Int

    public init(editId: UUID?, changed: Int, skipped: Int = 0) {
        self.editId = editId
        self.changed = changed
        self.skipped = skipped
    }
}

public struct ManualEntry: Sendable, Hashable {
    public var account: UUID
    public var day: Date
    /// Signed: negative is money out.
    public var amount: Money
    public var merchant: String

    public init(account: UUID, day: Date, amount: Money, merchant: String) {
        self.account = account
        self.day = day
        self.amount = amount
        self.merchant = merchant
    }
}

public struct Merchant: Sendable, Codable, Hashable, Identifiable {
    public var id: String  // its key
    public var name: String
    public var count: Int
    public var categoryId: UUID?

    public init(id: String, name: String, count: Int, categoryId: UUID?) {
        self.id = id
        self.name = name
        self.count = count
        self.categoryId = categoryId
    }
}

public enum LedgerError: Error, Equatable {
    case signedOut
    case forbidden
    case notFound
    /// 409. `version_conflict`: someone changed the transaction since it was opened.
    case conflict(code: String, message: String)
    /// 422, with the server's reason in plain words.
    case invalid(message: String)
    case server(status: Int)
    /// No answer: offline, or the server can't be reached.
    case unreachable
}
