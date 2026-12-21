import DGDesign
import DGModels
import SwiftUI

/// Before Plaid Link opens (spec M1.3 §7): what happens, that access is read-only, and how many
/// free connections are left. Rahul's decision: at the cap DollarGuru warns but still lets Plaid
/// decide, and offers statement import as the other way in.
struct ConnectBankIntroView: View {
    let mode: LinkMode
    let provider: LinkProvider?
    var isBusy = false
    var onContinue: () -> Void = {}
    var onImport: () -> Void = {}

    var body: some View {
        List {
            Section {
                VStack(alignment: .leading, spacing: DGSpace.m) {
                    Image(systemName: "building.columns").font(.largeTitle).foregroundStyle(DGColor.accent)
                        .accessibilityHidden(true)
                    Text(mode == .create ? "Connect a bank" as LocalizedStringKey : "Sign in to your bank again")
                        .font(.title2.weight(.semibold)).foregroundStyle(DGColor.ink)
                    Text(mode == .create ? Self.createText : Self.updateText).foregroundStyle(DGColor.ink2)
                }
                .padding(.vertical, DGSpace.s)
            }
            .listRowBackground(Color.clear)
            Section {
                Label(
                    "Read-only: DollarGuru can see balances and transactions, never move money.", systemImage: "eye")
                Label("Up to 2 years of history comes in with the first sync.", systemImage: "clock.arrow.circlepath")
                if mode == .create { Label("You choose which accounts to share.", systemImage: "checklist") }
            }
            .font(.subheadline)
            .foregroundStyle(DGColor.ink)
            if mode == .create, let provider { BudgetSection(provider: provider, onImport: onImport) }
            Section {
                Button(action: onContinue) {
                    HStack {
                        Spacer()
                        if isBusy { ProgressView() } else { Text("Continue to Plaid").bold() }
                        Spacer()
                    }
                }
                .disabled(isBusy || provider?.enabled == false)
            } footer: {
                if provider?.enabled == false {
                    Text(
                        "DollarGuru's server isn't set up to connect banks yet. You can import statements instead.")
                }
            }
        }
        .scrollContentBackground(.hidden)
        .background(DGColor.bg)
        .navigationTitle(mode == .create ? "Connect a bank" as LocalizedStringKey : "Repair connection")
        .navigationBarTitleDisplayMode(.inline)
    }

    static let createText: LocalizedStringKey = """
        Plaid's secure screens open next. You sign in to your bank there; DollarGuru never sees \
        your password.
        """
    static let updateText: LocalizedStringKey = """
        Plaid's secure screens open next. Sign in to your bank there to resume syncing. Your \
        accounts and history stay as they are.
        """
}

/// "Uses 1 of your 10 free bank connections": Plaid's free plan counts every bank ever connected.
struct BudgetSection: View {
    let provider: LinkProvider
    var onImport: () -> Void = {}

    var body: some View {
        if let budget = provider.budget {
            Section {
                VStack(alignment: .leading, spacing: DGSpace.xs) {
                    Text(Self.headline(budget)).font(.subheadline.weight(.semibold)).foregroundStyle(tint(budget))
                    Text(Self.detail(budget)).font(.footnote).foregroundStyle(DGColor.ink2)
                }
                .accessibilityElement(children: .combine)
                if budget.warning == .atCap {
                    Button("Import a statement instead", action: onImport)
                }
            } header: {
                Text("Free connections")
            }
        }
    }

    private func tint(_ budget: LinkBudget) -> Color {
        switch budget.warning {
        case .atCap?: DGColor.negative
        case .near?: DGColor.warning
        case nil: DGColor.ink
        }
    }

    static func headline(_ budget: LinkBudget) -> String {
        if budget.warning == .atCap {
            return String(localized: "All \(budget.itemCap) free connections are used")
        }
        return String(localized: "Uses 1 of your \(budget.itemCap) free bank connections (\(left(budget)) left)")
    }

    static func detail(_ budget: LinkBudget) -> String {
        switch budget.warning {
        case .atCap?:
            String(localized: """
                Plaid will probably refuse a new bank. You can still try, or import statements from it \
                instead.
                """)
        case .near?:
            String(localized: """
                Each bank login uses one, and disconnecting doesn't give it back. Use the last ones \
                carefully.
                """)
        case nil:
            String(localized: "Each bank login uses one, and disconnecting doesn't give it back.")
        }
    }

