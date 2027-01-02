import DGModels
import Foundation

/// What the budget editor holds while typing. `problem` says what the server would refuse, in
/// words; the shops filter has no field and is carried along unchanged. Days are calendar days
/// (midnight UTC).
struct BudgetForm: Equatable {
    struct Line: Identifiable, Equatable {
        var id = UUID()
        /// Of a saved line, so what rolled over follows it.
        var lineId: UUID?
        var name = ""
        var categoryIds: [UUID] = []
        var amount = ""
        var rollover = BudgetCarry.Rollover.none
        var cap = ""
    }

    static let maxLines = 50

    let currency: String
    let isNew: Bool
    private let today: Date

    var name = ""
    var kind = BudgetKind.monthly { didSet { kindChanged(from: oldValue) } }
    var startOn: Date
    var endOn: Date
    /// The other pay day when paid twice a month.
    var secondDay = 15
    var onHome = false
    var total = ""
    var lines: [Line] = []
    var restRollover = BudgetCarry.Rollover.none
    var restCap = ""
    var thresholds = "80, 100"
    var accountIds: [UUID] = []
    var tags = ""
    var withoutTags = ""
    var business = false
    var byHand = false
    var applies = BudgetApplies.fromThisPeriod
    private var merchantKeys: [String] = []

    /// A new budget, from the first of the month.
    init(currency: String, today: Date) {
        self.currency = currency
        self.today = today
        isNew = true
        startOn = Self.start(.monthly, today)
        endOn = Self.calendar.date(byAdding: .day, value: 13, to: today) ?? today
    }

    /// The plan of a saved budget, as it is in the period on screen.
    init(_ budget: Budget) {
        let period = budget.period
        currency = period.total.planned.currency
        today = budget.startOn
        isNew = false
        startOn = budget.startOn
        endOn = budget.endOn ?? period.end
        name = budget.name
        kind = budget.kind
        secondDay = budget.secondDay ?? 15
        onHome = budget.onHome
        total = period.total.planned.decimalString
        lines = period.lines.map { line in
            Line(
                id: line.id, lineId: line.id, name: line.name ?? "", categoryIds: line.categoryIds,
                amount: line.figures.planned.decimalString, rollover: line.carry.rollover,
                cap: line.carry.cap?.decimalString ?? "")
        }
        restRollover = period.everythingElseCarry.rollover
        restCap = period.everythingElseCarry.cap?.decimalString ?? ""
        thresholds = budget.thresholds.map(String.init).joined(separator: ", ")
        accountIds = budget.filter.accountIds
        tags = budget.filter.tags.joined(separator: ", ")
        withoutTags = budget.filter.withoutTags.joined(separator: ", ")
        business = budget.filter.business
        byHand = budget.filter.byHand
        merchantKeys = budget.filter.merchantKeys
    }

    /// An event has one period and a new budget has no earlier plan, so neither asks when.
    var appliesChoices: [BudgetApplies] { isNew || kind == .event ? [] : BudgetApplies.allCases }

    mutating func add(_ category: UUID, usual: Money?) {
        guard lines.count < Self.maxLines else { return }
        lines.append(Line(categoryIds: [category], amount: usual?.decimalString ?? ""))
    }

    // MARK: what it says

    /// The first thing to put right, or nil when it can be saved.
    var problem: String? {
        do {
            _ = try checked()
            return nil
        } catch {
            return error.text
        }
    }

    var plan: BudgetPlanDraft? { try? checked() }

    var newBudget: NewBudget? {
        guard let plan else { return nil }
        return NewBudget(
            name: String(LedgerWords.trimmed(name)), kind: kind, startOn: startOn, endOn: kind == .event ? endOn : nil,
            secondDay: kind == .semimonthly ? secondDay : nil, onHome: onHome, plan: plan)
    }

    /// The total less the lines; nil while an amount can't be read.
    var leftForEverythingElse: Money? {
        guard let total = amount(total) else { return nil }
        var left = total.minorUnits
        for line in lines where !LedgerWords.trimmed(line.amount).isEmpty {
            guard let planned = amount(line.amount) else { return nil }
            let (next, overflow) = left.subtractingReportingOverflow(planned.minorUnits)
            guard !overflow else { return nil }
            left = next
        }
        return Money(minorUnits: left, currency: total.currency, scale: total.scale)
    }

    private struct Problem: Error {
        var text: String
        init(_ text: String) { self.text = text }
    }

