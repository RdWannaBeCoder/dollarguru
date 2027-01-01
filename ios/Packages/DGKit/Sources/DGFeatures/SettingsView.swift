import DGDesign
import DGModels
import SwiftUI

struct SettingsView: View {
    let model: AppModel
    @State private var confirmSignOut = false

    var body: some View {
        List {
            Section("Household") {
                LabeledContent("Name", value: model.home.household?.name ?? "—")
                LabeledContent("Currency", value: model.home.household?.baseCurrency ?? "—")
            }
            Section {
                NavigationLink {
                    HealthCenterScreen(model: model)
                } label: {
                    LabeledContent("Connections") {
                        if let n = model.connectivity.health?.needsAttention, n > 0 {
                            Text("\(n) need attention").foregroundStyle(DGColor.negative)
                        }
                    }
                }
                NavigationLink("Statement imports") {
                    ImportsScreen(model: model)
                }
            }
            Section("Transactions") {
                NavigationLink("Rules") { RulesScreen(model: model) }
                NavigationLink("Categories") { CategoriesScreen(model: model) }
                NavigationLink("Activity") { ActivityScreen(model: model) }
                NavigationLink("Claude suggestions") { ClaudeSuggestionsScreen(model: model) }
            }
            Section {
                ForEach(model.devices) { device in
                    VStack(alignment: .leading) {
                        Text(device.name)
                        Text(device.lastSeen, format: .relative(presentation: .named))
                            .font(.caption).foregroundStyle(DGColor.muted)
                    }
                    .swipeActions {
                        if !device.isThisDevice {
                            Button("Sign out", role: .destructive) {
                                Task { await model.revoke(device) }
                            }
                        }
                    }
                }
            } header: {
                Text("Signed-in devices")
            } footer: {
                Text("Swipe a lost device to sign it out.")
            }
            Section {
                Button("Sign out", role: .destructive) { confirmSignOut = true }
            }
        }
        .navigationTitle("Settings")
        .task { await model.loadDevices() }
        .confirmationDialog("Sign out of DollarGuru on this iPhone?", isPresented: $confirmSignOut) {
            Button("Sign out", role: .destructive) { Task { await model.signOut() } }
        }
    }
}
