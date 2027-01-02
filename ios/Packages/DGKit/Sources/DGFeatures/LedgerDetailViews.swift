import DGDesign
import DGModels
import SwiftUI

// One transaction and its history (spec M1.8 §7). Pure views.

struct LedgerDetailActions {
    var changeCategory: () -> Void = {}
    var split: () -> Void = {}
    var editNote: () -> Void = {}
    var setExcluded: (Bool) -> Void = { _ in }
    var linkTransfer: () -> Void = {}
    /// The transfer, and whether it is one.
    var decideTransfer: (UUID, Bool) -> Void = { _, _ in }
    var changeBudget: (CountsIn) -> Void = { _ in }
}

struct LedgerDetailView: View {
    let detail: LedgerDetail
    let accounts: [UUID: String]
    /// The running budgets, and whether it counts there (spec M1.9 §7).
    var budgets: [CountsIn] = []
    var isOffline = false
    var isBusy = false
    var message: String?
    var actions = LedgerDetailActions()
    var history: () -> AnyView = { AnyView(EmptyView()) }

    private var transaction: LedgerTransaction { detail.transaction }

    var body: some View {
        List {
            if isOffline { Section { OfflineBanner() }.listRowBackground(Color.clear) }
            if let message {
                Section { Text(message).font(.footnote).foregroundStyle(DGColor.negative) }
            }
            Section { summary }
            categorySection
            if detail.splits.count > 1 { splitSection }
            transferSection
            if !budgets.isEmpty { budgetSection }
            noteSection
            Section {
                Toggle(
                    "Leave out of totals",
                    isOn: Binding(get: { transaction.excluded }, set: { actions.setExcluded($0) }))
            } footer: {
                Text("It stays in the list, but doesn't count as spending or income.")
            }
            Section {
                NavigationLink("History", destination: { history() })
            }
        }
        .disabled(isBusy)
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle(transaction.title)
        .navigationBarTitleDisplayMode(.inline)
    }

    private var summary: some View {
        VStack(alignment: .leading, spacing: DGSpace.xs) {
            Text(transaction.amount.formatted()).font(.dgFigure).foregroundStyle(DGColor.ink)
            Text(transaction.title).font(.headline).foregroundStyle(DGColor.ink)
            if transaction.merchantName != nil {
                Text(transaction.description).font(.caption).foregroundStyle(DGColor.muted)
            }
            Text(whenAndWhere).font(.footnote).foregroundStyle(DGColor.ink2)
        }
        .accessibilityElement(children: .combine)
    }

    private var whenAndWhere: String {
        let day = transaction.postedOn.map(AccountDetailView.dayFormat.format) ?? String(localized: "Pending")
        return [day, accounts[transaction.accountId]].compactMap { $0 }.joined(separator: " · ")
    }

    private var categorySection: some View {
        Section("Category") {
            Button(action: actions.changeCategory) {
                HStack {
                    Text(categoryName).foregroundStyle(DGColor.ink)
                    Spacer()
                    Text("Change").foregroundStyle(DGColor.accent)
                }
            }
            if !detail.why.isEmpty {
                VStack(alignment: .leading, spacing: DGSpace.xs) {
                    Text("Why this category?").font(.caption.weight(.medium)).foregroundStyle(DGColor.ink2)
                    Text(detail.why).font(.footnote).foregroundStyle(DGColor.ink2)
                    if transaction.needsReview {
                        Label("Needs your review", systemImage: "questionmark.circle")
                            .font(.caption.weight(.medium)).foregroundStyle(DGColor.warning)
                    }
                }
                .accessibilityElement(children: .combine)
            }
            Button(detail.splits.count > 1 ? "Change the split" : "Split over categories", action: actions.split)
        }
    }

    private var categoryName: String {
        if detail.splits.count > 1 { return String(localized: "Split in \(detail.splits.count)") }
        return transaction.category?.name ?? String(localized: "No category yet")
    }

    private var splitSection: some View {
        Section("Split") {
            ForEach(Array(detail.splits.enumerated()), id: \.offset) { _, split in
                TrailingRow {
                    VStack(alignment: .leading, spacing: DGSpace.xs) {
                        Text(split.category.name).foregroundStyle(DGColor.ink)
                        if let memo = split.memo {
                            Text(memo).font(.caption).foregroundStyle(DGColor.muted)
                        }
                    }
                } trailing: {
                    AmountText(amount: split.amount)
                }
                .accessibilityElement(children: .combine)
            }
        }
    }