    private func checked() throws(Problem) -> BudgetPlanDraft {
        let title = LedgerWords.trimmed(name)
        guard !title.isEmpty else { throw Problem(String(localized: "Give it a name.")) }
        guard title.count <= 80 else { throw Problem(String(localized: "A name has at most 80 letters.")) }
        if isNew { try checkDates() }
        guard let total = amount(total) else { throw Problem(String(localized: "Enter the total.")) }
        let drafts = try checkedLines()
        if let left = leftForEverythingElse, left.minorUnits < 0 {
            let sum = Money(minorUnits: total.minorUnits - left.minorUnits, currency: currency, scale: total.scale)
            throw Problem(String(localized: "The lines add up to \(sum.formatted()), more than the total."))
        }
        return BudgetPlanDraft(
            total: total, lines: drafts,
            filter: BudgetFilter(
                accountIds: accountIds, tags: LedgerWords.tags(tags), merchantKeys: merchantKeys,
                withoutTags: LedgerWords.tags(withoutTags), business: business, byHand: byHand),
            thresholds: try marks(), everythingElse: try carry(restRollover, restCap))
    }

    private func checkDates() throws(Problem) {
        if kind == .event, endOn < startOn {
            throw Problem(String(localized: "The last day is before the first."))
        }
        let first = Self.calendar.component(.day, from: startOn)
        if kind == .semimonthly, first == secondDay || min(first, secondDay) > 27 || !(1...31).contains(secondDay) {
            throw Problem(String(localized: "Choose two different days, one of them no later than the 27th."))
        }
    }

    private func checkedLines() throws(Problem) -> [BudgetLineDraft] {
        var used: Set<UUID> = []
        var out: [BudgetLineDraft] = []
        for line in lines {
            guard !line.categoryIds.isEmpty else {
                throw Problem(String(localized: "Choose a category for every line."))
            }
            let title = LedgerWords.trimmed(line.name)
            guard line.categoryIds.count == 1 || !title.isEmpty else {
                throw Problem(String(localized: "A line with several categories needs a name."))
            }
            guard used.isDisjoint(with: line.categoryIds) else {
                throw Problem(String(localized: "A category can be in only one line."))
            }
            used.formUnion(line.categoryIds)
            guard let planned = amount(line.amount) else {
                throw Problem(String(localized: "Enter an amount for every line."))
            }
            out.append(
                BudgetLineDraft(
                    id: line.lineId, name: title.isEmpty ? nil : String(title.prefix(80)),
                    categoryIds: line.categoryIds, planned: planned, carry: try carry(line.rollover, line.cap)))
        }
        return out
    }

    private func carry(_ rollover: BudgetCarry.Rollover, _ cap: String) throws(Problem) -> BudgetCarry {
        guard rollover != .none, !LedgerWords.trimmed(cap).isEmpty else { return BudgetCarry(rollover: rollover) }
        guard let most = amount(cap) else { throw Problem(String(localized: "Check the most that rolls over.")) }
        return BudgetCarry(rollover: rollover, cap: most)
    }

    private func marks() throws(Problem) -> [Int] {
        let typed = LedgerWords.tags(thresholds)
        let marks = typed.compactMap { Int($0) }
        guard marks.count == typed.count, marks.count <= 5, marks.allSatisfy((1...500).contains) else {
            throw Problem(String(localized: "Warn at up to five percentages from 1 to 500."))
        }
        return marks.sorted()
    }

    private func amount(_ text: String) -> Money? {
        guard let typed = ImportModel.parseAmount(text, currency: currency), typed.minorUnits >= 0 else { return nil }
        return typed
    }

    // MARK: days

    /// The usual first day moves with the kind; a day the person chose stays.
    private mutating func kindChanged(from old: BudgetKind) {
        if isNew, startOn == Self.start(old, today) { startOn = Self.start(kind, today) }
    }

    static let calendar: Calendar = {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = .gmt
        return calendar
    }()

    /// The first day of the month, quarter or year that has `today`; `today` itself for the others.
    private static func start(_ kind: BudgetKind, _ today: Date) -> Date {
        var parts = calendar.dateComponents([.year, .month], from: today)
        switch kind {
        case .monthly, .semimonthly: break
        case .quarterly: parts.month = parts.month.map { ($0 - 1) / 3 * 3 + 1 }
        case .annual: parts.month = 1
        case .biweekly, .event: return today
        }
        return calendar.date(from: parts) ?? today
    }

    // MARK: categories and suggestions

    /// What a line can cover: no income or transfers, and business only when it counts.
    static func choices(_ categories: [LedgerCategory], business: Bool) -> [LedgerCategory] {
        categories.filter { c in
            c.group != "income" && c.group != "transfer" && (business || c.group != "business")
        }
    }

    /// What these categories, with the ones under them, usually take in a month; nil: not known.
    static func usual(
        _ categoryIds: [UUID], _ suggestions: BudgetSuggestions?, _ categories: [LedgerCategory]
    ) -> Money? {
        guard let suggestions else { return nil }
        let under = categories.filter { c in c.parentId.map(categoryIds.contains) ?? false }.map(\.id)
        let wanted = Set(categoryIds + under)
        let found = suggestions.categories.filter { wanted.contains($0.categoryId) }
        guard let first = found.first?.amount else { return nil }
        let sum = found.reduce(Int64(0)) { $0 + $1.amount.minorUnits }
        return sum > 0 ? Money(minorUnits: sum, currency: first.currency, scale: first.scale) : nil
    }
}
