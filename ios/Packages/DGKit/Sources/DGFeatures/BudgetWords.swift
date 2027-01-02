import DGModels
import Foundation

/// The budget list's filter chips (spec M1.9 §7).
enum BudgetGroup: String, CaseIterable, Identifiable {
    case monthly, payCheque, quarterly, annual, events
    var id: String { rawValue }

    static func of(_ kind: BudgetKind) -> BudgetGroup {
        switch kind {
        case .monthly: .monthly
        case .biweekly, .semimonthly: .payCheque
        case .quarterly: .quarterly
        case .annual: .annual
        case .event: .events
        }
    }

    /// The groups to choose from; none while every budget is of one kind.
    static func present(in budgets: [Budget]) -> [BudgetGroup] {
        let found = Set(budgets.map { of($0.kind) })
        return found.count < 2 ? [] : allCases.filter(found.contains)
    }

    var title: String {
        switch self {
        case .monthly: String(localized: "Monthly")
        case .payCheque: String(localized: "Pay cheque")
        case .quarterly: String(localized: "Quarterly")
        case .annual: String(localized: "Annual")
        case .events: String(localized: "Events")
        }
    }
}

/// Words the budget screens share, kept out of the views so tests can read them.
enum BudgetWords {
    static func kind(_ kind: BudgetKind) -> String {
        switch kind {
        case .monthly: String(localized: "Monthly")
        case .quarterly: String(localized: "Quarterly")
        case .annual: String(localized: "Annual")
        case .biweekly: String(localized: "Every two weeks")
        case .semimonthly: String(localized: "Twice a month")
        case .event: String(localized: "Event")
        }
    }

    static func status(_ status: BudgetStatus) -> String {
        switch status {
        case .onTrack: String(localized: "On track")
        case .near: String(localized: "Near the limit")
        case .headingOver: String(localized: "Heading over")
        case .over: String(localized: "Over")
        }
    }

    static func rollover(_ rollover: BudgetCarry.Rollover) -> String {
        switch rollover {
        case .none: String(localized: "Nothing")
        case .unused: String(localized: "What is left")
        case .overspent: String(localized: "What is overspent")
        case .both: String(localized: "Both")
        }
    }

    static func applies(_ applies: BudgetApplies) -> String {
        switch applies {
        case .fromThisPeriod: String(localized: "From this period on")
        case .thisPeriodOnly: String(localized: "This period only")
        case .fromNextPeriod: String(localized: "From the next period on")
        }
    }

    // MARK: days

    private static func format(_ style: Date.FormatStyle) -> Date.FormatStyle {
        var style = style.locale(Locale(identifier: "en_CA"))
        style.timeZone = .gmt  // calendar days are midnight UTC
        return style
    }

    static func day(_ day: Date) -> String {
        format(Date.FormatStyle().month(.abbreviated).day().year()).format(day)
    }

    /// "December 2026", "2026", or the two days.
    static func period(_ start: Date, _ end: Date) -> String {
        let calendar = BudgetForm.calendar
        func isWhole(_ unit: Calendar.Component) -> Bool {
            guard let whole = calendar.dateInterval(of: unit, for: start) else { return false }
            return whole.start == start && calendar.date(byAdding: .day, value: 1, to: end) == whole.end
        }
        if isWhole(.month) { return format(Date.FormatStyle().month(.wide).year()).format(start) }
        if isWhole(.year) { return format(Date.FormatStyle().year()).format(start) }
        return "\(day(start)) – \(day(end))"
    }

    static func timeLeft(_ period: BudgetPeriod) -> String {
        if period.daysElapsed <= 0 { return String(localized: "Starts \(day(period.start))") }
        switch period.days - period.daysElapsed {
        case ...0: return String(localized: "Ended")
        case 1: return String(localized: "1 day left")
        case let left: return String(localized: "\(left) days left")
        }
    }

    // MARK: amounts

    private static func size(_ amount: Money) -> String {
        Money(
            minorUnits: Int64(clamping: amount.minorUnits.magnitude), currency: amount.currency, scale: amount.scale
        ).formatted()
    }

    static func spent(_ f: BudgetFigures) -> String {
        String(localized: "\(f.spent.formatted()) of \(f.available.formatted())")
    }

    static func left(_ f: BudgetFigures) -> String {
        f.remaining.minorUnits < 0
            ? String(localized: "\(size(f.remaining)) over") : String(localized: "\(size(f.remaining)) left")
    }

    static func projected(_ f: BudgetFigures, early: Bool) -> String? {
        guard let projected = f.projected?.formatted() else { return nil }
        return early
            ? String(localized: "Heading for \(projected) (early estimate)")
            : String(localized: "Heading for \(projected)")
    }

    static func carried(_ f: BudgetFigures) -> String? {
        let planned = f.planned.formatted()
        if f.carriedIn.minorUnits == 0 { return nil }
        return f.carriedIn.minorUnits < 0
            ? String(localized: "\(planned) planned, \(size(f.carriedIn)) overspent before")
            : String(localized: "\(planned) planned + \(size(f.carriedIn)) from before")
    }

    static func pending(_ f: BudgetFigures) -> String? {
        f.pending.minorUnits == 0 ? nil : String(localized: "+ \(f.pending.formatted()) pending")
    }

    // MARK: lines and notices

    static func names(_ ids: [UUID], _ categories: [LedgerCategory]) -> String? {
        let found = ids.compactMap { id in categories.first { $0.id == id }?.name }
        return found.isEmpty ? nil : found.joined(separator: ", ")
    }

    static func name(_ line: BudgetLine, _ categories: [LedgerCategory]) -> String {
        line.name ?? names(line.categoryIds, categories) ?? String(localized: "Category")
    }

    static func unsorted(_ period: BudgetPeriod) -> String? {
        let amount = period.unsorted.formatted()
        switch period.unsortedCount {
        case ...0: return nil
        case 1: return String(localized: "1 transaction (\(amount)) isn't sorted yet, so lines may read low.")
        case let n: return String(localized: "\(n) transactions (\(amount)) aren't sorted yet, so lines may read low.")
        }
    }

    static func unconverted(_ count: Int) -> String? {
        switch count {
        case ...0: nil
        case 1: String(localized: "1 transaction has no exchange rate yet, so it isn't counted.")
        default: String(localized: "\(count) transactions have no exchange rate yet, so they aren't counted.")
        }
    }

    static func countsIn(_ entry: CountsIn) -> String {
        if let counted = entry.counted?.formatted() {
            guard let start = entry.periodStart else { return counted }
            return String(localized: "\(counted) in the period from \(day(start))")
        }
        return entry.choice == .removed
            ? String(localized: "Taken out by hand") : String(localized: "Not in this budget")
    }
}
