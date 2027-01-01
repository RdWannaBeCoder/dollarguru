import DGDesign
import DGModels
import SwiftUI

// Statement import screens (spec M1.2 §7). Pure views: data and actions come in, so snapshot
// tests render them directly with Rivera data. ImportScreens.swift binds them to ImportModel.

/// The preview: what the server read, the checks it ran, where each account goes, the first rows,
/// and any question it needs answered before the import can go in.
struct ImportPreviewView: View {
    let preview: ImportPreview
    /// The household's accounts, for "Add to" pickers.
    let accounts: [AccountSummary]
    var isBusy = false
    var message: String?
    /// Names typed for new accounts, by file account key.
    var names: [String: String] = [:]
    /// Set for an investment statement or GIC confirmation.
    var investments: ImportInvestments?
    var keepHoldings = true
    var onKeepHoldings: (Bool) -> Void = { _ in }
    var onOutside: (Int, Bool) -> Void = { _, _ in }
    var onName: (String, String) -> Void = { _, _ in }
    var onDateFormat: (String) -> Void = { _ in }
    var onTarget: (ImportTarget, String) -> Void = { _, _ in }
    var onClaude: () -> Void = {}
    var onCommit: (Bool) -> Void = { _ in }
    var onDiscard: () -> Void = {}

    @State private var confirmForce = false

    var body: some View {
        List {
            Section {
                VStack(alignment: .leading, spacing: DGSpace.xs) {
                    Text(summary).font(.headline).foregroundStyle(DGColor.ink)
                    if let period = Self.period(preview.batch) {
                        Text(period).font(.subheadline).foregroundStyle(DGColor.ink2)
                    }
                }
                .accessibilityElement(children: .combine)
                if let message {
                    Text(message).font(.footnote).foregroundStyle(DGColor.negative)
                }
            }
            question
            if preview.reviewRequired {
                Section {
                    Label(
                        "Claude read this statement. Check every row against your statement before you import it.",
                        systemImage: "sparkles"
                    )
                    .font(.footnote).foregroundStyle(DGColor.warning)
                }
            }
            if !preview.accounts.isEmpty {
                Section("Accounts in this file") {
                    ForEach(preview.accounts) { account in
                        ImportAccountRow(
                            account: account, choices: choices(for: account), isBusy: isBusy,
                            name: names[account.key] ?? "", plan: investments?.plans[account.key],
                            onName: { onName($0, account.key) },
                            onTarget: { onTarget($0, account.key) })
                    }
                }
            }
            if !preview.rows.isEmpty {
                Section {
                    ForEach(preview.rows) { row in
                        if let activity = activities[row.index] {
                            VStack(alignment: .leading, spacing: DGSpace.xs) {
                                ImportRowView(row: row)
                                ImportActivityLine(
                                    activity: activity, canEdit: !isBusy, onOutside: { onOutside(row.index, $0) })
                            }
                        } else {
                            ImportRowView(row: row)
                        }
                    }
                } header: {
                    Text("Transactions")
                } footer: {
                    if preview.rowsTotal > preview.rows.count {
                        Text("Showing the first \(preview.rows.count) of \(preview.rowsTotal).")
                    } else if !activities.isEmpty {
                        Text(Self.insideNote)
                    } else {
                        Text(Self.overlapNote)
                    }
                }
            }
            if let investments {
                ImportHoldingsSections(
                    investments: investments, keep: keepHoldings, isBusy: isBusy, onKeep: onKeepHoldings)
            }
            actions
        }
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle("Import a statement")
        .confirmationDialog(
            "Import even though a check failed?", isPresented: $confirmForce, titleVisibility: .visible
        ) {
            Button("Import anyway") { onCommit(true) }
        } message: {
            Text("The flagged rows go in as they are. You can undo this import later from Settings.")
        }
    }

    private var activities: [Int: ImportActivity] {
        Dictionary((investments?.rows ?? []).map { ($0.index, $0) }, uniquingKeysWith: { first, _ in first })
    }

    private var summary: String {
        let n = preview.batch.rowCount
        let kind = preview.batch.format.uppercased()
        if n == 0, investments?.hasHoldings == true { return String(localized: "\(kind) with holdings or GIC terms") }
        return n == 1
            ? String(localized: "\(kind) statement, 1 transaction")
            : String(localized: "\(kind) statement, \(n) transactions")
    }

