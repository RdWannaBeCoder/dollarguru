import DGDesign
import DGModels
import SwiftUI

/// PRD §6 navigation: Home, Money, Wealth, Goals, Guru. Settings opens from Home.
struct MainTabView: View {
    let model: AppModel

    var body: some View {
        TabView {
            Tab("Home", systemImage: "house") {
                NavigationStack {
                    HomeView(snapshot: model.home, isOffline: model.isOffline)
                        .refreshable { await model.refresh() }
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
                PlaceholderScreen(
                    title: "Money", symbol: "list.bullet.rectangle",
                    heading: "Transactions and budgets",
                    message: "Your accounts, spending and budgets appear here once you connect a bank (Phase 1).")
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
