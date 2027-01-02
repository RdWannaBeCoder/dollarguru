import DGDesign
import DGModels
import SwiftUI

// One budget in one period, and the transactions behind it (spec M1.9 §7). Pure views.

@MainActor
struct BudgetDetailActions {
    var setOnHome: (Bool) -> Void = { _ in }
    var rename: () -> Void = {}
    var archive: () -> Void = {}
    var transactions: (BudgetPart) -> AnyView = { _ in AnyView(EmptyView()) }
    var review: () -> AnyView = { AnyView(EmptyView()) }
    var past: (BudgetPeriod) -> AnyView = { _ in AnyView(EmptyView()) }
}

struct BudgetDetailView: View {
    let budget: Budget
    let categories: [LedgerCategory]
    /// Earlier periods, newest first. Empty while an earlier one is on screen.
    var past: [BudgetPeriod] = []
    /// The settings belong to the budget, not to an earlier period.
    var isCurrent = true
    var isOffline = false
    var isBusy = false
    var message: String?
    var actions = BudgetDetailActions()

    private var period: BudgetPeriod { budget.period }

    var body: some View {
        List {
            if isOffline { Section { OfflineBanner() }.listRowBackground(Color.clear) }
            if let message {
                Section { Text(message).font(.footnote).foregroundStyle(DGColor.negative) }
            }
            Section { summary }
            notices
            if !period.lines.isEmpty { lines }
            Section {
                NavigationLink("All transactions", destination: { actions.transactions(.all) })
            }
            if !past.isEmpty { pastSection }
            if isCurrent { settings }
        }
        .disabled(isBusy)
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle(budget.name)
        .navigationBarTitleDisplayMode(.inline)
    }

    private var summary: some View {
        VStack(alignment: .leading, spacing: DGSpace.s) {
            Text(BudgetWords.period(period.start, period.end)).font(.headline).foregroundStyle(DGColor.ink)
            Text(period.total.spent.formatted()).font(.dgFigure).foregroundStyle(DGColor.ink)
            Text("of \(period.total.available.formatted())").font(.subheadline).foregroundStyle(DGColor.ink2)
            BudgetStatusLabel(status: period.total.status)
            BudgetFiguresView(figures: period.total, period: period)
            Text(BudgetWords.timeLeft(period)).font(.caption).foregroundStyle(DGColor.muted)
        }
        .accessibilityElement(children: .combine)
    }

    @ViewBuilder private var notices: some View {
        let unsorted = period.lines.isEmpty ? nil : BudgetWords.unsorted(period)
        let unconverted = BudgetWords.unconverted(budget.unconvertedCount)
        if unsorted != nil || unconverted != nil {
            Section {
                if let unsorted {
                    NavigationLink {
                        actions.review()
                    } label: {
                        Label(unsorted, systemImage: "checklist").font(.footnote).foregroundStyle(DGColor.warning)
                    }
                }
                if let unconverted {
                    Label(unconverted, systemImage: "dollarsign.arrow.circlepath")
                        .font(.footnote).foregroundStyle(DGColor.warning)
                }
            }
        }
    }

    private var lines: some View {
        Section("Lines") {
            ForEach(period.lines) { line in
                row(BudgetWords.name(line, categories), line.figures, .line(line.id))
            }
            row(String(localized: "Everything else"), period.everythingElse, .everythingElse)
        }
    }

    private func row(_ name: String, _ figures: BudgetFigures, _ part: BudgetPart) -> some View {
        NavigationLink {
            actions.transactions(part)
        } label: {
            VStack(alignment: .leading, spacing: DGSpace.xs) {
                TrailingRow {
                    Text(name).foregroundStyle(DGColor.ink)
                } trailing: {
                    BudgetStatusLabel(status: figures.status)
                }
                Text(BudgetWords.spent(figures)).font(.dgFigureSmall).foregroundStyle(DGColor.ink)
                BudgetFiguresView(figures: figures, period: period)
            }
            .padding(.vertical, DGSpace.xs)
            .accessibilityElement(children: .combine)
        }
    }

    private var pastSection: some View {
        Section("Before") {
            ForEach(past) { period in
                NavigationLink {
                    actions.past(period)
                } label: {
                    TrailingRow {
                        VStack(alignment: .leading, spacing: DGSpace.xs) {
                            Text(BudgetWords.period(period.start, period.end)).foregroundStyle(DGColor.ink)
                            Text(BudgetWords.spent(period.total)).font(.caption).foregroundStyle(DGColor.muted)
                        }
                    } trailing: {
                        Text(BudgetWords.left(period.total)).font(.footnote)
                            .foregroundStyle(period.total.remaining.minorUnits < 0 ? DGColor.negative : DGColor.ink2)
                    }
                    .accessibilityElement(children: .combine)
                }
            }
        }
    }

