import DGDesign
import DGModels
import SwiftUI

// Money › Transactions (spec M1.8 §7). Pure views: data and actions come in, so snapshot tests
// render them directly. The screens bound to the live model are in LedgerScreens.swift.

enum MoneySection: String, CaseIterable, Identifiable {
    case accounts, transactions, budgets
    var id: String { rawValue }
}

struct MoneySectionPicker: View {
    @Binding var section: MoneySection

    var body: some View {
        Picker("Show", selection: $section) {
            Text("Accounts").tag(MoneySection.accounts)
            Text("Transactions").tag(MoneySection.transactions)
            Text("Budgets").tag(MoneySection.budgets)
        }
        .pickerStyle(.segmented)
    }
}

extension View {
    /// The three segments in the navigation bar, in place of the title.
    func moneySections(_ section: Binding<MoneySection>) -> some View {
        toolbar { ToolbarItem(placement: .principal) { MoneySectionPicker(section: section) } }
            .navigationBarTitleDisplayMode(.inline)
    }
}

/// Text with an amount at the end of the line. At accessibility text sizes the amount goes below,
/// so a number is never broken in the middle.
struct TrailingRow<Leading: View, Trailing: View>: View {
    @ViewBuilder let leading: Leading
    @ViewBuilder let trailing: Trailing
    @Environment(\.dynamicTypeSize) private var textSize

    var body: some View {
        if textSize.isAccessibilitySize {
            VStack(alignment: .leading, spacing: DGSpace.xs) {
                leading
                trailing
            }
        } else {
            HStack(alignment: .firstTextBaseline) {
                leading
                Spacer()
                trailing
            }
        }
    }
}

/// Who did something and when, on one line while it fits.
struct ByLine: View {
    let by: String?
    let at: Date

    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: DGSpace.xs) { parts }
            VStack(alignment: .leading, spacing: 0) { parts }
        }
        .font(.caption).foregroundStyle(DGColor.muted)
    }

    @ViewBuilder private var parts: some View {
        Text(by ?? String(localized: "DollarGuru"))
        Text(at, format: .dateTime.month(.abbreviated).day().hour().minute())
    }
}

struct LedgerListView: View {
    let transactions: [LedgerTransaction]
    /// Account names by id.
    let accounts: [UUID: String]
    var filter = LedgerQuery.View.all
    var isSearching = false
    var isLoading = false
    var isOffline = false
    var hasMore = false
    var reviewCount = 0
    var onFilter: (LedgerQuery.View) -> Void = { _ in }
    var onLoadMore: () -> Void = {}
    var destination: (LedgerTransaction) -> AnyView = { _ in AnyView(EmptyView()) }
    var reviewDestination: () -> AnyView = { AnyView(EmptyView()) }

    var body: some View {
        List {
            Section {
                FilterChips(selected: filter, onSelect: onFilter)
                if isOffline { OfflineBanner() }
            }
            .listRowBackground(Color.clear)
            .listRowSeparator(.hidden)
            .listRowInsets(EdgeInsets())
            if reviewCount > 0, !isSearching, filter == .all || filter == .review {
                Section {
                    NavigationLink {
                        reviewDestination()
                    } label: {
                        Label(Self.reviewTitle(reviewCount), systemImage: "checklist")
                            .foregroundStyle(DGColor.accent)
                    }
                }
            }
            if transactions.isEmpty {
                Section { empty }
            }
            ForEach(Self.days(transactions)) { day in
                Section(day.title) {
                    ForEach(day.transactions) { transaction in
                        NavigationLink {
                            destination(transaction)
                        } label: {
                            LedgerRow(transaction: transaction, account: accounts[transaction.accountId])
                        }
                    }
                }
            }
            if hasMore {
                Section { Button("Show more", action: onLoadMore) }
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
            Text(Self.emptyText(filter, isSearching: isSearching)).foregroundStyle(DGColor.muted)
        }
    }

    static func reviewTitle(_ n: Int) -> String {
        n == 1 ? String(localized: "1 transaction needs you") : String(localized: "\(n) transactions need you")
    }

    static func emptyText(_ filter: LedgerQuery.View, isSearching: Bool) -> String {
        if isSearching { return String(localized: "Nothing matches.") }
        return switch filter {
        case .all: String(localized: "No transactions yet.")
        case .review: String(localized: "Nothing to review.")
        case .income: String(localized: "No income yet.")
        case .transfers: String(localized: "No transfers yet.")
        }
    }

    struct Day: Identifiable, Equatable {
        let day: Date?
        let transactions: [LedgerTransaction]
        var id: Date { day ?? .distantFuture }
        var title: String {
            day.map(AccountDetailView.dayFormat.format) ?? String(localized: "Pending")
        }
    }

    /// The server's order, cut where the day changes (pending rows come first).
    static func days(_ transactions: [LedgerTransaction]) -> [Day] {
        var out: [Day] = []
        for transaction in transactions {
            if let last = out.last, last.day == transaction.postedOn {
                out[out.count - 1] = Day(day: last.day, transactions: last.transactions + [transaction])
            } else {
                out.append(Day(day: transaction.postedOn, transactions: [transaction]))
            }
        }
        return out
    }
}

/// The four filters.
struct FilterChips: View {
    let selected: LedgerQuery.View
    var onSelect: (LedgerQuery.View) -> Void = { _ in }

