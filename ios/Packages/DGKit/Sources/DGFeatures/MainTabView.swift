import DGDesign
import DGModels
import SwiftUI

/// PRD §6 navigation: Home, Money, Wealth, Goals, Guru. Settings opens from Home.
struct MainTabView: View {
    @Bindable var model: AppModel

    var body: some View {
        TabView {
            Tab("Home", systemImage: "house") {
                NavigationStack {
                    HomeView(
                        snapshot: model.home, isOffline: model.isOffline, health: model.connectivity.health,
                        hasAccounts: !model.connectivity.accounts.isEmpty, budget: model.budgets.home,
                        budgetDestination: { AnyView(BudgetDetailScreen(model: model, id: $0.id)) })
                        .refreshable { await model.refresh() }
                        // A category changed in Money shows here when Home comes back.
                        .task { await model.budgets.reload() }
                        .toolbar {
                            NavigationLink {
                                SettingsView(model: model)
                            } label: {
                                Image(systemName: "gearshape").accessibilityLabel(Text("Settings"))
                            }
                        }
                }
            }
            Tab("Money", systemImage: "creditcard") {
                MoneyScreen(model: model)
            }
            Tab("Wealth", systemImage: "chart.line.uptrend.xyaxis") {
                PlaceholderScreen(
                    title: "Wealth", symbol: "building.columns",
                    heading: "Net worth and investments",
                    message: "Investments, GICs, property and registered room arrive in Phase 2.")
            }
            Tab("Goals", systemImage: "target") {
                PlaceholderScreen(
                    title: "Goals", symbol: "flag.checkered",
                    heading: "Plans for what matters",
                    message: "Set goals and see when you'll reach them, starting in Phase 2.")
            }
            Tab("Guru", systemImage: "sparkles") {
                PlaceholderScreen(
                    title: "Guru", symbol: "bubble.left.and.text.bubble.right",
                    heading: "Guru arrives in Phase 3",
                    message: "Ask questions about your money and get answers grounded in your own numbers.")
            }
        }
        .sheet(isPresented: $model.showsImport) {
            ImportSheet(model: model, account: model.importAccount)
        }
        .sheet(isPresented: $model.showsConnect) {
            ConnectBankSheet(model: model)
        }
    }
}

struct PlaceholderScreen: View {
    let title: LocalizedStringKey
    let symbol: String
    let heading: LocalizedStringKey
    let message: LocalizedStringKey

    var body: some View {
        NavigationStack {
            ScrollView {
                DGEmptyState(symbol: symbol, title: heading, message: message).padding(DGSpace.l)
            }
            .background(DGColor.bg)
            .navigationTitle(title)
        }
    }
}
