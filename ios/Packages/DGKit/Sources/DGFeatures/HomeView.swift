import DGDesign
import DGModels
import SwiftUI

/// Home: the household, today's USD/CAD rate, and (M1.1) a banner when some balances may be out
/// of date (FR-322). Renders from the cache only, so it works offline (NFR-023).
public struct HomeView: View {
    let snapshot: HomeSnapshot
    let isOffline: Bool
    let health: HealthCenter?
    let hasAccounts: Bool
    /// The budget chosen for Home (M1.9).
    let budget: Budget?
    let budgetDestination: (Budget) -> AnyView

    public init(
        snapshot: HomeSnapshot, isOffline: Bool, health: HealthCenter? = nil, hasAccounts: Bool = false,
        budget: Budget? = nil, budgetDestination: @escaping (Budget) -> AnyView = { _ in AnyView(EmptyView()) }
    ) {
        self.snapshot = snapshot
        self.isOffline = isOffline
        self.health = health
        self.hasAccounts = hasAccounts
        self.budget = budget
        self.budgetDestination = budgetDestination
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
                if let health, health.balanceAtRisk.minorUnits > 0 {
                    StaleBanner(health: health)
                }
                if let budget {
                    NavigationLink {
                        budgetDestination(budget)
                    } label: {
                        DGCard { BudgetSummaryView(budget: budget) }
                    }
                    .buttonStyle(.plain)
                }
                fxCard
                if !hasAccounts {
                    DGEmptyState(
                        symbol: "building.columns",
                        title: "Connect your first account",
                        message: "Your accounts will show here once a bank is connected.")
                }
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
                    Text("Bank of Canada, \(Self.dayFormat.format(rate.asOf))")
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

    /// `asOf` is a calendar day stored as midnight UTC. Format it to a String here: `Text(_:format:)`
    /// would apply the screen's time zone and show the day before in Canada.
    static let dayFormat: Date.FormatStyle = {
        var style = Date.FormatStyle(date: .abbreviated, time: .omitted)
        style.timeZone = TimeZone(identifier: "UTC") ?? .gmt
        return style
    }()
}

/// FR-322: some balances may be out of date because a connection needs attention.
struct StaleBanner: View {
    let health: HealthCenter

    var body: some View {
        VStack(alignment: .leading, spacing: DGSpace.xs) {
            Label("Some balances may be out of date", systemImage: "exclamationmark.triangle.fill")
                .font(.subheadline.weight(.semibold))
            Text(detail).font(.footnote)
        }
        .foregroundStyle(DGColor.warning)
        .padding(DGSpace.m)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(DGColor.warningSoft, in: RoundedRectangle(cornerRadius: DGRadius.chip))
        .accessibilityElement(children: .combine)
    }

    private var detail: String {
        let amount = health.balanceAtRisk.formatted()
        switch health.needsAttention {
        case 0:
            // Every connection is healthy, so the risk is balances that are simply old, such as an
            // imported statement past its cycle (FR-322 freshness windows).
            return String(
                localized: "\(amount) hasn't been updated recently. Sync or import a newer statement to refresh it.")
        case 1:
            return String(localized: "\(amount) on 1 connection. Open Settings > Connections to fix it.")
        default:
            return String(
                localized: """
                    \(amount) on \(health.needsAttention) connections. Open Settings > Connections to fix them.
                    """)
        }
    }
}