    var body: some View {
        ChipRow(items: LedgerQuery.View.allCases, selected: selected, title: LedgerWords.view, onSelect: onSelect)
    }
}

/// One choice out of a few. The chips scroll sideways, so large text never cuts a name off.
struct ChipRow<Item: Hashable>: View {
    let items: [Item]
    let selected: Item
    let title: (Item) -> String
    var onSelect: (Item) -> Void = { _ in }

    var body: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: DGSpace.s) {
                ForEach(items, id: \.self) { item in
                    Button {
                        onSelect(item)
                    } label: {
                        Text(title(item))
                            .font(.subheadline.weight(.medium))
                            .padding(.horizontal, DGSpace.m)
                            .padding(.vertical, DGSpace.s)
                            .foregroundStyle(item == selected ? DGColor.onAccent : DGColor.ink2)
                            .background(item == selected ? DGColor.accent : DGColor.paper, in: Capsule())
                            .overlay(Capsule().strokeBorder(DGColor.line, lineWidth: item == selected ? 0 : 1))
                    }
                    .buttonStyle(.plain)
                    .accessibilityAddTraits(item == selected ? .isSelected : [])
                }
            }
            .padding(.vertical, DGSpace.xs)
        }
    }
}

struct LedgerRow: View {
    let transaction: LedgerTransaction
    var account: String?

    var body: some View {
        TrailingRow {
            VStack(alignment: .leading, spacing: DGSpace.xs) {
                Text(transaction.title).foregroundStyle(DGColor.ink).lineLimit(2)
                Text(subtitle).font(.caption).foregroundStyle(DGColor.muted)
                if transaction.needsReview {
                    Label("Review", systemImage: "questionmark.circle")
                        .font(.caption.weight(.medium)).foregroundStyle(DGColor.warning)
                }
                if transaction.excluded {
                    Label("Left out of totals", systemImage: "eye.slash")
                        .font(.caption.weight(.medium)).foregroundStyle(DGColor.muted)
                }
            }
        } trailing: {
            AmountText(amount: transaction.amount, isTransfer: transaction.transferId != nil)
        }
        .accessibilityElement(children: .combine)
    }

    private var subtitle: String {
        var parts = [transaction.category?.name ?? String(localized: "No category yet")]
        if transaction.splitCount > 1 { parts[0] = String(localized: "Split in \(transaction.splitCount)") }
        if let account { parts.append(account) }
        return parts.joined(separator: " · ")
    }
}

/// Money in is green, money out is plain, and a transfer is neither.
struct AmountText: View {
    let amount: Money
    var isTransfer = false

    var body: some View {
        Text(amount.formatted())
            .font(.dgFigureSmall)
            .foregroundStyle(tint)
    }

    private var tint: Color {
        if isTransfer { return DGColor.ink2 }
        return amount.minorUnits < 0 ? DGColor.ink : DGColor.accent
    }
}

/// What was just done, with Undo, above the tab bar.
struct LedgerNoticeBar: View {
    let notice: LedgerNotice
    var onUndo: (UUID) -> Void = { _ in }
    var onClose: () -> Void = {}

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: DGSpace.m) {
            Text(notice.text).font(.footnote).foregroundStyle(DGColor.ink)
                .frame(maxWidth: .infinity, alignment: .leading)
            if let edit = notice.editId {
                Button("Undo") { onUndo(edit) }.font(.footnote.weight(.semibold))
            }
            Button(action: onClose) {
                Image(systemName: "xmark").accessibilityLabel(Text("Close"))
            }
            .font(.footnote)
        }
        .tint(DGColor.accent)
        .padding(DGSpace.m)
        .background(DGColor.paper, in: RoundedRectangle(cornerRadius: DGRadius.chip))
        .overlay(RoundedRectangle(cornerRadius: DGRadius.chip).strokeBorder(DGColor.line, lineWidth: 1))
        .padding(.horizontal, DGSpace.l)
        .padding(.bottom, DGSpace.s)
    }
}
