import DGDesign
import DGModels
import SwiftUI

// Settings › Categories, Activity and Claude suggestions (spec M1.8 §7). Pure views.

struct CategoriesView: View {
    let categories: [LedgerCategory]
    var isOffline = false
    var message: String?
    var onRename: (LedgerCategory) -> Void = { _ in }
    var onSetHidden: (LedgerCategory, Bool) -> Void = { _, _ in }

    var body: some View {
        List {
            if isOffline { Section { OfflineBanner() }.listRowBackground(Color.clear) }
            if let message {
                Section { Text(message).font(.footnote).foregroundStyle(DGColor.negative) }
            }
            Section {
                if own.isEmpty { Text("None yet.").foregroundStyle(DGColor.muted) }
                ForEach(own) { category in
                    VStack(alignment: .leading, spacing: DGSpace.s) {
                        VStack(alignment: .leading, spacing: DGSpace.xs) {
                            Text(category.name).foregroundStyle(category.hidden ? DGColor.muted : DGColor.ink)
                            Text(line(category)).font(.caption).foregroundStyle(DGColor.muted)
                        }
                        .accessibilityElement(children: .combine)
                        HStack {
                            Button("Rename") { onRename(category) }
                            Button(category.hidden ? "Show again" : "Hide") { onSetHidden(category, !category.hidden) }
                        }
                        .buttonStyle(.bordered)
                        .font(.footnote)
                    }
                }
            } header: {
                Text("Your own")
            } footer: {
                Text("Hiding keeps past transactions as they are. The category just can't be chosen any more.")
            }
            ForEach(CategoryGroup.all(categories.filter(\.system))) { group in
                Section(group.parent.name) {
                    ForEach(group.members.filter { $0.id != group.id }) { category in
                        Text(category.name).foregroundStyle(DGColor.ink2)
                    }
                }
            }
        }
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle("Categories")
    }

    private var own: [LedgerCategory] { categories.filter { !$0.system } }

    private func line(_ category: LedgerCategory) -> String {
        let parent = categories.first { $0.id == category.parentId }?.name
        return [parent, category.hidden ? String(localized: "Hidden") : nil].compactMap { $0 }.joined(separator: " · ")
    }
}

/// A category of the household's own, under one of the headings.
struct NewCategoryView: View {
    let parents: [LedgerCategory]
    var isBusy = false
    var message: String?
    var onSave: (_ name: String, _ parent: UUID) -> Void = { _, _ in }

    @State private var name = ""
    @State private var parent: UUID?

    var body: some View {
        Form {
            Section {
                TextField("Name", text: $name)
                Picker("Under", selection: $parent) {
                    Text("Choose").tag(UUID?.none)
                    ForEach(parents) { Text($0.name).tag(UUID?.some($0.id)) }
                }
            }
            if let message {
                Section { Text(message).font(.footnote).foregroundStyle(DGColor.negative) }
            }
            Section {
                Button("Save") { if let parent { onSave(name, parent) } }
                    .disabled(LedgerWords.trimmed(name).isEmpty || parent == nil || isBusy)
            }
        }
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle("New category")
    }

    /// Headings a new category can go under: everything except transfers.
    static func parents(_ categories: [LedgerCategory]) -> [LedgerCategory] {
        CategoryGroup.all(categories).map(\.parent).filter { $0.group != "transfer" }
    }
}

struct ActivityView: View {
    let entries: [ActivityEntry]
    var isLoading = false
    var isOffline = false
    var hasMore = false
    var onUndo: (ActivityEntry) -> Void = { _ in }
    var onLoadMore: () -> Void = {}

