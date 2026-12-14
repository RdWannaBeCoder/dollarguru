import DGDesign
import DGModels
import SwiftUI

/// Home in Phase 0: the household, today's USD/CAD rate, and where accounts will appear.
/// Renders from the cache only, so it works offline (NFR-023).
public struct HomeView: View {
    let snapshot: HomeSnapshot
    let isOffline: Bool

    public init(snapshot: HomeSnapshot, isOffline: Bool) {
        self.snapshot = snapshot
        self.isOffline = isOffline
    }

    public var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: DGSpace.l) {
                if isOffline {
                    Label("Offline. Showing what was saved on this iPhone.", systemImage: "wifi.slash")
                        .font(.footnote.weight(.medium))
                        .foregroundStyle(DGColor.warning)
                        .padding(DGSpace.m)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(DGColor.warningSoft, in: RoundedRectangle(cornerRadius: DGRadius.chip))
                }
                fxCard
                DGEmptyState(
                    symbol: "building.columns",
                    title: "Connect your first account",
                    message: "Bank connections arrive in Phase 1. Your accounts will show here.")
                if let synced = snapshot.lastSynced {
                    Text("Updated \(synced, format: .relative(presentation: .named))")
                        .font(.caption).foregroundStyle(DGColor.muted)
                }
            }
            .padding(DGSpace.l)
        }
        .background(DGColor.bg)
        .navigationTitle(snapshot.household?.name ?? String(localized: "Home"))
    }

    @ViewBuilder private var fxCard: some View {
        DGCard {
            VStack(alignment: .leading, spacing: DGSpace.xs) {
                Text("US dollar in Canadian dollars").font(.subheadline).foregroundStyle(DGColor.ink2)
                if let rate = snapshot.usdCad {
                    Text(Self.format(rate.rate)).font(.dgFigure).foregroundStyle(DGColor.ink)
                    Text("Bank of Canada, \(rate.asOf, format: Self.dayFormat)")
                        .font(.caption).foregroundStyle(DGColor.muted)
                } else {
                    Text("Not available yet").font(.body).foregroundStyle(DGColor.muted)
                }
            }
        }
        .accessibilityElement(children: .combine)
    }

    /// Four decimals, as the Bank of Canada publishes. Decimal formatting, never Double.
    static func format(_ rate: Decimal) -> String {
        rate.formatted(.number.precision(.fractionLength(4)).locale(Locale(identifier: "en_CA")))
    }

    static let dayFormat: Date.FormatStyle = {
        var style = Date.FormatStyle(date: .abbreviated, time: .omitted)
        style.timeZone = TimeZone(identifier: "UTC") ?? .gmt  // asOf is a calendar day
        return style
    }()
}
