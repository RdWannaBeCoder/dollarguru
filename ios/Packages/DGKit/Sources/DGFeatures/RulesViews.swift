import DGDesign
import DGModels
import SwiftUI

// Settings › Rules (spec M1.8 §3.4). Pure views.

struct RulesListView: View {
    let proposals: [LedgerRule]
    /// In the order they are tried.
    let rules: [LedgerRule]
    var isLoading = false
    var isBusy = false
    var isOffline = false
    var message: String?
    var onSet: (LedgerRule, LedgerRule.Status) -> Void = { _, _ in }
    var onReorder: ([UUID]) -> Void = { _ in }
    var onEdit: (LedgerRule) -> Void = { _ in }

    var body: some View {
        List {
            if isOffline { Section { OfflineBanner() }.listRowBackground(Color.clear) }
            if let message {
                Section { Text(message).font(.footnote).foregroundStyle(DGColor.negative) }
            }
            if !proposals.isEmpty {
                Section {
                    ForEach(proposals) { rule in
                        VStack(alignment: .leading, spacing: DGSpace.s) {
                            Text(rule.summary).foregroundStyle(DGColor.ink)
                            HStack {
                                Button("Use this rule") { onSet(rule, .active) }
                                Button("No thanks") { onSet(rule, .dismissed) }
                            }
                            .buttonStyle(.bordered)
                            .font(.footnote)
                        }
                    }
                } header: {
                    Text("Suggested")
                } footer: {
                    Text("You made the same choice twice. Nothing changes until you say yes.")
                }
            }
            Section {
                if rules.isEmpty {
                    if isLoading {
                        ProgressView().frame(maxWidth: .infinity)
                    } else {
                        Text("No rules yet.").foregroundStyle(DGColor.muted)
                    }
                }
                ForEach(rules) { rule in
                    Button { onEdit(rule) } label: { RuleRow(rule: rule) }
                }
                .onMove { from, to in
                    var ids = rules.map(\.id)
                    ids.move(fromOffsets: from, toOffset: to)
                    onReorder(ids)
                }
            } header: {
                Text("Your rules")
            } footer: {
                Text("Tried from the top: the first one that fits decides. What you sorted yourself is never changed.")
            }
        }
        .disabled(isBusy)
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle("Rules")
    }
}

struct RuleRow: View {
    let rule: LedgerRule

    var body: some View {
        VStack(alignment: .leading, spacing: DGSpace.xs) {
            if let name = rule.name { Text(name).font(.headline).foregroundStyle(DGColor.ink) }
            Text(rule.summary)
                .font(rule.name == nil ? .body : .subheadline)
                .foregroundStyle(rule.status == .active ? DGColor.ink : DGColor.muted)
            if !rule.usable {
                Label("Skipped: its category is gone or hidden", systemImage: "exclamationmark.triangle.fill")
                    .font(.caption.weight(.medium)).foregroundStyle(DGColor.negative)
            } else if rule.status == .disabled {
                Label("Off", systemImage: "pause.circle").font(.caption.weight(.medium)).foregroundStyle(DGColor.muted)
            } else {
                Text("Used \(LedgerWords.times(rule.hits))").font(.caption).foregroundStyle(DGColor.muted)
            }
        }
        .accessibilityElement(children: .combine)
    }
}

/// Make or change a rule, and see what it would do before saving it.
struct RuleEditorView: View {
    @Binding var form: RuleForm
    let categories: [LedgerCategory]
    let accounts: [AccountSummary]
    var preview: RulePreview?
    var isBusy = false
    var message: String?
    var onPreview: (RuleDraft) -> Void = { _ in }
    var onSave: (RuleDraft) -> Void = { _ in }

    var body: some View {
        Form {
            if let summary = form.summary {
                Section("Now") { Text(summary).foregroundStyle(DGColor.ink2) }
            }
            conditions
            actions
            Section {
                Button("See what it would do") { if let draft = form.draft { onPreview(draft) } }
                    .disabled(form.draft == nil || isBusy)
                if let preview { RulePreviewView(preview: preview) }
            }
            Section {
                Toggle("Change past transactions too", isOn: $form.applyToPast)
            } footer: {
                Text("Off: only what arrives from now on. What you sorted yourself is never changed.")
            }
            if let message {
                Section { Text(message).font(.footnote).foregroundStyle(DGColor.negative) }
            }
            Section {
                Button("Save") { if let draft = form.draft { onSave(draft) } }
                    .disabled(form.draft == nil || isBusy)
            } footer: {
                if form.draft == nil { Text("A rule needs at least one \"when\" and one \"then\".") }
            }
        }
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle(form.id == nil ? "New rule" : "Rule")
    }

