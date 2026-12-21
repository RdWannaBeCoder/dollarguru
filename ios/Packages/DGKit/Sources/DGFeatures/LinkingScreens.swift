import DGDesign
import DGModels
import SwiftUI

// Connect a bank (spec M1.3 §7), bound to the live model. Entry points: Money › ⋯ › Connect a
// bank, Settings › Connections › +, a connection's alternative routes, and "Sign in to your bank
// again" on a connection that needs it (Plaid's update mode).

/// The Connect sheet: intro, then Plaid's own screens, then the result.
struct ConnectBankSheet: View {
    let model: AppModel
    @Environment(\.dismiss) private var dismiss

    private var linking: LinkingModel { model.linking }

    var body: some View {
        NavigationStack {
            Group {
                if linking.step == .intro {
                    ConnectBankIntroView(
                        mode: linking.mode, provider: linking.provider, isBusy: linking.isBusy,
                        onContinue: { Task { await linking.start() } },
                        onImport: { model.switchToImport() })
                } else {
                    LinkProgressView(
                        step: linking.step, onDone: { dismiss() },
                        destination: { id in AnyView(ConnectionDetailScreen(model: model, connectionId: id)) },
                        onRetry: { Task { await linking.retry() } },
                        onImport: { model.switchToImport(account: nil) })
                }
            }
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    // Closing mid-exchange is harmless: the server finishes and the Health Center shows it.
                    Button("Close") { dismiss() }
                }
            }
        }
        .onDisappear { Task { await model.connectFinished() } }
    }
}
