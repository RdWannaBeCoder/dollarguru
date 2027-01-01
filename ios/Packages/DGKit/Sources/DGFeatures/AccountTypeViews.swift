import DGDesign
import DGModels
import SwiftUI

/// What an account is, in words (spec M1.4 §3.1).
enum AccountWords {
    /// The plans offered for a Canadian household; others stay as the server sends them.
    static let plans = ["TFSA", "RRSP", "SPOUSAL_RRSP", "FHSA", "RESP", "RRIF", "LIRA", "LIF", "RDSP", "DPSP"]

    static func canHavePlan(_ kind: String) -> Bool { kind == "investment" || kind == "fixed_income_holder" }

    static func kind(_ kind: String) -> String {
        AccountsListView.order.first { $0.kind == kind }.map { String(localized: $0.title) }
            ?? String(localized: "Other")
    }

    static func plan(_ plan: String) -> String {
        plan == "SPOUSAL_RRSP" ? String(localized: "Spousal RRSP") : plan
    }

    /// "Investments, TFSA"
    static func type(_ account: AccountSummary) -> String {
        account.registeredPlan.map { "\(kind(account.kind)), \(plan($0))" } ?? kind(account.kind)
    }
}

/// "We don't recognise this account type", with Confirm and Change.
struct GuessedTypeSection: View {
    let account: AccountSummary
    var isBusy = false
    var onConfirm: () -> Void = {}
    var onChange: () -> Void = {}

    var body: some View {
        Section {
            VStack(alignment: .leading, spacing: DGSpace.s) {
                Label("We don't recognise this account type", systemImage: "questionmark.circle.fill")
                    .font(.subheadline.weight(.semibold)).foregroundStyle(DGColor.warning)
                Text("DollarGuru treats it as: \(AccountWords.type(account)). Is that right?")
                    .font(.subheadline).foregroundStyle(DGColor.ink)
                HStack {
                    Button("Yes, that's right", action: onConfirm)
                    Button("Change", action: onChange)
                }
                .buttonStyle(.bordered)
                .font(.footnote)
                .disabled(isBusy)
            }
        }
    }
}

/// The type and registered plan of one account.
struct AccountTypeView: View {
    let account: AccountSummary
    var isBusy = false
    var message: String?
    var onSave: (String, String?) -> Void = { _, _ in }

    @State private var kind: String
    @State private var plan: String?

    init(
        account: AccountSummary, isBusy: Bool = false, message: String? = nil,
        onSave: @escaping (String, String?) -> Void = { _, _ in }
    ) {
        self.account = account
        self.isBusy = isBusy
        self.message = message
        self.onSave = onSave
        _kind = State(initialValue: account.kind)
        _plan = State(initialValue: account.registeredPlan)
    }

    var body: some View {
        Form {
            Section {
                Picker("Type", selection: $kind) {
                    ForEach(AccountsListView.order.map(\.kind), id: \.self) { kind in
                        Text(AccountWords.kind(kind)).tag(kind)
                    }
                }
                if AccountWords.canHavePlan(kind) {
                    Picker("Registered plan", selection: $plan) {
                        Text("None").tag(String?.none)
                        ForEach(plans, id: \.self) { plan in
                            Text(AccountWords.plan(plan)).tag(String?.some(plan))
                        }
                    }
                }
                if let message {
                    Text(message).font(.footnote).foregroundStyle(DGColor.negative)
                }
            } footer: {
                Text(Self.note)
            }
        }
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle("Type and plan")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .confirmationAction) {
                Button("Save") { onSave(kind, AccountWords.canHavePlan(kind) ? plan : nil) }.disabled(isBusy)
            }
        }
    }

    private var plans: [String] {
        guard let current = account.registeredPlan, !AccountWords.plans.contains(current) else {
            return AccountWords.plans
        }
        return AccountWords.plans + [current]
    }

    static let note: LocalizedStringKey = """
        Syncing never changes this back. Contributions linked to this account are filed again; \
        the ones you edited yourself stay as they are.
        """
}

/// The sheet bound to the live model.
struct AccountTypeScreen: View {
    let model: AppModel
    let account: AccountSummary
    var onSaved: () -> Void = {}
    @Environment(\.dismiss) private var dismiss
    @State private var isBusy = false
    @State private var message: String?

    var body: some View {
        NavigationStack {
            AccountTypeView(account: account, isBusy: isBusy, message: message) { kind, plan in
                Task { await save(kind, plan) }
            }
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
            }
        }
    }

    private func save(_ kind: String, _ plan: String?) async {
        isBusy = true
        defer { isBusy = false }
        message = await model.connectivity.setType(account.id, kind: kind, plan: plan)
        if message == nil {
            onSaved()
            dismiss()
        }
    }
}