    @ViewBuilder private var question: some View {
        switch preview.batch.needs {
        case .dateFormat?:
            Section {
                ForEach(preview.dateFormatChoices, id: \.self) { format in
                    Button(Self.describe(format)) { onDateFormat(format) }.disabled(isBusy)
                }
            } header: {
                Text("How are dates written in this file?")
            } footer: {
                Text("Dates like 03/04/2026 can be read two ways. Pick how your bank writes them.")
            }
        case .unknownPdf?:
            Section {
                Text(Self.claudeConsent)
                .font(.subheadline).foregroundStyle(DGColor.ink)
                Button("Send this file to Claude", action: onClaude).disabled(isBusy)
            } header: {
                Text("Read with Claude?")
            } footer: {
                Text("Or export a CSV or OFX file from your bank instead.")
            }
        case .mapping?:
            Section {
                Label(Self.mappingNote, systemImage: "desktopcomputer")
                .font(.subheadline).foregroundStyle(DGColor.ink)
            }
        case .accounts?, nil:
            EmptyView()
        }
    }

    @ViewBuilder private var actions: some View {
        Section {
            if preview.checksFailed && preview.canCommit {
                Button("Review the flagged rows, then import anyway") { confirmForce = true }
                    .disabled(isBusy)
            } else {
                Button {
                    onCommit(false)
                } label: {
                    Text("Import").frame(maxWidth: .infinity).fontWeight(.semibold)
                }
                .buttonStyle(.borderedProminent)
                .disabled(!preview.canCommit || isBusy)
                .listRowBackground(Color.clear)
            }
            Button("Discard", role: .destructive, action: onDiscard).disabled(isBusy)
        } footer: {
            if !preview.canCommit && preview.batch.needs == .accounts {
                Text("Choose where each account goes to import it.")
            }
        }
    }

    static let overlapNote: LocalizedStringKey = """
        Transactions already in DollarGuru are skipped, so an overlapping export adds only new ones.
        """
    static let insideNote: LocalizedStringKey = """
        Only money that enters or leaves the account becomes a transaction. Turn on "Paid from \
        outside" when a purchase is how your statement shows a contribution.
        """
    static let claudeConsent: LocalizedStringKey = """
        DollarGuru doesn't recognise this PDF. Claude (by Anthropic) can read this one file. \
        Anthropic doesn't train on it, and nothing is saved until you check every row here.
        """
    static let mappingNote: LocalizedStringKey = """
        This file's columns need matching up once. Finish this import in the DollarGuru console on \
        your computer; the layout is remembered for next time.
        """

    private func choices(for account: ImportAccountPreview) -> [AccountSummary] {
        accounts.filter { !$0.hidden && $0.currency == account.currency }
    }

    static func describe(_ format: String) -> String {
        switch format {
        case "DD/MM/YYYY": String(localized: "Day first (31/12/2026)")
        case "MM/DD/YYYY": String(localized: "Month first (12/31/2026)")
        case "YYYY-MM-DD": String(localized: "Year first (2026-12-31)")
        case "DD-MM-YYYY": String(localized: "Day first (31-12-2026)")
        case "MM-DD-YYYY": String(localized: "Month first (12-31-2026)")
        default: format
        }
    }

    static func period(_ batch: ImportBatch) -> String? {
        guard let from = batch.periodFrom, let to = batch.periodTo else { return nil }
        return "\(AccountDetailView.dayFormat.format(from)) – \(AccountDetailView.dayFormat.format(to))"
    }
}

struct ImportAccountRow: View {
    let account: ImportAccountPreview
    let choices: [AccountSummary]
    var isBusy = false
    var name = ""
    /// The registered plan a new account gets, as the statement names it.
    var plan: String?
    var onName: (String) -> Void = { _ in }
    var onTarget: (ImportTarget) -> Void = { _ in }

    var body: some View {
        VStack(alignment: .leading, spacing: DGSpace.s) {
            HStack(alignment: .firstTextBaseline) {
                Text(account.title).font(.body.weight(.medium)).foregroundStyle(DGColor.ink)
                Spacer()
                if let closing = account.closing {
                    Text(closing.formatted()).font(.dgFigureSmall).foregroundStyle(DGColor.ink)
                }
            }
            if let on = account.closingOn, account.closing != nil {
                Text("Closing balance on \(AccountDetailView.dayFormat.format(on))")
                    .font(.caption).foregroundStyle(DGColor.muted)
            }
            checks
            if let plan {
                LabeledContent("Registered plan", value: AccountWords.plan(plan))
            }
            Menu {
                ForEach(choices) { choice in
                    Button(choice.displayName) { onTarget(.account(choice.id)) }
                }
                Button("New account") { onTarget(.new) }
            } label: {
                LabeledContent("Add to") {
                    Text(targetName).foregroundStyle(account.target == nil ? DGColor.negative : DGColor.accent)
                }
            }
            .disabled(isBusy)
            if account.target == .new {
                TextField("Name, like Joint chequing", text: Binding(get: { name }, set: { onName($0) }))
                    .textFieldStyle(.roundedBorder)
                    .accessibilityLabel(Text("Account name"))
                    .disabled(isBusy)
            }
        }
    }