    var body: some View {
        List {
            if isOffline { Section { OfflineBanner() }.listRowBackground(Color.clear) }
            if entries.isEmpty {
                if isLoading {
                    ProgressView().frame(maxWidth: .infinity)
                } else {
                    Text("Nobody changed anything yet.").foregroundStyle(DGColor.muted)
                }
            }
            ForEach(entries) { entry in
                HStack(alignment: .firstTextBaseline) {
                    VStack(alignment: .leading, spacing: DGSpace.xs) {
                        Text(Self.title(entry)).foregroundStyle(DGColor.ink)
                        HStack(spacing: DGSpace.xs) {
                            Text(entry.by ?? String(localized: "DollarGuru"))
                            Text(entry.at, format: .dateTime.month(.abbreviated).day().hour().minute())
                        }
                        .font(.caption).foregroundStyle(DGColor.muted)
                        if entry.undone {
                            Text("Undone").font(.caption.weight(.medium)).foregroundStyle(DGColor.muted)
                        }
                    }
                    .accessibilityElement(children: .combine)
                    Spacer()
                    if entry.canUndo {
                        Button("Undo") { onUndo(entry) }.buttonStyle(.bordered).font(.footnote)
                    }
                }
            }
            if hasMore { Button("Show more", action: onLoadMore) }
        }
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle("Activity")
    }

    static func title(_ entry: ActivityEntry) -> String {
        let action = LedgerWords.action(entry.action)
        return entry.transactions > 1 ? "\(action) (\(entry.transactions))" : action
    }
}

/// Each person agrees for themselves. What is sent, and what never is, comes before the switch
/// (docs/06 §1c: keep the two lists the same).
struct ClaudeSuggestionsView: View {
    let state: ClaudeSuggestions?
    let accounts: [AccountSummary]
    var isBusy = false
    var isOffline = false
    var message: String?
    var onAgree: (Bool) -> Void = { _ in }
    var onExclude: (AccountSummary, Bool) -> Void = { _, _ in }

    var body: some View {
        List {
            if isOffline { Section { OfflineBanner() }.listRowBackground(Color.clear) }
            Section {
                Text("When nothing else recognizes a shop, Claude can suggest a category. You confirm it in Review.")
                    .foregroundStyle(DGColor.ink)
            }
            Section("What is sent") {
                Text(
                    """
                    The shop's name without long numbers, whether money went in or out, the kind of account, and \
                    our list of categories.
                    """
                )
                .font(.footnote).foregroundStyle(DGColor.ink2)
            }
            Section("What is never sent") {
                Text(
                    """
                    Amounts, dates, balances, account names or numbers, e-Transfers, cheques, pay, transfers, and \
                    anything with the name of someone in your household.
                    """
                )
                .font(.footnote).foregroundStyle(DGColor.ink2)
            }
            if let message {
                Section { Text(message).font(.footnote).foregroundStyle(DGColor.negative) }
            }
            if let state {
                consent(state)
                if state.agreed { exclusions(state) }
            } else {
                Section { ProgressView().frame(maxWidth: .infinity) }
            }
        }
        .disabled(isBusy)
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle("Claude suggestions")
    }

    private func consent(_ state: ClaudeSuggestions) -> some View {
        Section {
            Toggle("I agree", isOn: Binding(get: { state.agreed }, set: { onAgree($0) }))
            ForEach(state.members) { member in
                LabeledContent(member.name) {
                    Text(member.agreed ? "Agreed" : "Not yet")
                        .foregroundStyle(member.agreed ? DGColor.accent : DGColor.muted)
                }
            }
        } footer: {
            Text("Everyone agrees for themselves. An account is used only when all its owners agreed.")
        }
    }

    private func exclusions(_ state: ClaudeSuggestions) -> some View {
        Section {
            ForEach(accounts.filter { !$0.hidden }) { account in
                Toggle(
                    account.displayName,
                    isOn: Binding(
                        get: { !state.excludedAccounts.contains(account.id) }, set: { onExclude(account, !$0) }))
            }
        } header: {
            Text("Accounts")
        } footer: {
            Text("Switch an account off to keep its shops away from Claude.")
        }
    }
}
