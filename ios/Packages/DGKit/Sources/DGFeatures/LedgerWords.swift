import DGModels
import Foundation

/// Words the transactions screens share, kept out of the views so tests can read them.
enum LedgerWords {
    static func trimmed(_ text: String) -> String { text.trimmingCharacters(in: .whitespacesAndNewlines) }

    /// "shared, Holiday,shared" as separate tags, each once.
    static func tags(_ text: String) -> [String] {
        var out: [String] = []
        for tag in text.split(separator: ",").map({ trimmed(String($0)) }) where !tag.isEmpty && !out.contains(tag) {
            out.append(tag)
        }
        return out
    }

    static func count(_ n: Int) -> String {
        n == 1 ? String(localized: "1 transaction") : String(localized: "\(n) transactions")
    }

    static func times(_ n: Int) -> String {
        n == 1 ? String(localized: "once") : String(localized: "\(n) times")
    }

    static func changed(_ result: LedgerEditResult) -> String {
        String(localized: "Changed \(count(result.changed)).")
    }

    static func undone(_ result: LedgerEditResult) -> String {
        guard result.skipped > 0 else { return String(localized: "Undone.") }
        return String(localized: "Undone, except \(count(result.skipped)) changed again since.")
    }

    static func sorted(_ title: String, count n: Int) -> String {
        n == 1 ? String(localized: "Sorted \(title).") : String(localized: "Sorted \(title), \(count(n)).")
    }

    static func view(_ view: LedgerQuery.View) -> String {
        switch view {
        case .all: String(localized: "All")
        case .review: String(localized: "Review")
        case .income: String(localized: "Income")
        case .transfers: String(localized: "Transfers")
        }
    }

    /// An activity line for the server's action code; an unknown one reads as "Changed something".
    static func action(_ code: String) -> String {
        actions[code].map { String(localized: $0) } ?? String(localized: "Changed something")
    }

    private static let actions: [String: LocalizedStringResource] = [
        "categorize": "Changed a category",
        "annotate": "Changed a note, tag or flag",
        "bulk_categorize": "Changed a category for several",
        "review": "Decided in Review",
        "undo": "Undid a change",
        "link_transfer": "Linked a transfer",
        "confirm_transfer": "Confirmed a transfer",
        "unlink_transfer": "Said it is not a transfer",
        "create_rule": "Made a rule",
        "change_rule": "Changed a rule",
        "accept_rule": "Accepted a proposed rule",
        "dismiss_rule": "Dismissed a proposed rule",
        "order_rules": "Changed the order of rules",
        "create_category": "Added a category",
        "change_category": "Changed a category's name or visibility",
        "exclude_from_ai": "Kept an account away from Claude",
        "include_in_ai": "Let Claude see an account again",
    ]
}

/// One heading of the category list and what can be chosen under it.
struct CategoryGroup: Identifiable, Equatable {
    let parent: LedgerCategory
    let members: [LedgerCategory]
    var id: UUID { parent.id }

    /// Headings in the server's order, each followed by its own categories. The heading itself can
    /// be chosen too. "Uncategorized" and hidden ones can't.
    static func all(_ categories: [LedgerCategory], matching text: String = "") -> [CategoryGroup] {
        let words = LedgerWords.trimmed(text)
        let shown = categories.filter { !$0.hidden && $0.key != "uncategorized" }
        let children = Dictionary(grouping: shown.filter { $0.parentId != nil }, by: \.parentId)
        return shown.filter { $0.parentId == nil }.compactMap { parent in
            let under = children[parent.id] ?? []
            let whole = words.isEmpty || parent.name.localizedCaseInsensitiveContains(words)
            let found = whole ? [parent] + under : under.filter { $0.name.localizedCaseInsensitiveContains(words) }
            return found.isEmpty ? nil : CategoryGroup(parent: parent, members: found)
        }
    }
}

/// The rows of the split editor. Amounts are typed without a sign and take the transaction's;
/// a leading minus is a part that goes the other way (a discount on a purchase).
struct SplitForm: Equatable {
    struct Row: Identifiable, Equatable {
        var id = UUID()
        var categoryId: UUID?
        var amount = ""
        var memo = ""
    }

    let total: Money
    var rows: [Row]

    init(total: Money, splits: [SplitDraft], first: UUID? = nil) {
        self.total = total
        rows = splits.map { split in
            Row(categoryId: split.categoryId, amount: Self.typed(split.amount, total: total), memo: split.memo ?? "")
        }
        if rows.isEmpty { rows = [Row(categoryId: first, amount: Self.typed(total, total: total))] }
        if rows.count == 1 { rows.append(Row()) }
    }

    /// What is still to be given out; nil while an amount can't be read.
    var remaining: Money? {
        var left = total.minorUnits
        for row in rows where !LedgerWords.trimmed(row.amount).isEmpty {
            guard let amount = signed(row) else { return nil }
            let (next, overflow) = left.subtractingReportingOverflow(amount.minorUnits)
            guard !overflow else { return nil }
            left = next
        }
        return Money(minorUnits: left, currency: total.currency, scale: total.scale)
    }

    /// The splits to save, or nil until every row has a category and an amount and nothing is left.
    var drafts: [SplitDraft]? {
        guard remaining?.minorUnits == 0 else { return nil }
        var out: [SplitDraft] = []
        for row in rows {
            guard let category = row.categoryId, let amount = signed(row), amount.minorUnits != 0 else { return nil }
            let memo = LedgerWords.trimmed(row.memo)
            out.append(SplitDraft(categoryId: category, amount: amount, memo: memo.isEmpty ? nil : memo))
        }
        return out.isEmpty ? nil : out
    }

    /// Put what is left on `row`.
    mutating func fill(_ id: UUID) {
        guard let i = rows.firstIndex(where: { $0.id == id }) else { return }
        rows[i].amount = ""
        guard let remaining, remaining.minorUnits != 0 else { return }
        rows[i].amount = Self.typed(remaining, total: total)
    }

    private func signed(_ row: Row) -> Money? {
        guard let typed = ImportModel.parseAmount(row.amount, currency: total.currency) else { return nil }
        return total.minorUnits < 0
            ? Money(minorUnits: -typed.minorUnits, currency: typed.currency, scale: typed.scale) : typed
    }

    private static func typed(_ amount: Money, total: Money) -> String {
        let flipped = total.minorUnits < 0 ? -amount.minorUnits : amount.minorUnits
        return Money(minorUnits: flipped, currency: amount.currency, scale: amount.scale).decimalString
    }
}
