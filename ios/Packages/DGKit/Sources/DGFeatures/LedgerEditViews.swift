import DGDesign
import DGModels
import SwiftUI

// The sheets that change a transaction (spec M1.8 §7). Pure views.

/// Pick a category. In a sheet the caller decides what comes next; pushed inside a form it goes
/// back by itself.
struct CategoryPickerView: View {
    let categories: [LedgerCategory]
    var selected: UUID?
    var isBusy = false
    var message: String?
    var goesBack = false
    var onPick: (LedgerCategory) -> Void = { _ in }

    @State private var text = ""
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        let groups = CategoryGroup.all(categories, matching: text)
        List {
            if let message {
                Section { Text(message).font(.footnote).foregroundStyle(DGColor.negative) }
            }
            if groups.isEmpty {
                Text(categories.isEmpty ? "The categories aren't loaded yet." : "Nothing matches.")
                    .foregroundStyle(DGColor.muted)
            }
            ForEach(groups) { group in
                Section(group.parent.name) {
                    ForEach(group.members) { category in
                        Button {
                            onPick(category)
                            if goesBack { dismiss() }
                        } label: {
                            HStack {
                                Text(category.id == group.id ? Self.general(category) : category.name)
                                    .foregroundStyle(DGColor.ink)
                                Spacer()
                                if category.id == selected {
                                    Image(systemName: "checkmark").foregroundStyle(DGColor.accent)
                                }
                            }
                        }
                        .accessibilityAddTraits(category.id == selected ? .isSelected : [])
                    }
                }
            }
        }
        .disabled(isBusy)
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .searchable(text: $text, prompt: "Find a category")
        .navigationTitle("Category")
    }

    /// The heading itself as a choice: "Food, in general".
    static func general(_ category: LedgerCategory) -> String {
        String(localized: "\(category.name), in general")
    }
}

/// After a category was saved: the same for the others, and for what comes next.
struct CategoryFollowUpView: View {
    let merchant: String
    let category: String
    let similarCount: Int
    var isBusy = false
    var message: String?
    var onDone: (_ similar: Bool, _ always: Bool) -> Void = { _, _ in }

    @State private var similar = false
    @State private var always = false

    var body: some View {
        Form {
            Section {
                Label("Saved as \(category).", systemImage: "checkmark.circle.fill")
                    .foregroundStyle(DGColor.accent)
            }
            if similarCount > 0 {
                Section {
                    Toggle(Self.similarTitle(similarCount), isOn: $similar)
                } footer: {
                    Text("Others from \(merchant). Ones you sorted yourself stay as they are.")
                }
            }
            Section {
                Toggle("Always do this?", isOn: $always)
            } footer: {
                Text("Makes a rule: whatever comes in from \(merchant) becomes \(category). Change it in Settings.")
            }
            if let message {
                Section { Text(message).font(.footnote).foregroundStyle(DGColor.negative) }
            }
            Section {
                Button("Done") { onDone(similar, always) }.disabled(isBusy)
            }
        }
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle(merchant)
        .navigationBarTitleDisplayMode(.inline)
    }

    static func similarTitle(_ n: Int) -> String {
        n == 1 ? String(localized: "Apply to 1 similar?") : String(localized: "Apply to \(n) similar?")
    }
}

/// Divide one amount over categories. Save works once everything is given out.
struct SplitEditorView: View {
    @Binding var form: SplitForm
    let categories: [LedgerCategory]
    var isBusy = false
    var message: String?
    var onSave: ([SplitDraft]) -> Void = { _ in }

    static let maxRows = 20

