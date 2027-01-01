import DGModels
import Foundation
import HTTPTypes
import OpenAPIRuntime
import Testing

@testable import DGAPI

/// A server that gives one answer and keeps what it was asked.
actor OneAnswer: ClientTransport {
    struct Asked {
        var method: String
        var path: String
        var key: String?
        var body: String
    }

    private let status: Int
    private let json: String
    private let failure: (any Error)?
    private(set) var asked: [Asked] = []

    init(_ status: Int = 200, _ json: String = "", failure: (any Error)? = nil) {
        self.status = status
        self.json = json
        self.failure = failure
    }

    func send(
        _ request: HTTPRequest, body: HTTPBody?, baseURL: URL, operationID: String
    ) async throws -> (HTTPResponse, HTTPBody?) {
        var sent = ""
        if let body { sent = try await String(collecting: body, upTo: 1 << 16) }
        let key = HTTPField.Name("Idempotency-Key").flatMap { request.headerFields[$0] }
        asked.append(Asked(method: request.method.rawValue, path: request.path ?? "", key: key, body: sent))
        if let failure { throw failure }
        var response = HTTPResponse(status: .init(code: status))
        response.headerFields[.contentType] = "application/json"
        return (response, HTTPBody(json))
    }
}

@Suite struct LedgerAPITests {
    static let id = UUID(uuidString: "00000000-0000-4000-8000-000000000001")!
    static let other = UUID(uuidString: "00000000-0000-4000-8000-000000000002")!

    static func api(_ server: OneAnswer) -> LiveLedgerAPI {
        LiveLedgerAPI(
            client: Client(
                serverURL: URL(string: "https://dollarguru.example")!,
                configuration: Configuration(dateTranscoder: LenientDateTranscoder()), transport: server,
                middlewares: [LedgerErrorMiddleware()]))
    }

    static let category = #"{"id": "00000000-0000-4000-8000-000000000002", "key": "groceries", "# +
        #""name": "Groceries", "group": "essential"}"#

    static let transaction = #"""
        {"id": "00000000-0000-4000-8000-000000000001", "account_id": "00000000-0000-4000-8000-000000000002",
         "posted_on": "2026-12-11", "authorized_at": null, "pending": false,
         "amount": {"amount": "-186.42", "currency": "CAD"}, "description": "LAKEVIEW GROCER #112 OTTAWA",
         "merchant_key": "sys:fixture_lakeview_grocer", "merchant_name": "Lakeview Grocer", "kind": "spend",
         "source": "email", "version": 2, "category": \#(category), "split_count": 1, "step": "merchant",
         "estimate": false, "needs_review": false, "tags": ["shared"], "note": null, "excluded": false,
         "business": false, "transfer_id": null}
        """#

    static let detail = #"""
        {"transaction": \#(transaction), "why": "You always choose Groceries here.",
         "splits": [{"category": \#(category), "amount": {"amount": "-186.42", "currency": "CAD"}, "memo": null}],
         "transfers": [], "similar_count": 3}
        """#

    @Test func searchSendsTheFiltersAndKeepsExactAmounts() async throws {
        let server = OneAnswer(200, #"{"transactions": [\#(Self.transaction)], "next_cursor": "c2"}"#)
        let size = Money(minorUnits: -18642, currency: "CAD", scale: 2)
        let query = LedgerQuery(view: .transfers, text: " lakeview ", direction: .outgoing, size: size)
        let page = try await Self.api(server).search(query, before: "c1")
        let path = try #require(await server.asked.first?.path)
        for part in ["q=lakeview", "view=transfers", "direction=out", "amount_min=186.42", "amount_max=186.42",
                     "before=c1"] {
            #expect(path.contains(part), "\(part) in \(path)")
        }
        #expect(page.nextCursor == "c2")
        let row = try #require(page.transactions.first)
        #expect(row.amount.minorUnits == -18642)
        #expect(row.title == "Lakeview Grocer")
        #expect(row.category?.name == "Groceries")
        #expect(row.step == .merchant)
        #expect(!row.pending)
    }

    @Test func anEditSendsOnlyWhatChanges() async throws {
        let server = OneAnswer(200, #"{"edit_id": null, "transaction": \#(Self.detail)}"#)
        let fresh = try await Self.api(server).edit(
            Self.id, version: 2, LedgerChange(categoryId: Self.other), key: "k1")
        #expect(fresh.similarCount == 3)
        let asked = try #require(await server.asked.first)
        #expect(asked.method == "POST")
        #expect(asked.path == "/v1/transactions/\(Self.id.uuidString.lowercased())/edits")
        #expect(asked.key == "k1")
        let body = try JSONSerialization.jsonObject(with: Data(asked.body.utf8)) as? [String: Any]
        #expect(Set((body ?? [:]).keys) == ["expected_version", "category_id"])
    }

    @Test func aRefusalCarriesTheServersCodeAndReason() async throws {
        func thrown(_ status: Int, _ json: String) async -> LedgerError? {
            do {
                _ = try await Self.api(OneAnswer(status, json)).detail(Self.id)
                return nil
            } catch {
                return error as? LedgerError
            }
        }
        #expect(
            await thrown(409, #"{"code": "version_conflict", "message": "it changed"}"#)
                == .conflict(code: "version_conflict", message: "it changed"))
        #expect(
            await thrown(422, #"{"code": "invalid_input", "message": "a split cannot be zero"}"#)
                == .invalid(message: "a split cannot be zero"))
        #expect(await thrown(401, "{}") == .signedOut)
        #expect(await thrown(403, "{}") == .forbidden)
        #expect(await thrown(404, "{}") == .notFound)
        #expect(await thrown(502, "<html>") == .server(status: 502))
    }

    @Test func noAnswerIsToldApartFromARefusal() async throws {
        let offline = Self.api(OneAnswer(failure: URLError(.notConnectedToInternet)))
        await #expect(throws: LedgerError.unreachable) { try await offline.review() }
        // A search the person typed past is not "offline".
        let typedPast = Self.api(OneAnswer(failure: URLError(.cancelled)))
        await #expect(throws: CancellationError.self) { try await typedPast.search(LedgerQuery(), before: nil) }
    }

    @Test func aRuleKeepsEveryConditionBothWays() async throws {
        let conditions = RuleConditions(
            merchantKey: "sys:fixture_fithub", words: .init(match: .startsWith, value: "FITHUB"), minSize: "50.00",
            maxSize: "60.00", accountIds: [Self.other], direction: .outgoing, firstDayOfMonth: 1, lastDayOfMonth: 15)
        let actions = RuleActions(categoryId: Self.other, tags: ["gym"], exclude: true)
        #expect(LiveLedgerAPI.wire(RuleConditions()) == .init())
        let out = Components.Schemas.RuleOut(
            id: Self.id.uuidString, summary: "s", conditions: LiveLedgerAPI.wire(conditions),
            actions: LiveLedgerAPI.wire(actions), origin: .user, status: .active, usable: true, hits: 2)
        let rule = try #require(LiveLedgerAPI.map(out))
        #expect(rule.conditions == conditions)
        #expect(rule.actions == actions)
    }
}
