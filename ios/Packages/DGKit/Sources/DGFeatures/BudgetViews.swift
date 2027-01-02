import DGDesign
import DGModels
import SwiftUI

// Money › Budgets (spec M1.9 §7). Pure views: data and actions come in, so snapshot tests render
// them directly. The screens bound to the live model are in BudgetScreens.swift.

/// How a part of a budget is doing: an icon and words, never colour alone.
struct BudgetStatusLabel: View {
    let status: BudgetStatus

    var body: some View {
        Label(BudgetWords.status(status), systemImage: Self.symbol(status))
            .font(.caption.weight(.medium))
            .foregroundStyle(Self.tint(status))
    }

    static func symbol(_ status: BudgetStatus) -> String {
        switch status {
        case .onTrack: "checkmark.circle"
        case .near: "exclamationmark.circle"
        case .headingOver: "arrow.up.right.circle"
        case .over: "exclamationmark.triangle.fill"
        }
    }

    static func tint(_ status: BudgetStatus) -> Color {
        switch status {
        case .onTrack: DGColor.accent
        case .near, .headingOver: DGColor.warning
        case .over: DGColor.negative
        }
    }
}

/// Percent used, with a mark for how much of the period has passed. The words beside it say the
/// same, so VoiceOver skips it.
struct BudgetBar: View {
    let figures: BudgetFigures
    /// 0 to 1; nil leaves the mark out (a period that ended).
    var elapsed: CGFloat?

    var body: some View {
        GeometryReader { area in
            ZStack(alignment: .leading) {
                Capsule().fill(DGColor.line)
                Capsule().fill(BudgetStatusLabel.tint(figures.status)).frame(width: area.size.width * used)
                if let elapsed {
                    Rectangle().fill(DGColor.ink2).frame(width: 2).offset(x: (area.size.width - 2) * elapsed)
                }
            }
        }
        .frame(height: 8)
        .accessibilityHidden(true)
    }

    private var used: CGFloat {
        // Nothing available: spending anything fills it.
        let percent = figures.usedPercent ?? (figures.spent.minorUnits > 0 ? 100 : 0)
        return CGFloat(min(max(percent, 0), 100)) / 100
    }

    static func elapsed(_ period: BudgetPeriod) -> CGFloat? {
        guard period.days > 0, (1..<period.days).contains(period.daysElapsed) else { return nil }
        return CGFloat(period.daysElapsed) / CGFloat(period.days)
    }
}

/// The numbers of a budget or a line, under its name.
struct BudgetFiguresView: View {
    let figures: BudgetFigures
    let period: BudgetPeriod

    var body: some View {
        VStack(alignment: .leading, spacing: DGSpace.xs) {
            BudgetBar(figures: figures, elapsed: BudgetBar.elapsed(period))
            TrailingRow {
                Text(BudgetWords.left(figures)).font(.footnote).foregroundStyle(DGColor.ink2)
            } trailing: {
                if let percent = figures.usedPercent {
                    Text("\(percent)% used").font(.footnote).foregroundStyle(DGColor.ink2)
                }
            }
            ForEach(notes, id: \.self) { note in
                Text(note).font(.caption).foregroundStyle(DGColor.muted)
            }
        }
    }

    private var notes: [String] {
        [
            BudgetWords.projected(figures, early: period.earlyEstimate), BudgetWords.pending(figures),
            BudgetWords.carried(figures),
        ].compactMap { $0 }
    }
}

/// One budget in short: the card of the list and of Home.
struct BudgetSummaryView: View {
    let budget: Budget

    var body: some View {
        VStack(alignment: .leading, spacing: DGSpace.s) {
            TrailingRow {
                Text(budget.name).font(.headline).foregroundStyle(DGColor.ink)
            } trailing: {
                BudgetStatusLabel(status: budget.period.total.status)
            }
            Text(BudgetWords.spent(budget.period.total)).font(.dgFigureSmall).foregroundStyle(DGColor.ink)
            BudgetFiguresView(figures: budget.period.total, period: budget.period)
            Text(when).font(.caption).foregroundStyle(DGColor.muted)
        }
        .accessibilityElement(children: .combine)
    }

    private var when: String {
        [BudgetWords.period(budget.period.start, budget.period.end), BudgetWords.timeLeft(budget.period)]
            .joined(separator: " · ")
    }
}

struct BudgetsListView: View {
    let budgets: [Budget]
    var group: BudgetGroup?
    var isLoading = false
    var isOffline = false
    var onGroup: (BudgetGroup?) -> Void = { _ in }
    var onCreate: () -> Void = {}
    var destination: (Budget) -> AnyView = { _ in AnyView(EmptyView()) }
    var archivedDestination: () -> AnyView = { AnyView(EmptyView()) }

    var body: some View {
        let groups = BudgetGroup.present(in: budgets)
        // The chosen kind can lose its last budget: then every budget shows.
        let chosen = group.flatMap { groups.contains($0) ? $0 : nil }
        List {
            if !groups.isEmpty || isOffline {
                Section {
                    if !groups.isEmpty {
                        ChipRow(
                            items: [BudgetGroup?.none] + groups.map(BudgetGroup?.some), selected: chosen,
                            title: { $0?.title ?? String(localized: "All") }, onSelect: onGroup)
                    }
                    if isOffline { OfflineBanner() }
                }
                .listRowBackground(Color.clear)
                .listRowSeparator(.hidden)
                .listRowInsets(EdgeInsets())
            }
            if budgets.isEmpty {
                Section { empty }
            }
            ForEach(budgets.filter { chosen == nil || BudgetGroup.of($0.kind) == chosen }) { budget in
                Section {
                    NavigationLink {
                        destination(budget)
                    } label: {
                        BudgetSummaryView(budget: budget).padding(.vertical, DGSpace.xs)
                    }
                }
            }
            Section {
                Button("Make a budget", systemImage: "plus", action: onCreate)
                NavigationLink("Archived budgets", destination: { archivedDestination() })
            }
        }
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle("Money")
    }

    @ViewBuilder private var empty: some View {
        if isLoading {
            ProgressView().frame(maxWidth: .infinity)
        } else {
            VStack(alignment: .leading, spacing: DGSpace.xs) {
                Text("No budgets yet").font(.headline).foregroundStyle(DGColor.ink)
                Text("Choose an amount for a month, a pay cheque, a year or an event, and see how it is going.")
                    .font(.subheadline).foregroundStyle(DGColor.ink2)
            }
        }
    }
}

struct ArchivedBudgetsView: View {
    let budgets: [Budget]
    var isLoading = false
    var isBusy = false
    var message: String?
    var onBringBack: (Budget) -> Void = { _ in }

    var body: some View {
        List {
            if let message {
                Section { Text(message).font(.footnote).foregroundStyle(DGColor.negative) }
            }
            if budgets.isEmpty {
                if isLoading {
                    ProgressView().frame(maxWidth: .infinity)
                } else {
                    Text("None.").foregroundStyle(DGColor.muted)
                }
            }
            ForEach(budgets) { budget in
                TrailingRow {
                    VStack(alignment: .leading, spacing: DGSpace.xs) {
                        Text(budget.name).foregroundStyle(DGColor.ink)
                        Text(BudgetWords.kind(budget.kind)).font(.caption).foregroundStyle(DGColor.muted)
                    }
                } trailing: {
                    Button("Bring back") { onBringBack(budget) }.buttonStyle(.bordered).font(.footnote)
                }
            }
        }
        .disabled(isBusy)
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle("Archived budgets")
    }
}