    var body: some View {
        Form {
            Section {
                LabeledContent("Total", value: form.total.formatted())
                LabeledContent("Left to give out") {
                    Text(form.remaining?.formatted() ?? String(localized: "Check the amounts"))
                        .foregroundStyle(form.remaining?.minorUnits == 0 ? DGColor.accent : DGColor.negative)
                }
            }
            ForEach($form.rows) { $row in
                Section {
                    NavigationLink {
                        CategoryPickerView(categories: categories, selected: row.categoryId, goesBack: true) {
                            row.categoryId = $0.id
                        }
                    } label: {
                        LabeledContent("Category", value: name(row.categoryId))
                    }
                    HStack {
                        TextField("Amount", text: $row.amount).keyboardType(.decimalPad).font(.dgFigureSmall)
                        Button("Use the rest") { form.fill(row.id) }.font(.footnote).buttonStyle(.bordered)
                    }
                    TextField("What for (optional)", text: $row.memo)
                    if form.rows.count > 1 {
                        Button("Remove", role: .destructive) { form.rows.removeAll { $0.id == row.id } }
                    }
                }
            }
            Section {
                Button("Add another part") { form.rows.append(SplitForm.Row()) }
                    .disabled(form.rows.count >= Self.maxRows)
            }
            if let message {
                Section { Text(message).font(.footnote).foregroundStyle(DGColor.negative) }
            }
            Section {
                Button("Save") { if let drafts = form.drafts { onSave(drafts) } }
                    .disabled(form.drafts == nil || isBusy)
            }
        }
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle("Split")
    }

    private func name(_ id: UUID?) -> String {
        categories.first { $0.id == id }?.name ?? String(localized: "Choose")
    }
}

/// The note and the tags, typed with commas between them.
struct NoteEditorView: View {
    var isBusy = false
    var message: String?
    var onSave: (_ note: String, _ tags: [String]) -> Void = { _, _ in }

    @State private var note: String
    @State private var tags: String

    init(
        note: String?, tags: [String], isBusy: Bool = false, message: String? = nil,
        onSave: @escaping (_ note: String, _ tags: [String]) -> Void = { _, _ in }
    ) {
        self.isBusy = isBusy
        self.message = message
        self.onSave = onSave
        _note = State(initialValue: note ?? "")
        _tags = State(initialValue: tags.joined(separator: ", "))
    }

    var body: some View {
        Form {
            Section("Note") {
                TextField("Note", text: $note, axis: .vertical).lineLimit(3...8)
            }
            Section {
                TextField("Tags", text: $tags).textInputAutocapitalization(.never)
            } header: {
                Text("Tags")
            } footer: {
                Text("Put a comma between them, like: shared, holiday.")
            }
            if let message {
                Section { Text(message).font(.footnote).foregroundStyle(DGColor.negative) }
            }
            Section {
                Button("Save") { onSave(LedgerWords.trimmed(note), LedgerWords.tags(tags)) }.disabled(isBusy)
            }
        }
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle("Note and tags")
    }
}

/// Find the other side of a transfer among the transactions going the other way.
struct TransferPartnerView: View {
    let transaction: LedgerTransaction
    let partners: [LedgerTransaction]
    let accounts: [UUID: String]
    @Binding var text: String
    var isLoading = false
    var isBusy = false
    var message: String?
    var onPick: (LedgerTransaction) -> Void = { _ in }

    var body: some View {
        List {
            Section {
                LedgerRow(transaction: transaction, account: accounts[transaction.accountId])
            } footer: {
                Text("Linking only says these two are the same money. Nothing is moved.")
            }
            if let message {
                Section { Text(message).font(.footnote).foregroundStyle(DGColor.negative) }
            }
            Section(text.isEmpty ? "Same amount, the other way" : "Matching your search") {
                if partners.isEmpty {
                    if isLoading {
                        ProgressView().frame(maxWidth: .infinity)
                    } else {
                        Text("None found. Search by words or amount.").foregroundStyle(DGColor.muted)
                    }
                }
                ForEach(partners) { partner in
                    Button {
                        onPick(partner)
                    } label: {
                        VStack(alignment: .leading, spacing: DGSpace.xs) {
                            LedgerRow(transaction: partner, account: accounts[partner.accountId])
                            if let day = partner.postedOn {
                                Text(AccountDetailView.dayFormat.format(day))
                                    .font(.caption).foregroundStyle(DGColor.muted)
                            }
                        }
                    }
                }
            }
        }
        .disabled(isBusy)
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .searchable(text: $text, prompt: "Words or an amount")
        .navigationTitle("Other side")
    }
}
