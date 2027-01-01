import DGModels
import Foundation

/// What the rule editor holds while typing. Conditions the editor has no field for (the shop, days
/// of the month, the business flag) are carried along unchanged.
struct RuleForm: Equatable {
    /// nil for a new rule.
    var id: UUID?
    /// The saved rule in one line.
    var summary: String?
    var name = ""
    var match = RuleConditions.TextMatch.contains
    var words = ""
    var direction: MoneyDirection?
    var minSize = ""
    var maxSize = ""
    var accountIds: [UUID] = []
    var categoryId: UUID?
    var exclude = false
    var tags = ""
    var applyToPast = false
    private var conditions = RuleConditions()
    private var actions = RuleActions()

    init() {}

    init(_ rule: LedgerRule) {
        id = rule.id
        summary = rule.summary
        name = rule.name ?? ""
        conditions = rule.conditions
        actions = rule.actions
        match = rule.conditions.words?.match ?? .contains
        words = rule.conditions.words?.value ?? ""
        direction = rule.conditions.direction
        minSize = rule.conditions.minSize ?? ""
        maxSize = rule.conditions.maxSize ?? ""
        accountIds = rule.conditions.accountIds
        categoryId = rule.actions.categoryId
        exclude = rule.actions.exclude
        tags = rule.actions.tags.joined(separator: ", ")
    }

    var hasMerchant: Bool { conditions.merchantKey != nil }

    /// The rule to preview or save; nil while it has no condition, no action or an unreadable amount.
    var draft: RuleDraft? {
        var when = conditions
        let typed = LedgerWords.trimmed(words)
        when.words = typed.isEmpty ? nil : .init(match: match, value: String(typed.prefix(200)))
        when.direction = direction
        when.accountIds = accountIds
        do {
            when.minSize = try Self.size(minSize)
            when.maxSize = try Self.size(maxSize)
        } catch {
            return nil
        }
        var then = actions
        then.categoryId = categoryId
        then.exclude = exclude
        then.tags = LedgerWords.tags(tags)
        guard !when.isEmpty, !then.isEmpty else { return nil }
        return RuleDraft(
            name: String(LedgerWords.trimmed(name).prefix(80)), conditions: when, actions: then,
            applyToPast: applyToPast)
    }

    private struct Unreadable: Error {}

    /// Exact text such as "1234.50" for what was typed, nil when empty. The currency is the
    /// transaction's own, so up to four decimals are allowed here and the server compares.
    private static func size(_ text: String) throws(Unreadable) -> String? {
        let cleaned = text.filter { !$0.isWhitespace && $0 != "," && $0 != "$" }
        guard !cleaned.isEmpty else { return nil }
        let parts = cleaned.split(separator: ".", omittingEmptySubsequences: false)
        let digits = parts.allSatisfy { !$0.isEmpty && $0.allSatisfy { $0.isASCII && $0.isNumber } }
        guard digits, parts.count <= 2, parts[0].count <= 13, parts.count == 1 || parts[1].count <= 4 else {
            throw Unreadable()
        }
        return cleaned
    }
}