    private var transferSection: some View {
        Section("Transfer") {
            ForEach(detail.transfers) { side in
                TransferSideView(side: side, accounts: accounts) { actions.decideTransfer(side.id, $0) }
            }
            if !detail.transfers.contains(where: \.linked) {
                Button("Link to another transaction", action: actions.linkTransfer)
            }
        }
    }

    private var budgetSection: some View {
        Section("Counts in") {
            ForEach(budgets) { entry in
                Button {
                    actions.changeBudget(entry)
                } label: {
                    HStack {
                        VStack(alignment: .leading, spacing: DGSpace.xs) {
                            Text(entry.name).foregroundStyle(DGColor.ink)
                            Text(BudgetWords.countsIn(entry)).font(.caption).foregroundStyle(DGColor.muted)
                        }
                        Spacer()
                        Text("Change").foregroundStyle(DGColor.accent)
                    }
                }
                .accessibilityElement(children: .combine)
            }
        }
    }

    private var noteSection: some View {
        Section("Note and tags") {
            if let note = transaction.note {
                Text(note).font(.subheadline).foregroundStyle(DGColor.ink)
            }
            if !transaction.tags.isEmpty {
                Label(transaction.tags.joined(separator: ", "), systemImage: "tag")
                    .font(.footnote).foregroundStyle(DGColor.ink2)
            }
            Button(
                transaction.note == nil && transaction.tags.isEmpty ? "Add a note or tags" : "Edit",
                action: actions.editNote)
        }
    }
}

/// The other side of a transfer: linked, or suggested with the choice to confirm it.
struct TransferSideView: View {
    let side: TransferSide
    let accounts: [UUID: String]
    var onDecide: (Bool) -> Void = { _ in }

    var body: some View {
        VStack(alignment: .leading, spacing: DGSpace.s) {
            TrailingRow {
                VStack(alignment: .leading, spacing: DGSpace.xs) {
                    Text(heading).foregroundStyle(DGColor.ink)
                    Text(line).font(.caption).foregroundStyle(DGColor.muted)
                    if let rate = side.fxRate {
                        Text("Exchange rate \(rate)").font(.caption).foregroundStyle(DGColor.muted)
                    }
                }
            } trailing: {
                AmountText(amount: side.other.amount, isTransfer: true)
            }
            .accessibilityElement(children: .combine)
            HStack {
                if !side.linked { Button("Link them") { onDecide(true) } }
                Button("Not a transfer") { onDecide(false) }
            }
            .buttonStyle(.bordered)
            .font(.footnote)
        }
    }

    private var heading: String {
        let account = accounts[side.other.accountId] ?? String(localized: "another account")
        if !side.linked { return String(localized: "Maybe with \(account)") }
        return side.other.isOut ? String(localized: "From \(account)") : String(localized: "To \(account)")
    }

    private var line: String {
        let day = side.other.postedOn.map(AccountDetailView.dayFormat.format) ?? String(localized: "Pending")
        return "\(day) · \(side.other.description)"
    }
}

/// Every version, newest first. Nothing is ever overwritten.
struct LedgerHistoryView: View {
    let versions: [LedgerVersion]
    var isLoading = false

    var body: some View {
        List {
            if versions.isEmpty {
                if isLoading {
                    ProgressView().frame(maxWidth: .infinity)
                } else {
                    Text("No changes yet.").foregroundStyle(DGColor.muted)
                }
            }
            ForEach(versions) { version in
                VStack(alignment: .leading, spacing: DGSpace.xs) {
                    Text(version.categories.map(\.name).joined(separator: ", ")).foregroundStyle(DGColor.ink)
                    Text(version.why).font(.footnote).foregroundStyle(DGColor.ink2)
                    if let note = version.note {
                        Text("Note: \(note)").font(.footnote).foregroundStyle(DGColor.ink2)
                    }
                    if !version.tags.isEmpty {
                        Text("Tags: \(version.tags.joined(separator: ", "))")
                            .font(.footnote).foregroundStyle(DGColor.ink2)
                    }
                    if version.excluded {
                        Text("Left out of totals").font(.footnote).foregroundStyle(DGColor.ink2)
                    }
                    ByLine(by: version.by, at: version.at)
                }
                .padding(.vertical, DGSpace.xs)
                .accessibilityElement(children: .combine)
            }
        }
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle("History")
    }
}
