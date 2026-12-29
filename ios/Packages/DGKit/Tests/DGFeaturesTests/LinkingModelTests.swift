import DGModels
import Foundation
import Testing

@testable import DGFeatures

/// Synthetic Plaid link fixtures (Rivera; no real tokens or institutions).
enum RiveraLinking {
    static let session = RiveraConnectivity.id(401)
    static let newConnection = RiveraConnectivity.id(402)
    static let expires = RiveraConnectivity.at("2026-12-12T15:11:00Z")

    static let budget = LinkBudget(itemsUsed: 3, itemCap: 10, itemsLeft: 7, warning: nil)
    static let nearBudget = LinkBudget(itemsUsed: 9, itemCap: 10, itemsLeft: 1, warning: .near)
    static let fullBudget = LinkBudget(itemsUsed: 10, itemCap: 10, itemsLeft: 0, warning: .atCap)
    static let provider = LinkProvider(enabled: true, environment: "production", budget: budget)

    static let alternatives = [
        AlternativeRoute(adapter: "file", action: .importStatement, label: "Import a statement"),
    ]

    static func linkSession(_ status: LinkSession.Status, mode: LinkMode = .create) -> LinkSession {
        LinkSession(
            id: session, mode: mode, status: status, linkToken: status == .ready ? "link-sandbox-test" : nil,
            expiresAt: expires, connectionId: [.done, .duplicate].contains(status) ? newConnection : nil,
            errorCode: status == .failed ? "item_limit" : nil, budget: budget)
    }

    static let success = LinkOutcome.success(
        publicToken: "public-sandbox-test",
        institution: .init(id: "ins_test", name: "Lakeshore Credit Union"),
        accounts: [.init(id: "acc-1", name: "Chequing", mask: "0917")])
}

/// A scripted link-session server: each `session` call returns the next status.
actor FakeLinkingAPI: LinkingAPI {
    var statuses: [LinkSession.Status]
    var createError: LinkingError?
    private(set) var created: [(LinkMode, UUID?)] = []
    private(set) var completed: [LinkOutcome] = []
    private(set) var exits: [String?] = []
    private(set) var exitDetails: [LinkOutcome.ExitDetails] = []
    private(set) var recorded: [LinkStep] = []
    /// How many `record` calls fail before one works (the app was in the background).
    var failingRecords = 0
    private(set) var disconnected: [UUID] = []

    init(statuses: [LinkSession.Status], createError: LinkingError? = nil) {
        self.statuses = statuses
        self.createError = createError
    }

    func plaid() async throws -> LinkProvider { RiveraLinking.provider }

    func createSession(mode: LinkMode, connection: UUID?, idempotencyKey: String) async throws -> LinkSession {
        if let createError { throw createError }
        created.append((mode, connection))
        return RiveraLinking.linkSession(.pending, mode: mode)
    }

    func session(_ id: UUID) async throws -> LinkSession {
        let status = statuses.isEmpty ? .exchanging : statuses.removeFirst()
        return RiveraLinking.linkSession(status, mode: created.last?.0 ?? .create)
    }

    func complete(_ id: UUID, outcome: LinkOutcome, idempotencyKey: String) async throws -> LinkSession {
        completed.append(outcome)
        return RiveraLinking.linkSession(.exchanging, mode: created.last?.0 ?? .create)
    }

    func exit(
        _ id: UUID, errorCode: String?, exitStatus: String?, details: LinkOutcome.ExitDetails, idempotencyKey: String
    ) async throws {
        exits.append(errorCode)
        exitDetails.append(details)
    }

    func failRecords(_ count: Int) { failingRecords = count }

    func record(_ steps: [LinkStep], session: UUID, idempotencyKey: String) async throws {
        if failingRecords > 0 {
            failingRecords -= 1
            throw LinkingError.server(status: 0)
        }
        recorded.append(contentsOf: steps)
    }

    func alternatives(connection: UUID) async throws -> [AlternativeRoute] { RiveraLinking.alternatives }

    func disconnect(connection: UUID, idempotencyKey: String) async throws {
        disconnected.append(connection)
    }
}

@MainActor
final class FakeLauncher: LinkLauncher {
    var outcome: LinkOutcome
    private(set) var tokens: [String] = []
    var steps: [LinkStep] = []

    init(_ outcome: LinkOutcome) {
        self.outcome = outcome
    }

    func open(linkToken: String, onStep: @escaping @MainActor @Sendable (LinkStep) -> Void) async -> LinkOutcome {
        tokens.append(linkToken)
        for step in steps { onStep(step) }
        return outcome
    }
}

@MainActor
@Suite struct LinkingModelTests {
    func model(_ api: FakeLinkingAPI, _ launcher: FakeLauncher) -> LinkingModel {
        LinkingModel(api: api, launcher: launcher, pollInterval: .milliseconds(1), tokenPolls: 5, exchangePolls: 5)
    }

    @Test func newBankConnects() async throws {
        let api = FakeLinkingAPI(statuses: [.ready, .exchanging, .done])
        let launcher = FakeLauncher(RiveraLinking.success)
        let linking = model(api, launcher)
        linking.begin(mode: .create)
        await linking.loadProvider()
        #expect(linking.provider?.budget?.itemsLeft == 7)

        await linking.start()

        #expect(launcher.tokens == ["link-sandbox-test"])
        #expect(await api.completed == [RiveraLinking.success])
        #expect(linking.step == .connected(connection: RiveraLinking.newConnection, mode: .create))
    }

