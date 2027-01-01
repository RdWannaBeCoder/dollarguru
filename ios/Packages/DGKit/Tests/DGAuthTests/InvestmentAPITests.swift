import DGModels
import Foundation
import OpenAPIRuntime
import Testing

@testable import DGAPI

/// These calls upload nothing.
struct NoTokens: AccessTokenProvider {
    func accessToken() async -> String? { nil }
    func renewAccessToken(rejected: String) async -> String? { nil }
}

/// What the app sends and understands for investment accounts (spec M1.4 §4).
@Suite struct InvestmentAPITests {
    static let id = LedgerAPITests.id

    static func client(_ server: OneAnswer) -> Client {
        Client(
            serverURL: URL(string: "https://dollarguru.example")!,
            configuration: Configuration(dateTranscoder: LenientDateTranscoder()), transport: server)
    }

    static func accounts(_ server: OneAnswer) -> LiveConnectivityAPI { LiveConnectivityAPI(client: client(server)) }

    static func imports(_ server: OneAnswer) -> LiveImportAPI {
        LiveImportAPI(client: client(server), uploader: StatementUploader(
                environment: APIEnvironment(baseURL: URL(string: "https://dollarguru.example")!), tokens: NoTokens()))
    }

    static let account = #"""
        {"id": "00000000-0000-4000-8000-000000000001", "name": "Alex TFSA", "nickname": null,
         "kind": "investment", "subtype": "tfsa", "side": "asset", "currency": "CAD", "registered_plan": "TFSA",
         "institution_id": null, "balance": {"amount": "64100.00", "currency": "CAD"}, "available": null,
         "balance_as_of": "2026-12-31T00:00:00Z", "stale": false, "status": "synced", "hidden": false,
         "connection_ids": []}
        """#

    static let batch = #"""
        {"id": "00000000-0000-4000-8000-000000000001", "status": "ready", "needs": null, "format": "pdf",
         "parser": null, "institution_id": null, "person_id": null, "document_id": null, "connection_id": null,
         "period_from": null, "period_to": null, "counts": {"rows": 2}, "checks_ok": true, "error_code": null,
         "duplicate_of": null, "created_at": "2026-12-20T15:02:00Z", "committed_at": null, "undone_at": null}
        """#

    static let investments = #"""
        {"import_id": "00000000-0000-4000-8000-000000000001",
         "accounts": [{"key": "0", "registered_plan": "TFSA", "cash": null},
                      {"key": "1", "registered_plan": null, "cash": {"amount": "12.00", "currency": "CAD"}}],
         "rows": [{"index": 0, "activity": "buy", "enters_ledger": true, "from_outside": true}],
         "positions": [{"account": "0", "name": "Maple Balanced Fund", "symbol": null, "units": "1200.123456",
                        "price": "40.00", "value": {"amount": "48004.94", "currency": "CAD"},
                        "as_of": "2026-12-31", "book_cost": null, "flagged": true}],
         "gics": [{"account": "1", "name": "1-year GIC", "principal": {"amount": "10000.00", "currency": "CAD"},
                   "rate_percent": "4.25", "issued_on": null, "matures_on": "2027-06-15", "compounding": null,
                   "payout": null, "redeemable": false, "maturity_value": null, "flagged": false}],
         "positions_kept": null}
        """#

    @Test func theTypeAndPlanAreSentTogether() async throws {
        let server = OneAnswer(200, Self.account)
        let api = Self.accounts(server)
        try await api.setType(account: Self.id, kind: "investment", plan: "TFSA", idempotencyKey: "k1")
        try await api.setType(account: Self.id, kind: "investment", plan: nil, idempotencyKey: "k2")
        let asked = await server.asked
        #expect(asked[0].method == "PATCH")
        #expect(asked[0].key == "k1")
        #expect(asked[0].body.contains(#""registered_plan" : "TFSA""#))
        #expect(!asked[1].body.contains(#""registered_plan" :"#))
        #expect(asked[1].body.contains(#""clear_registered_plan" : true"#))
    }

    @Test func confirmingATypeSendsNothingElse() async throws {
        let server = OneAnswer(200, Self.account)
        try await Self.accounts(server).confirmType(account: Self.id, idempotencyKey: "k")
        let asked = await server.asked
        #expect(asked.first?.method == "POST")
        #expect(asked.first?.path.hasSuffix("/confirm-type") == true)
        #expect(asked.first?.key == "k")
    }

    @Test func thePlanIsRead() async throws {
        let listed = try await Self.accounts(OneAnswer(200, #"{"accounts": [\#(Self.account)]}"#)).accounts()
        #expect(listed.first?.registeredPlan == "TFSA")
    }

    @Test func holdingsKeepTheirPrintedFigures() async throws {
        let read = try await Self.imports(OneAnswer(200, Self.investments)).investments(Self.id)
        let found = try #require(read)
        #expect(found.plans == ["0": "TFSA"])
        #expect(found.rows == [ImportActivity(index: 0, kind: "buy", entersLedger: true, fromOutside: true)])
        #expect(found.positions.first?.units == "1200.123456")
        #expect(found.positions.first?.value?.decimalString == "48004.94")
        #expect(found.positions.first?.bookCost == nil)
        #expect(found.positions.first?.flagged == true)
        #expect(found.gics.first?.ratePercent == "4.25")
        #expect(found.gics.first?.maturesOn == Wire.day("2027-06-15"))
    }

    @Test func anOlderServerHasNoInvestments() async throws {
        let server = OneAnswer(404, #"{"detail": "Not Found"}"#)
        #expect(try await Self.imports(server).investments(Self.id) == nil)
    }

    @Test func keepingHoldingsIsOnlySentWhenChosen() async throws {
        let server = OneAnswer(200, Self.batch)
        let api = Self.imports(server)
        _ = try await api.commit(Self.id, force: false, names: [:], keepHoldings: true, idempotencyKey: "k")
        _ = try await api.commit(Self.id, force: false, names: [:], keepHoldings: false, idempotencyKey: "k")
        _ = try await api.setOutsideRows(Self.id, rows: [], idempotencyKey: "k")
        let asked = await server.asked
        #expect(asked[0].body.contains(#""include_positions" : true"#))
        #expect(!asked[1].body.contains("include_positions"))
        #expect(asked[2].body.contains("outside_rows"))  // an empty list clears the earlier choice
    }
}
