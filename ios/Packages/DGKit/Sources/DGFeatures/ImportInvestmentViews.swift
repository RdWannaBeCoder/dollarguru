import DGDesign
import DGModels
import SwiftUI

// The investment side of the import preview (spec M1.4 §6): what each row is, and the holdings and
// GIC terms to check before keeping them. Pure views.

enum InvestmentWords {
    private static let activities: [String: LocalizedStringResource] = [
        "contribution": "Contribution", "deposit": "Deposit", "withdrawal": "Withdrawal",
        "grant": "Government grant", "buy": "Purchase", "sell": "Sale", "dividend": "Dividend",
        "interest": "Interest", "reinvestment": "Reinvested", "fee": "Fee", "tax": "Tax",
        "position_transfer": "Units moved",
    ]

    static func activity(_ kind: String) -> String {
        activities[kind].map { String(localized: $0) } ?? String(localized: "Other")
    }

    static func units(_ p: ImportPosition) -> String? {
        guard let units = p.units else { return p.symbol }
        let held =
            p.price.map { String(localized: "\(units) units at \($0)") } ?? String(localized: "\(units) units")
        return p.symbol.map { "\($0) · \(held)" } ?? held
    }

    static func terms(_ g: ImportGic) -> String {
        var parts: [String] = []
        if let rate = g.ratePercent { parts.append(String(localized: "\(rate)% a year")) }
        if let matures = g.maturesOn {
            parts.append(String(localized: "matures \(AccountDetailView.dayFormat.format(matures))"))
        }
        if let redeemable = g.redeemable {
            parts.append(redeemable ? String(localized: "redeemable") : String(localized: "not redeemable"))
        }
        return parts.joined(separator: " · ")
    }
}

/// Under a row on an investment account: what it is, and for a purchase where the money came from.
struct ImportActivityLine: View {
    let activity: ImportActivity
    var canEdit = false
    var onOutside: (Bool) -> Void = { _ in }

    var body: some View {
        VStack(alignment: .leading, spacing: DGSpace.xs) {
            Text(text).font(.caption).foregroundStyle(DGColor.muted)
            if activity.isPurchase {
                Toggle(
                    "Paid from outside this account",
                    isOn: Binding(get: { activity.fromOutside }, set: { onOutside($0) })
                )
                .font(.footnote)
                .disabled(!canEdit)
            }
        }
    }

    private var text: String {
        let name = InvestmentWords.activity(activity.kind)
        return activity.entersLedger ? name : String(localized: "\(name), stays inside the account")
    }
}

/// Holdings, GICs and whether to keep them.
struct ImportHoldingsSections: View {
    let investments: ImportInvestments
    var keep = true
    var isBusy = false
    var onKeep: (Bool) -> Void = { _ in }

    var body: some View {
        if !investments.positions.isEmpty {
            Section("Holdings") {
                ForEach(Array(investments.positions.enumerated()), id: \.offset) { _, position in
                    line(
                        position.name, detail: InvestmentWords.units(position), amount: position.value,
                        flagged: position.flagged)
                }
            }
        }
        if !investments.gics.isEmpty {
            Section("GICs") {
                ForEach(Array(investments.gics.enumerated()), id: \.offset) { _, gic in
                    line(gic.name, detail: InvestmentWords.terms(gic), amount: gic.principal, flagged: gic.flagged)
                }
            }
        }
        if investments.hasHoldings {
            Section {
                Toggle("Keep these with the import", isOn: Binding(get: { keep }, set: { onKeep($0) }))
                    .disabled(isBusy)
            } footer: {
                Text(Self.keepNote)
            }
        }
    }

    private func line(_ name: String, detail: String?, amount: Money?, flagged: Bool) -> some View {
        HStack(alignment: .firstTextBaseline) {
            VStack(alignment: .leading, spacing: DGSpace.xs) {
                Text(name).foregroundStyle(DGColor.ink).lineLimit(2)
                if let detail, !detail.isEmpty {
                    Text(detail).font(.caption).foregroundStyle(DGColor.muted)
                }
                if flagged {
                    Label("Check this against your statement", systemImage: "exclamationmark.triangle.fill")
                        .font(.caption.weight(.medium)).foregroundStyle(DGColor.negative)
                }
            }
            Spacer()
            if let amount {
                Text(amount.formatted()).font(.dgFigureSmall).foregroundStyle(DGColor.ink)
            }
        }
        .accessibilityElement(children: .combine)
    }

    static let keepNote: LocalizedStringKey = """
        They never change a balance. A later version of DollarGuru will show them; until then \
        there is no reminder when a GIC matures.
        """
}