    @Test func repairUsesUpdateModeOnTheSameConnection() async throws {
        let api = FakeLinkingAPI(statuses: [.ready, .done])
        let linking = model(api, FakeLauncher(RiveraLinking.success))
        linking.begin(mode: .update, connection: RiveraConnectivity.lakeshore)

        await linking.start()

        let created = await api.created
        #expect(created.count == 1 && created[0].0 == .update && created[0].1 == RiveraConnectivity.lakeshore)
        #expect(linking.step == .connected(connection: RiveraLinking.newConnection, mode: .update))
    }

    @Test func sameBankTwiceOffersTheExistingConnection() async throws {
        let api = FakeLinkingAPI(statuses: [.ready, .duplicate])
        let linking = model(api, FakeLauncher(RiveraLinking.success))
        linking.begin(mode: .create)

        await linking.start()

        #expect(linking.step == .duplicate(connection: RiveraLinking.newConnection))
    }

    @Test func planLimitSaysSoAndOffersImport() async throws {
        let api = FakeLinkingAPI(statuses: [.ready, .failed])
        let linking = model(api, FakeLauncher(RiveraLinking.success))
        linking.begin(mode: .create)

        await linking.start()

        #expect(linking.step == .failed(code: "item_limit"))
        #expect(LinkMessages.offersImport("item_limit"))
    }

    @Test func closingLinkIsACancelAndTellsTheServer() async throws {
        let api = FakeLinkingAPI(statuses: [.ready])
        let linking = model(api, FakeLauncher(.exit(errorCode: nil, exitStatus: "requires_credentials")))
        linking.begin(mode: .create)

        await linking.start()

        #expect(linking.step == .cancelled)
        #expect(await api.exits == [nil])
        #expect(await api.completed.isEmpty)
    }

    @Test func linkErrorIsShownInPlainWords() async throws {
        let api = FakeLinkingAPI(statuses: [.ready])
        let linking = model(api, FakeLauncher(.exit(errorCode: "INSTITUTION_DOWN", exitStatus: nil)))
        linking.begin(mode: .create)

        await linking.start()

        #expect(linking.step == .failed(code: "INSTITUTION_DOWN"))
        #expect(LinkMessages.text(for: "INSTITUTION_DOWN") != LinkMessages.text(for: "SOMETHING_NEW"))
    }

    @Test func aFailedAttemptReportsItsStepsAndPlaidIds() async throws {
        let api = FakeLinkingAPI(statuses: [.ready])
        await api.failRecords(1)  // the first upload is lost; the end of the attempt sends it again
        let details = LinkOutcome.ExitDetails(sessionId: "sess-1", requestId: "req-1", institutionId: "ins_test")
        let launcher = FakeLauncher(.exit(errorCode: "INVALID_MFA", exitStatus: "requires_code", details: details))
        let at = RiveraLinking.expires
        launcher.steps = [
            LinkStep(name: "TRANSITION_VIEW", at: at, view: "MFA", mfaType: "DEVICE", sessionId: "sess-1"),
            LinkStep(name: "ERROR", at: at, errorCode: "INVALID_MFA", sessionId: "sess-1"),
        ]
        let linking = model(api, launcher)
        linking.begin(mode: .create)

        await linking.start()

        #expect(linking.step == .failed(code: "INVALID_MFA"))
        #expect(await api.exitDetails == [details])
        for _ in 0..<200 {
            if await api.recorded.count == 2 { break }
            try await Task.sleep(for: .milliseconds(5))
        }
        #expect(await api.recorded == launcher.steps)
    }

    @Test func anUnknownCodeIsShownSoItCanBeLookedUp() {
        #expect(LinkMessages.text(for: "SOMETHING_NEW").contains("SOMETHING_NEW"))
        #expect(!LinkMessages.text(for: "INVALID_MFA").contains("INVALID_MFA"))
    }

    @Test func noTokenFromTheServerMeansItIsNotReady() async throws {
        let api = FakeLinkingAPI(statuses: [.pending, .pending, .pending, .pending, .pending, .pending])
        let launcher = FakeLauncher(RiveraLinking.success)
        let linking = model(api, launcher)
        linking.begin(mode: .create)

        await linking.start()

        #expect(launcher.tokens.isEmpty)
        #expect(linking.step == .failed(code: "worker_unavailable"))
        #expect(!LinkMessages.offersImport("worker_unavailable"))
    }

    @Test func serverWithoutPlaidKeysIsUnavailable() async throws {
        let api = FakeLinkingAPI(statuses: [], createError: .unavailable)
        let linking = model(api, FakeLauncher(RiveraLinking.success))
        linking.begin(mode: .create)

        await linking.start()

        #expect(linking.step == .failed(code: "worker_unavailable"))
    }

    @Test func retryStartsAFreshSession() async throws {
        let api = FakeLinkingAPI(statuses: [.ready, .ready, .done])
        let launcher = FakeLauncher(.exit(errorCode: nil, exitStatus: nil))
        let linking = model(api, launcher)
        linking.begin(mode: .create)
        await linking.start()
        #expect(linking.step == .cancelled)

        launcher.outcome = RiveraLinking.success
        await linking.retry()

        #expect(await api.created.count == 2)
        #expect(linking.step == .connected(connection: RiveraLinking.newConnection, mode: .create))
    }

    @Test func disconnectAndAlternatives() async throws {
        let api = FakeLinkingAPI(statuses: [])
        let linking = model(api, FakeLauncher(RiveraLinking.success))

        #expect(await linking.alternatives(for: RiveraConnectivity.lakeshore) == RiveraLinking.alternatives)
        #expect(await linking.disconnect(RiveraConnectivity.lakeshore))
        #expect(await api.disconnected == [RiveraConnectivity.lakeshore])
    }

    @Test func budgetWording() {
        #expect(BudgetSection.headline(RiveraLinking.budget) == "Uses 1 of your 10 free bank connections (7 left)")
        #expect(BudgetSection.headline(RiveraLinking.fullBudget) == "All 10 free connections are used")
    }
}
