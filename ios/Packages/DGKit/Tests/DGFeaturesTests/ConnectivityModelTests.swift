import DGModels
import DGStore
import Foundation
import Testing

@testable import DGFeatures

/// A scripted accounts/connections server.
actor FakeConnectivityAPI: ConnectivityAPI {
    var failWith: ConnectivityError?
    var offline = false
    private(set) var refreshAllCalls = 0
    private(set) var decisions: [(UUID, Bool)] = []
    private(set) var renames: [String?] = []
    private(set) var types: [[String?]] = []
    private(set) var confirmed: [UUID] = []

    func set(failWith error: ConnectivityError?, offline: Bool = false) {
        failWith = error
        self.offline = offline
    }

    private func check() throws {
        if offline { throw URLError(.notConnectedToInternet) }
        if let failWith { throw failWith }
    }

    func accounts() async throws -> [AccountSummary] {
        try check()
        return RiveraConnectivity.accounts
    }

    func account(_ id: UUID) async throws -> AccountDetail {
        try check()
        return RiveraConnectivity.visaDetail
    }

    func transactions(account: UUID, before cursor: String?) async throws -> TransactionPage {
        try check()
        return TransactionPage(transactions: RiveraConnectivity.visaTransactions, nextCursor: nil)
    }

    func healthCenter() async throws -> HealthCenter {
        try check()
        return RiveraConnectivity.health
    }

    func connection(_ id: UUID) async throws -> ConnectionDetail {
        try check()
        return RiveraConnectivity.lakeshoreDetail
    }

    func refreshAll(idempotencyKey: String) async throws {
        refreshAllCalls += 1
        try check()
    }

    func refresh(connection: UUID, idempotencyKey: String) async throws { try check() }

    func repair(connection: UUID, idempotencyKey: String) async throws -> RepairAction {
        try check()
        return RiveraConnectivity.retry
    }

    func decideDuplicate(review: UUID, confirm: Bool, idempotencyKey: String) async throws {
        try check()
        decisions.append((review, confirm))
    }

    func rename(account: UUID, to nickname: String?, idempotencyKey: String) async throws {
        try check()
        renames.append(nickname)
    }

    func setType(account: UUID, kind: String, plan: String?, idempotencyKey: String) async throws {
        try check()
        types.append([kind, plan])
    }

    func confirmType(account: UUID, idempotencyKey: String) async throws {
        try check()
        confirmed.append(account)
    }
}

@MainActor
@Suite struct ConnectivityModelTests {
    @Test func refreshAllLoadsAndSavesForOffline() async throws {
        let api = FakeConnectivityAPI()
        let store = try CacheStore.inMemory()
        let model = ConnectivityModel(api: api, store: store)
        await model.refreshAll()
        #expect(await api.refreshAllCalls == 1)
        #expect(model.accounts.count == 12)
        #expect(model.health?.needsAttention == 2)
        #expect(model.health?.balanceAtRisk.decimalString == "11520.00")

        // A fresh launch while offline shows the saved answers.
        await api.set(failWith: nil, offline: true)
        let offline = ConnectivityModel(api: api, store: store)
        offline.loadSaved()
        await offline.reload()
        #expect(offline.accounts.count == 12)
        #expect(offline.health?.balanceAtRisk.decimalString == "11520.00")
    }

    @Test func refreshTooSoonStillReloads() async throws {
        let api = FakeConnectivityAPI()
        let model = ConnectivityModel(api: api, store: try CacheStore.inMemory())
        await api.set(failWith: .tooSoon(retryAfterSeconds: nil))
        await model.refreshAll()
        #expect(model.accounts.isEmpty)  // every call failed with 429 in this script
        await api.set(failWith: nil)
        await model.refreshAll()
        #expect(model.accounts.count == 12)
    }

    @Test func signedOutEndsTheSession() async throws {
        let api = FakeConnectivityAPI()
        let model = ConnectivityModel(api: api, store: try CacheStore.inMemory())
        var signedOut = false
        model.onSignedOut = { signedOut = true }
        await api.set(failWith: .signedOut)
        await model.refreshAll()
        #expect(signedOut)
    }

    @Test func syncNowTooSoonSaysSoInPlainWords() async throws {
        let api = FakeConnectivityAPI()
        let model = ConnectivityModel(api: api, store: try CacheStore.inMemory())
        await api.set(failWith: .tooSoon(retryAfterSeconds: 600))
        await model.syncNow(RiveraConnectivity.maplecard)
        #expect(model.notice == "It synced a moment ago. Try again in a few minutes.")
    }

    @Test func renameTrimsAndAnEmptyNameGoesBackToTheOriginal() async throws {
        let api = FakeConnectivityAPI()
        let model = ConnectivityModel(api: api, store: try CacheStore.inMemory())
        let id = RiveraConnectivity.accounts[0].id
        #expect(await model.rename(id, to: " Bills ") == nil)
        #expect(await model.rename(id, to: "  ") == nil)
        #expect(await api.renames == ["Bills", nil])
        #expect(model.accounts.count == 12)  // the Money tab shows the new name at once
        await api.set(failWith: .forbidden)
        #expect(await model.rename(id, to: "X") == "Only adults in the household can do that.")
    }

    @Test func onlyAnInvestmentOrGicAccountKeepsAPlan() async throws {
        let api = FakeConnectivityAPI()
        let model = ConnectivityModel(api: api, store: try CacheStore.inMemory())
        let id = RiveraConnectivity.accounts[6].id
        #expect(await model.setType(id, kind: "investment", plan: "TFSA") == nil)
        #expect(await model.setType(id, kind: "fixed_income_holder", plan: nil) == nil)
        #expect(await model.setType(id, kind: "depository", plan: "TFSA") == nil)
        #expect(await api.types == [["investment", "TFSA"], ["fixed_income_holder", nil], ["depository", nil]])
        #expect(model.accounts.count == 12)  // the Money tab regroups at once
        await api.set(failWith: .forbidden)
        #expect(await model.setType(id, kind: "investment", plan: nil) == "Only adults in the household can do that.")
    }

    @Test func aGuessedTypeIsConfirmed() async throws {
        #expect(RiveraConnectivity.guessedDetail.typeIsGuessed)
        #expect(!RiveraConnectivity.visaDetail.typeIsGuessed)
        let api = FakeConnectivityAPI()
        let model = ConnectivityModel(api: api, store: try CacheStore.inMemory())
        let id = RiveraConnectivity.guessedDetail.account.id
        #expect(await model.confirmType(id) == nil)
        #expect(await api.confirmed == [id])
    }

    @Test func accountTypesInWords() {
        #expect(AccountWords.type(RiveraConnectivity.guessedDetail.account) == "Investments, TFSA")
        #expect(AccountWords.type(RiveraConnectivity.accounts[0]) == "Bank accounts")
        #expect(AccountWords.plan("SPOUSAL_RRSP") == "Spousal RRSP")
        #expect(AccountWords.kind("something_new") == "Other")
    }

    @Test func duplicateDecisionGoesToItsReview() async throws {
        let api = FakeConnectivityAPI()
        let model = ConnectivityModel(api: api, store: try CacheStore.inMemory())
        let txn = RiveraConnectivity.visaTransactions[1]
        #expect(await model.decideDuplicate(txn, confirm: false))
        let decisions = await api.decisions
        #expect(decisions.count == 1)
        #expect(decisions.first?.0 == txn.duplicateReviewId)
        #expect(decisions.first?.1 == false)
        // A row with no review has nothing to decide.
        #expect(!(await model.decideDuplicate(RiveraConnectivity.visaTransactions[0], confirm: true)))
    }
}