    private var settings: some View {
        Section {
            Toggle("Show on Home", isOn: Binding(get: { budget.onHome }, set: { actions.setOnHome($0) }))
            Button("Rename", action: actions.rename)
            Button("Archive", action: actions.archive)
        } footer: {
            Text("Home shows one budget. An archived one stops, and you can bring it back.")
        }
    }
}

/// What is behind a number, newest first.
struct BudgetTransactionsView: View {
    let title: String
    let page: BudgetTransactionPage?
    let accounts: [UUID: String]
    var isLoading = false
    var isOffline = false
    var onLoadMore: () -> Void = {}
    var destination: (LedgerTransaction) -> AnyView = { _ in AnyView(EmptyView()) }

    var body: some View {
        List {
            if isOffline { Section { OfflineBanner() }.listRowBackground(Color.clear) }
            Section {
                if let page, !page.transactions.isEmpty {
                    ForEach(page.transactions) { entry in
                        NavigationLink {
                            destination(entry.transaction)
                        } label: {
                            row(entry)
                        }
                    }
                } else if isLoading {
                    ProgressView().frame(maxWidth: .infinity)
                } else {
                    Text(page == nil ? "These need a connection." : "No transactions.").foregroundStyle(DGColor.muted)
                }
            } header: {
                if let page, page.total > 0 { Text(LedgerWords.count(page.total)) }
            }
            if page?.nextOffset != nil {
                Section { Button("Show more", action: onLoadMore) }
            }
        }
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle(title)
        .navigationBarTitleDisplayMode(.inline)
    }

    private func row(_ entry: BudgetTransaction) -> some View {
        VStack(alignment: .leading, spacing: DGSpace.xs) {
            LedgerRow(transaction: entry.transaction, account: accounts[entry.transaction.accountId])
            Text(Self.note(entry)).font(.caption).foregroundStyle(DGColor.muted)
        }
        .accessibilityElement(children: .combine)
    }

    /// The day, what counts when that isn't the whole amount, and whether someone chose it.
    static func note(_ entry: BudgetTransaction) -> String {
        let transaction = entry.transaction
        var parts = [transaction.postedOn.map(BudgetWords.day) ?? String(localized: "Pending")]
        let whole = transaction.amount.currency == entry.counted.currency
            && transaction.amount.minorUnits == -entry.counted.minorUnits
        if !whole { parts.append(String(localized: "counts as \(entry.counted.formatted())")) }
        if entry.byHand { parts.append(String(localized: "chosen by hand")) }
        return parts.joined(separator: " · ")
    }
}

/// Add a transaction to one budget, take it out, or count it in another period.
struct CountsInView: View {
    let entry: CountsIn
    var isBusy = false
    var message: String?
    var onChoose: (BudgetsModel.Choice) -> Void = { _ in }

    /// A calendar day (midnight UTC).
    @State private var day: Date

    init(
        entry: CountsIn, today: Date, isBusy: Bool = false, message: String? = nil,
        onChoose: @escaping (BudgetsModel.Choice) -> Void = { _ in }
    ) {
        self.entry = entry
        self.isBusy = isBusy
        self.message = message
        self.onChoose = onChoose
        _day = State(initialValue: entry.periodStart ?? today)
    }

    var body: some View {
        Form {
            Section {
                Text(BudgetWords.countsIn(entry)).foregroundStyle(DGColor.ink)
                if entry.counted == nil {
                    Button("Add it") { onChoose(.add(countOn: nil)) }
                } else {
                    Button("Take it out") { onChoose(.takeOut) }
                }
                if entry.choice != nil {
                    Button("Let the plan decide") { onChoose(.letThePlanDecide) }
                }
            } footer: {
                Text("This changes only this budget. The transaction stays as it is.")
            }
            Section {
                CalendarDayPicker(title: "A day in it", day: $day)
                Button("Count it in that period") { onChoose(.add(countOn: day)) }
            } header: {
                Text("Another period")
            } footer: {
                Text("For a refund, choose a day in the period of the purchase.")
            }
            if let message {
                Section { Text(message).font(.footnote).foregroundStyle(DGColor.negative) }
            }
        }
        .disabled(isBusy)
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle(entry.name)
        .navigationBarTitleDisplayMode(.inline)
    }
}

/// A date picker for calendar days kept as midnight UTC, whatever the phone's time zone.
struct CalendarDayPicker: View {
    let title: LocalizedStringKey
    @Binding var day: Date

    var body: some View {
        DatePicker(title, selection: $day, displayedComponents: .date)
            .environment(\.timeZone, .gmt)
            .environment(\.calendar, BudgetForm.calendar)
    }
}
