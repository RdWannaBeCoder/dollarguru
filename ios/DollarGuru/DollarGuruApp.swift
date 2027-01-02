import DGAPI
import DGAuth
import DGFeatures
import DGStore
import SwiftUI

@main
struct DollarGuruApp: App {
    @State private var model: AppModel?
    @State private var failure: String?

    var body: some Scene {
        WindowGroup {
            Group {
                if let model {
                    RootView(model: model)
                } else if let failure {
                    Text(failure).padding()
                } else {
                    ProgressView()
                }
            }
            .task { await boot() }
        }
    }

    @MainActor
    private func boot() async {
        guard model == nil else { return }
        guard let environment = APIEnvironment.fromBundle() else {
            failure = "DGServerURL is missing or not https (see ios/Config/Release.xcconfig.example)."
            return
        }
        do {
            let store = try CacheStore.open(at: Self.cacheURL())
            let keychain = Keychain()
            let session = await SessionManager(
                environment: environment, keychain: keychain, deviceKey: Self.deviceKey(keychain))
            model = AppModel(
                session: session, store: store, sync: LiveSyncAPI(client: session.client),
                households: LiveHouseholdAPI(client: session.client),
                connectivity: LiveConnectivityAPI(client: session.client),
                imports: LiveImportAPI(
                    client: session.client,
                    uploader: StatementUploader(environment: environment, tokens: session)),
                linking: LiveLinkingAPI(client: session.client),
                ledger: LiveLedgerAPI(client: session.client), budgets: LiveBudgetsAPI(client: session.client),
                launcher: PlaidLinkLauncher())
        } catch {
            failure = "Could not open the local cache."
        }
    }

    /// The cache lives in the App Group container so widgets can read it later (M1.14).
    private static func cacheURL() throws -> URL {
        guard
            let group = FileManager.default.containerURL(
                forSecurityApplicationGroupIdentifier: "group.dollarguru.app")
        else { throw CocoaError(.fileNoSuchFile) }
        return group.appending(path: "Library/Caches/dollarguru-cache.sqlite")
    }

    private static func deviceKey(_ keychain: Keychain) -> any DeviceKey {
        #if targetEnvironment(simulator) && DEBUG
            SoftwareKey(keychain: keychain)
        #else
            AppAttestKey(keychain: keychain)
        #endif
    }
}
