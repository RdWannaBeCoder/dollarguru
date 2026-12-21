import DGDesign
import DGModels
import SwiftUI

/// Settings > Connections: the Connection Health Center (spec M1.1 §7, PRD mockup 19). The server
/// counts what needs attention and sums the balance at risk; this view only shows them.
struct HealthCenterView: View {
    let health: HealthCenter?
    let isOffline: Bool
    /// "synced 2 hours ago" is relative to this (fixed in snapshot tests).
    var now = Date()
    var destination: (ConnectionSummary) -> AnyView = { _ in AnyView(EmptyView()) }

    var body: some View {
        List {
            if isOffline {
                Section { OfflineBanner() }.listRowBackground(Color.clear)
            }
            if let health {
                Section { SummaryCard(health: health) }
                    .listRowInsets(EdgeInsets())
                    .listRowBackground(Color.clear)
                if !health.attention.isEmpty {
                    Section("Needs attention") {
                        ForEach(health.attention) { c in
                            NavigationLink { destination(c) } label: { ConnectionRow(connection: c, now: now) }
                        }
                    }
                }
                if !health.healthy.isEmpty {
                    Section("Healthy") {
                        ForEach(health.healthy) { c in
                            NavigationLink { destination(c) } label: { ConnectionRow(connection: c, now: now) }
                        }
                    }
                }
                Section("Why does this happen?") {
                    Text(
                        """
                        Banks sometimes ask you to sign in again, change how they send data, or go \
                        offline for a while. DollarGuru keeps your history and shows which balances \
                        may be out of date until the connection is fixed.
                        """
                    )
                    .font(.footnote)
                    .foregroundStyle(DGColor.ink2)
                }
            } else {
                Section {
                    Text("No bank connections yet.").foregroundStyle(DGColor.muted)
                }
            }
        }
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle("Connections")
    }
}

struct SummaryCard: View {
    let health: HealthCenter

    var body: some View {
        DGCard {
            VStack(alignment: .leading, spacing: DGSpace.xs) {
                if health.needsAttention == 0 {
                    Label("All connections are working", systemImage: "checkmark.circle.fill")
                        .font(.headline).foregroundStyle(DGColor.accent)
                } else {
                    Label(
                        health.needsAttention == 1
                            ? String(localized: "1 connection needs attention")
                            : String(localized: "\(health.needsAttention) connections need attention"),
                        systemImage: "exclamationmark.triangle.fill"
                    )
                    .font(.headline).foregroundStyle(DGColor.negative)
                    if health.balanceAtRisk.minorUnits > 0 {
                        Text("\(health.balanceAtRisk.formatted()) may be out of date")
                            .font(.subheadline).foregroundStyle(DGColor.ink2)
                    }
                }
            }
        }
        .accessibilityElement(children: .combine)
    }
}

struct ConnectionRow: View {
    let connection: ConnectionSummary
    var now = Date()

    var body: some View {
        VStack(alignment: .leading, spacing: DGSpace.xs) {
            HStack {
                Text(connection.title).foregroundStyle(DGColor.ink)
                Spacer()
                ConnectionStatusLabel(status: connection.status, syncing: connection.syncing)
            }
            Text(subtitle).font(.caption).foregroundStyle(DGColor.muted)
        }
        .accessibilityElement(children: .combine)
    }

    private var subtitle: String {
        let accounts =
            connection.accountIds.count == 1
            ? String(localized: "1 account") : String(localized: "\(connection.accountIds.count) accounts")
        var parts = [connection.routeName, accounts]
        if let last = connection.lastSuccessAt {
            parts.append(
                String(localized: "synced \(Self.relative.localizedString(for: last, relativeTo: now))"))
        }
        return parts.joined(separator: " · ")
    }

    private static var relative: RelativeDateTimeFormatter {
        let f = RelativeDateTimeFormatter()
        f.dateTimeStyle = .named
        return f
    }
}

struct ConnectionStatusLabel: View {
    let status: ConnectionStatus
    var syncing = false

    var body: some View {
        Text(text).font(.caption.weight(.medium)).foregroundStyle(tint)
    }

    private var text: LocalizedStringKey {
        if syncing { return "Syncing" }
        return switch status {
        case .healthy: "Healthy"
        case .degraded: "Delayed"
        case .needsReauth: "Sign in again"
        case .broken: "Not syncing"
        case .disabled: "Disconnected"
        }
    }

    private var tint: Color {
        switch status {
        case .healthy: DGColor.accent
        case .degraded: DGColor.warning
        case .needsReauth, .broken: DGColor.negative
        case .disabled: DGColor.muted
        }
    }
}

