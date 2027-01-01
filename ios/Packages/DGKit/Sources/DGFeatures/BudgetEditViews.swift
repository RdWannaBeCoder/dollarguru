import DGDesign
import DGModels
import SwiftUI

// Make a budget or change its plan (spec M1.9 §3 and §7). Pure views.

struct BudgetEditorView: View {
    @Binding var form: BudgetForm
    let categories: [LedgerCategory]
    let accounts: [AccountSummary]
    var suggestions: BudgetSuggestions?
    /// The next period has another plan, which saving from now on would replace.
    var replacesLaterPlan = false
    var isBusy = false
    var message: String?
    var onSave: () -> Void = {}

    private var choices: [LedgerCategory] { BudgetForm.choices(categories, business: form.business) }

    var body: some View {
        Form {
            basics
            totalSection
            ForEach($form.lines) { $line in
                BudgetLineFields(
                    line: $line, categories: categories, choices: choices, usual: usual(line.categoryIds),
                    canFill: form.kind == .monthly
                ) {
                    form.lines.removeAll { $0.id == line.id }
                }
            }
            moreLines
            restSection
            filters
            if !form.appliesChoices.isEmpty { appliesSection }
            if let message {
                Section { Text(message).font(.footnote).foregroundStyle(DGColor.negative) }
            }
            Section {
                Button("Save", action: onSave).disabled(form.problem != nil || isBusy)
            } footer: {
                if let problem = form.problem { Text(problem) }
            }
        }
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle(form.isNew ? "New budget" : "Change the plan")
        .navigationBarTitleDisplayMode(.inline)
    }

    @ViewBuilder private var basics: some View {
        if form.isNew {
            Section {
                TextField("Name", text: $form.name)
                Picker("Repeats", selection: $form.kind) {
                    ForEach(BudgetKind.allCases, id: \.self) { Text(BudgetWords.kind($0)).tag($0) }
                }
                CalendarDayPicker(title: "First day", day: $form.startOn)
                if form.kind == .event { CalendarDayPicker(title: "Last day", day: $form.endOn) }
                if form.kind == .semimonthly {
                    Picker("And on day", selection: $form.secondDay) {
                        ForEach(1...31, id: \.self) { Text(String($0)).tag($0) }
                    }
                }
                Toggle("Show on Home", isOn: $form.onHome)
            } footer: {
                Text("How often it repeats can't change later. You can archive it and make a new one.")
            }
        }
    }

    private var totalSection: some View {
        Section {
            BudgetAmountField(title: "Total", text: $form.total, currency: form.currency)
            if let usual = suggestions?.total, usual.minorUnits > 0 {
                UsualRow(usual: usual, canFill: form.kind == .monthly) { form.total = usual.decimalString }
            }
        } header: {
            Text("Total")
        } footer: {
            if let suggestions, suggestions.months > 0 {
                Text(Self.basis(suggestions.months))
            }
        }
    }

    static func basis(_ months: Int) -> String {
        months == 1
            ? String(localized: "Usual amounts come from your 1 full month so far.")
            : String(localized: "Usual amounts come from your last \(months) full months.")
    }

    private var moreLines: some View {
        Section {
            NavigationLink("Add a line") {
                CategoryPickerView(categories: unused, goesBack: true) { category in
                    form.add(category.id, usual: form.kind == .monthly ? usual([category.id]) : nil)
                }
            }
            .disabled(form.lines.count >= BudgetForm.maxLines)
        } footer: {
            Text("A line follows one category, or a few together. Lines are optional.")
        }
    }

    private var unused: [LedgerCategory] {
        let used = Set(form.lines.flatMap(\.categoryIds))
        return choices.filter { !used.contains($0.id) }
    }

    private func usual(_ ids: [UUID]) -> Money? { BudgetForm.usual(ids, suggestions, categories) }

    private var restSection: some View {
        Section {
            if !form.lines.isEmpty {
                LabeledContent("Amount") {
                    let left = form.leftForEverythingElse
                    Text(left?.formatted() ?? String(localized: "Check the amounts"))
                        .foregroundStyle((left?.minorUnits ?? -1) < 0 ? DGColor.negative : DGColor.ink)
                }
            }
            RolloverFields(rollover: $form.restRollover, cap: $form.restCap, currency: form.currency)
        } header: {
            Text(form.lines.isEmpty ? "Rollover" : "Everything else")
        }
    }

