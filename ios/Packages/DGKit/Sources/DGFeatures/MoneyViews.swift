import DGDesign
import DGModels
import SwiftUI

/// Money tab (spec M1.1 §7): accounts grouped by kind, each with its native-currency balance and a
/// status badge. Pure view: the data and actions come in, so snapshot tests render it directly.
struct AccountsListView: View {
    let accounts: [AccountSummary]
    let savedAt: Date?
    let isOffline: Bool
    var destination: (AccountSummary) -> AnyView = { _ in AnyView(EmptyView()) }

    var body: some View {
        Group {
            if accounts.isEmpty {
                ScrollView {
                    DGEmptyState(
                        symbol: "building.columns", title: "No accounts yet",
                        message: "Accounts appear here once a bank is connected.")
                        .padding(DGSpace.l)
                }
            } else {
                List {
                    if isOffline {
                        Section { OfflineBanner() }.listRowBackground(Color.clear)
                    }
                    ForEach(Self.groups(accounts), id: \.title) { group in
                        Section(group.title) {
                            ForEach(group.accounts) { account in
                                NavigationLink {
                                    destination(account)
                                } label: {
                                    AccountRow(account: account)
                                }
                            }
                        }
                    }
                    if let savedAt {
                        Section {
                            Text("Updated \(savedAt, format: .relative(presentation: .named))")
                                .font(.caption).foregroundStyle(DGColor.muted)
                        }
                        .listRowBackground(Color.clear)
                    }
                }
                .scrollContentBackground(.hidden)
            }
        }
        .background(DGColor.bg)
        .navigationTitle("Money")
    }

    struct AccountGroup: Equatable {
        let title: String
        let accounts: [AccountSummary]
    }

    /// Kinds in the order people think of them: spending money first, debts, then the rest.
    nonisolated static let order: [(kind: String, title: LocalizedStringResource)] = [
        ("depository", "Bank accounts"), ("cash", "Cash"), ("credit_card", "Credit cards"),
        ("line_of_credit", "Lines of credit"), ("loan", "Loans"), ("mortgage", "Mortgages"),
        ("investment", "Investments"), ("fixed_income_holder", "GICs and bonds"), ("property", "Property"),
        ("other_asset", "Other assets"), ("other_liability", "Other debts"),
    ]

    static func groups(_ accounts: [AccountSummary]) -> [AccountGroup] {
        let visible = accounts.filter { !$0.hidden }
        var out: [AccountGroup] = order.compactMap { entry in
            let members = visible.filter { $0.kind == entry.kind }
            return members.isEmpty ? nil : AccountGroup(title: String(localized: entry.title), accounts: members)
        }
        let known = Set(order.map(\.kind))
        let rest = visible.filter { !known.contains($0.kind) }
        if !rest.isEmpty { out.append(AccountGroup(title: String(localized: "Other"), accounts: rest)) }
        return out
    }
}

struct AccountRow: View {
    let account: AccountSummary

    var body: some View {
        HStack(alignment: .firstTextBaseline) {
            VStack(alignment: .leading, spacing: DGSpace.xs) {
                Text(account.displayName).font(.body).foregroundStyle(DGColor.ink)
                StatusBadge(status: account.status, stale: account.stale)
            }
            Spacer()
            if let balance = account.balance {
                Text(balance.formatted())
                    .font(.dgFigureSmall)
                    .foregroundStyle(account.stale ? DGColor.muted : DGColor.ink)
            } else {
                Text("No balance").font(.footnote).foregroundStyle(DGColor.muted)
            }
        }
        .accessibilityElement(children: .combine)
    }
}

/// FR-009: what each account shows, in words and color (never color alone).
struct StatusBadge: View {
    let status: AccountStatus
    var stale = false

    var body: some View {
        Label(text, systemImage: symbol)
            .font(.caption.weight(.medium))
            .foregroundStyle(tint)
            .labelStyle(.titleAndIcon)
    }

    private var text: LocalizedStringKey {
        switch status {
        case .needsAttention: "Needs attention"
        case .disconnected: "Disconnected"
        case .syncing: "Syncing"
        case .manual: "Manual"
        case .synced: stale ? "May be out of date" : "Up to date"
        }
    }

    private var symbol: String {
        switch status {
        case .needsAttention: "exclamationmark.triangle.fill"
        case .disconnected: "link.badge.plus"
        case .syncing: "arrow.triangle.2.circlepath"
        case .manual: "pencil"
        case .synced: stale ? "clock.badge.exclamationmark" : "checkmark.circle.fill"
        }
    }

    private var tint: Color {
        switch status {
        case .needsAttention: DGColor.negative
        case .disconnected, .manual, .syncing: DGColor.muted
        case .synced: stale ? DGColor.warning : DGColor.accent
        }
    }
}

struct OfflineBanner: View {
    var body: some View {
        Label("Offline. Showing what was saved on this iPhone.", systemImage: "wifi.slash")
            .font(.footnote.weight(.medium))
            .foregroundStyle(DGColor.warning)
            .padding(DGSpace.m)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(DGColor.warningSoft, in: RoundedRectangle(cornerRadius: DGRadius.chip))
    }
}