    @ViewBuilder private var checks: some View {
        switch account.checksOk {
        case true?:
            Label("Statement checks passed", systemImage: "checkmark.seal.fill")
                .font(.caption.weight(.medium)).foregroundStyle(DGColor.accent)
        case false?:
            VStack(alignment: .leading, spacing: DGSpace.xs) {
                ForEach(account.failedChecks, id: \.self) { name in
                    Label(ImportMessages.check(name), systemImage: "exclamationmark.triangle.fill")
                        .font(.caption.weight(.medium)).foregroundStyle(DGColor.negative)
                }
            }
        case nil:
            Text("No balances in this file to check against.").font(.caption).foregroundStyle(DGColor.muted)
        }
    }

    private var targetName: String {
        switch account.target {
        case .new?: String(localized: "New account")
        case .account(let id)?: choices.first { $0.id == id }?.displayName ?? String(localized: "An existing account")
        case nil: String(localized: "Choose")
        }
    }
}

struct ImportRowView: View {
    let row: ImportRow

    var body: some View {
        HStack(alignment: .firstTextBaseline) {
            VStack(alignment: .leading, spacing: DGSpace.xs) {
                Text(row.description).foregroundStyle(DGColor.ink).lineLimit(2)
                HStack(spacing: DGSpace.s) {
                    Text(AccountDetailView.dayFormat.format(row.postedOn)).font(.caption).foregroundStyle(DGColor.muted)
                    if row.flagged {
                        Label("Check this row", systemImage: "exclamationmark.triangle.fill")
                            .font(.caption.weight(.medium)).foregroundStyle(DGColor.negative)
                    }
                }
            }
            Spacer()
            Text(row.amount.formatted())
                .font(.dgFigureSmall)
                .foregroundStyle(row.amount.minorUnits < 0 ? DGColor.ink : DGColor.accent)
        }
        .accessibilityElement(children: .combine)
    }
}

/// Uploading, reading, done or failed: one message and what to do next.
struct ImportStatusView: View {
    let step: ImportModel.Step
    var onChoose: () -> Void = {}
    var onDone: () -> Void = {}

    var body: some View {
        ScrollView {
            VStack(spacing: DGSpace.l) {
                switch step {
                case .choosing:
                    DGEmptyState(
                        symbol: "doc.text", title: "Import a statement",
                        message: """
                            Choose a CSV, OFX, QFX, QIF or PDF statement from your bank. \
                            You'll see what it contains before anything is added.
                            """
                    )
                    Button("Choose a file", action: onChoose).buttonStyle(.borderedProminent)
                case .uploading, .reading:
                    ProgressView().controlSize(.large)
                    Text(step == .uploading ? "Uploading…" as LocalizedStringKey : "Reading your statement…")
                        .font(.headline).foregroundStyle(DGColor.ink)
                    Text("This usually takes a few seconds.").font(.subheadline).foregroundStyle(DGColor.ink2)
                case .done(let batch):
                    DGEmptyState(
                        symbol: "checkmark.circle", title: "Imported",
                        message: "\(Self.doneText(batch))")
                    Button("Done", action: onDone).buttonStyle(.borderedProminent)
                case .failed(let reason):
                    DGEmptyState(
                        symbol: "exclamationmark.triangle", title: "Can't import this file", message: "\(reason)")
                    Button("Choose another file", action: onChoose).buttonStyle(.bordered)
                case .preview:
                    EmptyView()
                }
            }
            .padding(DGSpace.l)
            .frame(maxWidth: .infinity)
        }
        .background(DGColor.bg)
        .navigationTitle("Import a statement")
    }

    static func doneText(_ batch: ImportBatch) -> String {
        // Of an investment statement only some rows become transactions.
        if (batch.counts["positions"] ?? 0) + (batch.counts["gics"] ?? 0) > 0 {
            return String(localized: "The balance and any contributions appear in the account in a moment.")
        }
        return batch.rowCount == 1
            ? String(localized: "1 transaction was read. New ones appear in the account in a moment.")
            : String(localized: "\(batch.rowCount) transactions were read. New ones appear in the account in a moment.")
    }
}