    private var filters: some View {
        Section {
            NavigationLink {
                AccountPicksView(accounts: accounts, picked: $form.accountIds)
            } label: {
                LabeledContent(
                    "Accounts",
                    value: form.accountIds.isEmpty ? String(localized: "All") : String(form.accountIds.count))
            }
            TextField("Only with these tags", text: $form.tags).textInputAutocapitalization(.never)
            TextField("Not with these tags", text: $form.withoutTags).textInputAutocapitalization(.never)
            Toggle("Count business and rental too", isOn: $form.business)
            Toggle("Only what I add by hand", isOn: $form.byHand)
            LabeledContent("Warn at percent") {
                TextField("80, 100", text: $form.thresholds)
                    .keyboardType(.numbersAndPunctuation).multilineTextAlignment(.trailing)
            }
        } header: {
            Text("What counts")
        } footer: {
            Text("Transfers, card payments and income never count. Put a comma between tags.")
        }
    }

    private var appliesSection: some View {
        Section {
            Picker("Applies", selection: $form.applies) {
                ForEach(form.appliesChoices, id: \.self) { Text(BudgetWords.applies($0)).tag($0) }
            }
            .pickerStyle(.inline)
            .labelsHidden()
        } header: {
            Text("When")
        } footer: {
            if replacesLaterPlan, form.applies != .thisPeriodOnly {
                Text("The next period has a different plan. This replaces it.")
            } else {
                Text("Earlier periods keep the plan they had.")
            }
        }
    }
}

/// One line of the plan.
private struct BudgetLineFields: View {
    @Binding var line: BudgetForm.Line
    let categories: [LedgerCategory]
    let choices: [LedgerCategory]
    let usual: Money?
    let canFill: Bool
    let onRemove: () -> Void

    var body: some View {
        Section {
            NavigationLink {
                CategoryPicksView(categories: choices, picked: $line.categoryIds)
            } label: {
                LabeledContent(
                    "Category", value: BudgetWords.names(line.categoryIds, categories) ?? String(localized: "Choose"))
            }
            if line.categoryIds.count > 1 || !line.name.isEmpty {
                TextField("Name of the line", text: $line.name)
            }
            BudgetAmountField(title: "Amount", text: $line.amount, currency: usual?.currency)
            if let usual {
                UsualRow(usual: usual, canFill: canFill) { line.amount = usual.decimalString }
            }
            RolloverFields(rollover: $line.rollover, cap: $line.cap, currency: usual?.currency)
            Button("Remove the line", role: .destructive, action: onRemove)
        }
    }
}

private struct BudgetAmountField: View {
    let title: LocalizedStringKey
    @Binding var text: String
    let currency: String?

    var body: some View {
        HStack {
            TextField(title, text: $text).keyboardType(.decimalPad).font(.dgFigureSmall)
            if let currency { Text(currency).foregroundStyle(DGColor.muted) }
        }
    }
}

/// "Usually $1,131.20 a month", with a button that fills it in where the budget is monthly.
private struct UsualRow: View {
    let usual: Money
    let canFill: Bool
    let onUse: () -> Void

    var body: some View {
        TrailingRow {
            Text("Usually \(usual.formatted()) a month").font(.footnote).foregroundStyle(DGColor.ink2)
        } trailing: {
            if canFill { Button("Use it", action: onUse).font(.footnote).buttonStyle(.bordered) }
        }
    }
}

private struct RolloverFields: View {
    @Binding var rollover: BudgetCarry.Rollover
    @Binding var cap: String
    let currency: String?

    var body: some View {
        Picker("Rolls over", selection: $rollover) {
            ForEach(BudgetCarry.Rollover.allCases, id: \.self) { Text(BudgetWords.rollover($0)).tag($0) }
        }
        if rollover != .none {
            BudgetAmountField(title: "At most (optional)", text: $cap, currency: currency)
        }
    }
}

/// The categories one line covers. A heading brings along what is under it.
struct CategoryPicksView: View {
    let categories: [LedgerCategory]
    @Binding var picked: [UUID]

    var body: some View {
        List {
            ForEach(CategoryGroup.all(categories)) { group in
                Section(group.parent.name) {
                    ForEach(group.members) { category in
                        Button {
                            if picked.contains(category.id) {
                                picked.removeAll { $0 == category.id }
                            } else {
                                picked.append(category.id)
                            }
                        } label: {
                            HStack {
                                Text(
                                    category.id == group.id
                                        ? String(localized: "All of \(category.name)") : category.name
                                )
                                .foregroundStyle(DGColor.ink)
                                Spacer()
                                if picked.contains(category.id) {
                                    Image(systemName: "checkmark").foregroundStyle(DGColor.accent)
                                }
                            }
                        }
                        .accessibilityAddTraits(picked.contains(category.id) ? .isSelected : [])
                    }
                }
            }
        }
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle("Categories")
    }
}