/// Account detail: balance with its date, how far back history goes, and transactions (pending
/// labelled, possible duplicates with Confirm / Not a duplicate).
struct AccountDetailView: View {
    let detail: AccountDetail
    let transactions: [BankTransaction]
    let hasMore: Bool
    var onDecide: (BankTransaction, Bool) -> Void = { _, _ in }
    var onLoadMore: () -> Void = {}
    /// Set for manual and imported accounts, which have no live feed to update their balance.
    var onUpdateBalance: (() -> Void)?
    var onImport: (() -> Void)?
    /// "Type and plan"; also "Change" when the type is a guess.
    var onEditType: (() -> Void)?
    var onConfirmType: () -> Void = {}

    var body: some View {
        List {
            if detail.typeIsGuessed, let onEditType {
                GuessedTypeSection(account: detail.account, onConfirm: onConfirmType, onChange: onEditType)
            }
            Section {
                VStack(alignment: .leading, spacing: DGSpace.xs) {
                    if let balance = detail.account.balance {
                        Text(balance.formatted()).font(.dgFigure).foregroundStyle(DGColor.ink)
                    } else {
                        Text("No balance yet").font(.title3).foregroundStyle(DGColor.muted)
                    }
                    if let asOf = detail.account.balanceAsOf {
                        Text("As of \(asOf, format: .dateTime.month(.abbreviated).day().hour().minute())")
                            .font(.caption).foregroundStyle(DGColor.muted)
                    }
                    StatusBadge(status: detail.account.status, stale: detail.account.stale)
                    if let from = detail.historyFrom {
                        Text("History from \(Self.dayFormat.format(from))")
                            .font(.caption).foregroundStyle(DGColor.muted)
                    }
                }
                .accessibilityElement(children: .combine)
                if onUpdateBalance != nil || onImport != nil {
                    HStack {
                        if let onUpdateBalance { Button("Update balance", action: onUpdateBalance) }
                        if let onImport { Button("Import a statement", action: onImport) }
                    }
                    .buttonStyle(.bordered)
                    .font(.footnote)
                }
            }
            if let onEditType {
                Section {
                    Button(action: onEditType) {
                        LabeledContent("Type") {
                            Text(AccountWords.type(detail.account)).foregroundStyle(DGColor.accent)
                        }
                    }
                    .foregroundStyle(DGColor.ink)
                }
            }
            Section("Transactions") {
                if transactions.isEmpty {
                    Text("No transactions yet.").foregroundStyle(DGColor.muted)
                }
                ForEach(transactions) { txn in
                    TransactionRow(txn: txn, onDecide: onDecide)
                }
                if hasMore {
                    Button("Show more", action: onLoadMore)
                }
            }
        }
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle(detail.account.displayName)
    }

    nonisolated static let dayFormat: Date.FormatStyle = {
        var style = Date.FormatStyle(date: .abbreviated, time: .omitted)
        // A calendar day (midnight UTC). Callers format to a String: `Text(_:format:)` would apply
        // the screen's time zone and show the day before in Canada.
        style.timeZone = TimeZone(identifier: "UTC") ?? .gmt
        return style
    }()
}

struct TransactionRow: View {
    let txn: BankTransaction
    var onDecide: (BankTransaction, Bool) -> Void = { _, _ in }

    var body: some View {
        VStack(alignment: .leading, spacing: DGSpace.s) {
            HStack(alignment: .firstTextBaseline) {
                VStack(alignment: .leading, spacing: DGSpace.xs) {
                    Text(txn.description).foregroundStyle(DGColor.ink).lineLimit(2)
                    HStack(spacing: DGSpace.s) {
                        if txn.pending {
                            Text("Pending").font(.caption.weight(.medium)).foregroundStyle(DGColor.warning)
                        } else if let day = txn.postedOn {
                            Text(AccountDetailView.dayFormat.format(day)).font(.caption).foregroundStyle(DGColor.muted)
                        }
                        if txn.duplicateReviewId != nil && txn.duplicateStatus != .dismissed {
                            Text(txn.duplicateStatus == .confirmed ? "Duplicate" : "Possible duplicate")
                                .font(.caption.weight(.medium)).foregroundStyle(DGColor.negative)
                        }
                    }
                }
                Spacer()
                Text(txn.amount.formatted())
                    .font(.dgFigureSmall)
                    .foregroundStyle(txn.amount.minorUnits < 0 ? DGColor.ink : DGColor.accent)
            }
            .accessibilityElement(children: .combine)
            if txn.needsDuplicateDecision {
                Text("Not counted in totals until you decide.").font(.caption).foregroundStyle(DGColor.ink2)
                HStack {
                    Button("Confirm duplicate") { onDecide(txn, true) }
                    Button("Not a duplicate") { onDecide(txn, false) }
                }
                .buttonStyle(.bordered)
                .font(.footnote)
            }
        }
    }
}