    private var conditions: some View {
        Section {
            if form.hasMerchant { Text("It is from this rule's shop").foregroundStyle(DGColor.ink2) }
            Picker("Description", selection: $form.match) {
                Text("contains").tag(RuleConditions.TextMatch.contains)
                Text("starts with").tag(RuleConditions.TextMatch.startsWith)
                Text("is exactly").tag(RuleConditions.TextMatch.equals)
            }
            TextField("Words in the description", text: $form.words)
                .autocorrectionDisabled()
                .textInputAutocapitalization(.never)
            Picker("Money", selection: $form.direction) {
                Text("in or out").tag(MoneyDirection?.none)
                Text("going out").tag(MoneyDirection?.some(.outgoing))
                Text("coming in").tag(MoneyDirection?.some(.incoming))
            }
            TextField("At least", text: $form.minSize).keyboardType(.decimalPad)
            TextField("At most", text: $form.maxSize).keyboardType(.decimalPad)
            NavigationLink {
                AccountPicksView(accounts: accounts, picked: $form.accountIds)
            } label: {
                LabeledContent("Accounts", value: accountsTitle)
            }
        } header: {
            Text("When")
        } footer: {
            Text("Everything you fill in must fit.")
        }
    }

    private var actions: some View {
        Section("Then") {
            NavigationLink {
                CategoryPickerView(categories: categories, selected: form.categoryId, goesBack: true) {
                    form.categoryId = $0.id
                }
            } label: {
                LabeledContent(
                    "Category",
                    value: categories.first { $0.id == form.categoryId }?.name ?? String(localized: "Choose"))
            }
            Toggle("Leave out of totals", isOn: $form.exclude)
            TextField("Add tags", text: $form.tags).textInputAutocapitalization(.never)
            TextField("Name of the rule (optional)", text: $form.name)
        }
    }

    private var accountsTitle: String {
        switch form.accountIds.count {
        case 0: String(localized: "Any")
        case 1: accounts.first { $0.id == form.accountIds.first }?.displayName ?? String(localized: "1 account")
        default: String(localized: "\(form.accountIds.count) accounts")
        }
    }
}

struct RulePreviewView: View {
    let preview: RulePreview

    var body: some View {
        VStack(alignment: .leading, spacing: DGSpace.s) {
            Text(Self.text(preview)).font(.subheadline).foregroundStyle(DGColor.ink)
            ForEach(preview.samples) { sample in
                ReviewSampleRow(
                    transaction: sample.transaction,
                    account: sample.changes ? String(localized: "would change") : String(localized: "stays as it is"))
            }
        }
    }

    static func text(_ p: RulePreview) -> String {
        var parts = [String(localized: "Fits \(LedgerWords.count(p.matches)) so far and would change \(p.changes).")]
        if p.decidedByYou > 0 { parts.append(String(localized: "You sorted \(p.decidedByYou) of them yourself.")) }
        return parts.joined(separator: " ")
    }
}

/// None ticked means every account.
struct AccountPicksView: View {
    let accounts: [AccountSummary]
    @Binding var picked: [UUID]

    var body: some View {
        List {
            Section {
                ForEach(accounts.filter { !$0.hidden }) { account in
                    Button {
                        if picked.contains(account.id) {
                            picked.removeAll { $0 == account.id }
                        } else {
                            picked.append(account.id)
                        }
                    } label: {
                        HStack {
                            Text(account.displayName).foregroundStyle(DGColor.ink)
                            Spacer()
                            if picked.contains(account.id) {
                                Image(systemName: "checkmark").foregroundStyle(DGColor.accent)
                            }
                        }
                    }
                    .accessibilityAddTraits(picked.contains(account.id) ? .isSelected : [])
                }
            } footer: {
                Text("Choose none for every account.")
            }
        }
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle("Accounts")
    }
}