    static func left(_ budget: LinkBudget) -> Int { budget.itemsLeft ?? max(budget.itemCap - budget.itemsUsed, 0) }
}

/// After Continue: waiting for Plaid, connecting, and the result in plain words.
struct LinkProgressView: View {
    let step: LinkingModel.Step
    var onDone: () -> Void = {}
    /// The connection's detail screen (bound to the live model by the sheet).
    var destination: (UUID) -> AnyView = { _ in AnyView(EmptyView()) }
    var onRetry: () -> Void = {}
    var onImport: () -> Void = {}

    var body: some View {
        ScrollView {
            VStack(spacing: DGSpace.l) {
                content
            }
            .padding(DGSpace.l)
            .frame(maxWidth: .infinity)
        }
        .background(DGColor.bg)
        .navigationTitle("Connect a bank")
        .navigationBarTitleDisplayMode(.inline)
    }

    @ViewBuilder private var content: some View {
        switch step {
        case .intro, .preparing, .inLink:
            Waiting(title: "Opening Plaid…", message: "This usually takes a few seconds.")
        case .connecting:
            Waiting(title: "Connecting…", message: "Plaid is confirming the connection with your bank.")
        case .connected(let connection, let mode):
            ConnectedResult(mode: mode, connection: connection, onDone: onDone, destination: destination)
        case .duplicate(let connection):
            DGEmptyState(
                symbol: "link", title: "Already connected",
                message: "You already connected this bank. If it stopped syncing, repair that connection instead.")
            if let connection {
                NavigationLink("Open that connection") { destination(connection) }.buttonStyle(.borderedProminent)
            }
            Button("Close", action: onDone).buttonStyle(.bordered)
        case .cancelled:
            DGEmptyState(symbol: "xmark.circle", title: "Not connected", message: "Nothing was connected or saved.")
            Button("Try again", action: onRetry).buttonStyle(.borderedProminent)
            Button("Close", action: onDone).buttonStyle(.bordered)
        case .failed(let code):
            DGEmptyState(
                symbol: "exclamationmark.triangle", title: "Couldn't connect",
                message: "\(LinkMessages.text(for: code))")
            if LinkMessages.offersImport(code) {
                Button("Import a statement instead", action: onImport).buttonStyle(.borderedProminent)
            }
            Button("Try again", action: onRetry).buttonStyle(.bordered)
        }
    }
}

private struct Waiting: View {
    let title: LocalizedStringKey
    let message: LocalizedStringKey

    var body: some View {
        ProgressView().controlSize(.large)
        Text(title).font(.headline).foregroundStyle(DGColor.ink)
        Text(message).font(.subheadline).foregroundStyle(DGColor.ink2).multilineTextAlignment(.center)
    }
}

private struct ConnectedResult: View {
    let mode: LinkMode
    let connection: UUID?
    let onDone: () -> Void
    let destination: (UUID) -> AnyView

    var body: some View {
        DGEmptyState(
            symbol: "checkmark.circle",
            title: mode == .create ? "Connected" : "Signed in again",
            message: mode == .create
                ? "Bringing in up to 2 years of history. Your accounts appear in Money in a few minutes."
                : "Syncing again now. Anything missed while it was broken comes in with this sync.")
        if let connection {
            NavigationLink("See the connection") { destination(connection) }.buttonStyle(.borderedProminent)
        }
        Button("Done", action: onDone).buttonStyle(.bordered)
    }
}

/// FR-323: other ways to bring this bank in, from the institution's routing on the server.
struct AlternativeRoutesSection: View {
    let routes: [AlternativeRoute]
    var onRoute: (AlternativeRoute) -> Void = { _ in }

    var body: some View {
        if !routes.isEmpty {
            Section("Other ways to bring this bank in") {
                ForEach(routes) { route in
                    Button {
                        onRoute(route)
                    } label: {
                        Label(route.label, systemImage: route.action == .importStatement ? "doc.text" : "link")
                    }
                }
            }
        }
    }
}