/// Connection detail: the status in plain words, what fixes it, the accounts it feeds, recent syncs
/// and any notice from the institution.
struct ConnectionDetailView: View {
    let detail: ConnectionDetail
    var notice: String?
    /// The accounts this connection feeds, each opening its detail (and so its transactions).
    var accounts: [AccountSummary] = []
    var accountDestination: (AccountSummary) -> AnyView = { _ in AnyView(EmptyView()) }
    /// FR-323 (M1.3): other ways to bring this bank in.
    var alternatives: [AlternativeRoute] = []
    var onSyncNow: () -> Void = {}
    var onRepair: () -> Void = {}
    var onRoute: (AlternativeRoute) -> Void = { _ in }
    /// Shown when set and the connection isn't already off.
    var onDisconnect: (() -> Void)?

    var body: some View {
        List {
            Section {
                VStack(alignment: .leading, spacing: DGSpace.s) {
                    ConnectionStatusLabel(status: detail.connection.status, syncing: detail.connection.syncing)
                    Text(statusText).foregroundStyle(DGColor.ink)
                    if let repair = detail.connection.repair, detail.connection.status.needsAttention {
                        Text(repair.reason).font(.subheadline).foregroundStyle(DGColor.ink2)
                    }
                    if detail.connection.balanceAtRisk.minorUnits > 0 {
                        Text("\(detail.connection.balanceAtRisk.formatted()) may be out of date")
                            .font(.subheadline).foregroundStyle(DGColor.ink2)
                    }
                }
                .accessibilityElement(children: .combine)
                if let notice {
                    Text(notice).font(.footnote).foregroundStyle(DGColor.accent)
                }
            }
            Section {
                if detail.connection.status.needsAttention, let repair = detail.connection.repair {
                    switch repair.kind {
                    case .retry:
                        Button("Try again", action: onRepair)
                    case .relink:
                        Button("Sign in to your bank again", action: onRepair)
                    case .importFallback:
                        Button("Import a statement instead", action: onRepair)
                    case .contactInstitution:
                        EmptyView()
                    }
                }
                if detail.connection.status != .disabled {
                    Button("Sync now", action: onSyncNow)
                }
            }
            if !accounts.isEmpty {
                Section("Accounts") {
                    ForEach(accounts) { account in
                        NavigationLink {
                            accountDestination(account)
                        } label: {
                            AccountRow(account: account)
                        }
                    }
                }
            }
            AlternativeRoutesSection(routes: alternatives, onRoute: onRoute)
            if !detail.notices.isEmpty {
                Section("From the institution") {
                    ForEach(detail.notices) { n in
                        VStack(alignment: .leading, spacing: DGSpace.xs) {
                            Text(n.title).font(.subheadline.weight(.semibold)).foregroundStyle(DGColor.ink)
                            Text(n.body).font(.footnote).foregroundStyle(DGColor.ink2)
                        }
                    }
                }
            }
            Section("Recent syncs") {
                if detail.runs.isEmpty {
                    Text("No syncs yet.").foregroundStyle(DGColor.muted)
                }
                ForEach(detail.runs.prefix(10)) { run in
                    HStack {
                        Text(run.startedAt, format: .dateTime.month(.abbreviated).day().hour().minute())
                            .font(.footnote)
                        Spacer()
                        Text(Self.outcome(run)).font(.footnote).foregroundStyle(DGColor.ink2)
                    }
                }
            }
            DisconnectSection(status: detail.connection.status, onDisconnect: onDisconnect)
        }
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle(detail.connection.title)
    }

    private var statusText: LocalizedStringKey {
        switch detail.connection.status {
        case .healthy: "Syncing normally."
        case .degraded: "The last sync didn't finish. DollarGuru will keep retrying."
        case .needsReauth: "Your bank needs you to sign in again before it can sync."
        case .broken: "This connection hasn't synced in over three days."
        case .disabled: "This connection is off. Your history is kept."
        }
    }

    static func outcome(_ run: SyncRunSummary) -> String {
        switch run.outcome {
        case "success": String(localized: "Done")
        case "partial": String(localized: "Partly done")
        case "failed": String(localized: "Failed")
        case "skipped": String(localized: "Skipped")
        case nil: String(localized: "Running")
        default: run.outcome ?? ""
        }
    }
}

/// Disconnect stops syncing; history stays. The screen asks for confirmation first.
struct DisconnectSection: View {
    let status: ConnectionStatus
    let onDisconnect: (() -> Void)?

    var body: some View {
        if let onDisconnect, status != .disabled {
            Section {
                Button("Disconnect", role: .destructive, action: onDisconnect)
            }
        }
    }
}
