import DGDesign
import DGModels
import SwiftUI

// Past imports and manual balance updates (spec M1.2 §7). Pure views, like ImportViews.swift.

/// Settings › Statement imports: past imports, newest first, with Undo while it is allowed.
struct ImportsListView: View {
    let imports: [ImportBatch]
    var isBusy = false
    var message: String?
    var onUndo: (ImportBatch) -> Void = { _ in }
    var onContinue: (ImportBatch) -> Void = { _ in }
    /// Opens the import sheet, so a statement can be added from here as well as from Money › ⋯.
    var onImport: () -> Void = {}

    var body: some View {
        List {
            Section {
                Button(action: onImport) {
                    Label("Import a statement", systemImage: "square.and.arrow.down")
                }
                .disabled(isBusy)
            } footer: {
                Text("CSV, OFX, QFX, QIF or PDF from your bank. You'll see what it contains before anything is added.")
            }
            if let message {
                Section { Text(message).font(.footnote).foregroundStyle(DGColor.negative) }
            }
            if imports.isEmpty {
                Section {
                    Text("No statements imported yet.").foregroundStyle(DGColor.muted)
                }
            }
            ForEach(imports) { batch in
                VStack(alignment: .leading, spacing: DGSpace.xs) {
                    HStack(alignment: .firstTextBaseline) {
                        Text(Self.title(batch)).foregroundStyle(DGColor.ink)
                        Spacer()
                        Text(Self.status(batch)).font(.caption.weight(.medium)).foregroundStyle(Self.tint(batch))
                    }
                    if let period = ImportPreviewView.period(batch) {
                        Text(period).font(.caption).foregroundStyle(DGColor.ink2)
                    }
                    Text(batch.createdAt, format: .dateTime.month(.abbreviated).day().hour().minute())
                        .font(.caption).foregroundStyle(DGColor.muted)
                    if batch.status == .committed {
                        Button("Undo this import") { onUndo(batch) }
                            .font(.footnote).buttonStyle(.bordered).disabled(isBusy)
                    } else if batch.status == .ready || batch.status == .needsInput {
                        Button("Continue") { onContinue(batch) }
                            .font(.footnote).buttonStyle(.bordered).disabled(isBusy)
                    }
                }
                .padding(.vertical, DGSpace.xs)
            }
        }
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle("Statement imports")
    }

    static func title(_ batch: ImportBatch) -> String {
        let n = batch.rowCount
        let kind = batch.format.uppercased()
        return n == 1 ? String(localized: "\(kind), 1 transaction") : String(localized: "\(kind), \(n) transactions")
    }

    static func status(_ batch: ImportBatch) -> String {
        switch batch.status {
        case .parsing, .extracting: String(localized: "Reading")
        case .needsInput: String(localized: "Needs an answer")
        case .ready: String(localized: "Ready to import")
        case .committed: String(localized: "Imported")
        case .discarded: String(localized: "Discarded")
        case .failed: String(localized: "Couldn't read")
        case .undone: String(localized: "Undone")
        }
    }

    static func tint(_ batch: ImportBatch) -> Color {
        switch batch.status {
        case .committed: DGColor.accent
        case .failed, .needsInput: DGColor.negative
        default: DGColor.muted
        }
    }
}

/// "Update balance" on a manual or imported account. For a debt the person types what they owe.
struct UpdateBalanceView: View {
    let account: AccountSummary
    var isBusy = false
    var message: String?
    var onSave: (String, Date) -> Void = { _, _ in }

    @State private var amount = ""
    @State private var day: Date
    private let latest: Date

    /// `today` is injectable so snapshots don't change from day to day.
    init(
        account: AccountSummary, isBusy: Bool = false, message: String? = nil, today: Date = Date(),
        onSave: @escaping (String, Date) -> Void = { _, _ in }
    ) {
        self.account = account
        self.isBusy = isBusy
        self.message = message
        self.onSave = onSave
        self.latest = today
        _day = State(initialValue: today)
    }

    var body: some View {
        Form {
            Section {
                TextField(account.isLiability ? "Amount owed" : "Balance", text: $amount)
                    .keyboardType(.decimalPad)
                    .font(.dgFigureSmall)
                DatePicker("On", selection: $day, in: ...latest, displayedComponents: .date)
            } header: {
                Text(account.displayName)
            } footer: {
                Text(
                    account.isLiability
                        ? "What you owe, in \(account.currency). It's saved as a debt."
                        : "The balance in \(account.currency) on that day."
                )
            }
            if let message {
                Section { Text(message).font(.footnote).foregroundStyle(DGColor.negative) }
            }
            Section {
                Button("Save") { onSave(amount, Self.calendarDay(day)) }
                    .disabled(amount.trimmingCharacters(in: .whitespaces).isEmpty || isBusy)
            }
        }
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle("Update balance")
    }

    /// The day the person picked, in their time zone, as the API's calendar day (midnight UTC).
    nonisolated static func calendarDay(_ date: Date, in zone: TimeZone = .current) -> Date {
        var local = Calendar(identifier: .gregorian)
        local.timeZone = zone
        let c = local.dateComponents([.year, .month, .day], from: date)
        var utc = Calendar(identifier: .gregorian)
        utc.timeZone = TimeZone(identifier: "UTC") ?? .gmt
        return utc.date(from: c) ?? date
    }
}
