import DGModels
import Foundation
import Testing

@testable import DGAPI

@Suite struct BudgetsAPITests {
    static let id = LedgerAPITests.id
    static let other = LedgerAPITests.other

    static func api(_ server: OneAnswer) -> LiveBudgetsAPI {
        LiveBudgetsAPI(client: LedgerAPITests.api(server).client)
    }

    static func cad(_ amount: String) -> String { #"{"amount": "\#(amount)", "currency": "CAD"}"# }

    static func figures(projected: String = "null") -> String {
        #"""
        {"planned": \#(cad("1100.00")), "carried_in": \#(cad("-20.00")), "available": \#(cad("1080.00")),
         "spent": \#(cad("612.00")), "pending": \#(cad("3.00")), "remaining": \#(cad("468.00")),
         "used_percent": 57, "projected": \#(projected), "status": "heading_over", "threshold": null}
        """#
    }

    static let period = #"""
        {"start": "2026-12-01", "end": "2026-12-31", "days": 31, "days_elapsed": 12,
         "total": \#(figures()),
         "lines": [{"id": "00000000-0000-4000-8000-000000000002", "name": null,
                    "category_ids": ["00000000-0000-4000-8000-000000000001"],
                    "carry": {"rollover": "unused", "cap": \#(cad("50.00"))},
                    "figures": \#(figures(projected: cad("1164.41")))}],
         "everything_else": \#(figures()), "everything_else_carry": {"rollover": "none", "cap": null},
         "history_periods": 1, "early_estimate": true, "unsorted_count": 2, "unsorted": \#(cad("54.00"))}
        """#

    static let budget = #"""
        {"id": "00000000-0000-4000-8000-000000000001", "name": "Household", "period_type": "monthly",
         "start_on": "2026-11-01", "end_on": null, "second_day": null, "on_home": true, "archived": false,
         "version": 3, "thresholds": [80, 100],
         "filter": {"account_ids": [], "tags": ["shared"], "merchant_keys": [], "without_tags": [],
                    "business": false, "by_hand": false},
         "period": \#(period), "unconverted_count": 1, "engine_version": "budgets/1", "inputs_hash": "sha256:0"}
        """#

    static func sent(_ server: OneAnswer) async throws -> (asked: OneAnswer.Asked, body: [String: Any]) {
        let asked = try #require(await server.asked.first)
        let body = try? JSONSerialization.jsonObject(with: Data(asked.body.utf8)) as? [String: Any]
        return (asked, body ?? [:])
    }

    @Test func aBudgetKeepsExactAmountsAndDays() async throws {
        let server = OneAnswer(200, #"{"budgets": [\#(Self.budget)]}"#)
        let found = try #require(try await Self.api(server).budgets(archived: false).first)
        #expect(found.kind == .monthly)
        #expect(found.version == 3)
        #expect(found.filter.tags == ["shared"])
        #expect(found.unconvertedCount == 1)
        #expect(Wire.dayString(found.period.start) == "2026-12-01")
        #expect(found.period.total.carriedIn.minorUnits == -2000)
        #expect(found.period.total.projected == nil)
        let line = try #require(found.period.lines.first)
        #expect(line.id == Self.other)
        #expect(line.figures.projected?.minorUnits == 116_441)
        #expect(line.figures.status == .headingOver)
        #expect(line.carry == BudgetCarry(rollover: .unused, cap: Money(minorUnits: 5000, currency: "CAD", scale: 2)))
    }

    @Test func aPeriodWithABrokenLineIsNotShown() async throws {
        let broken = Self.budget.replacingOccurrences(of: #""amount": "1164.41""#, with: #""amount": "x""#)
        #expect(try await Self.api(OneAnswer(200, #"{"budgets": [\#(broken)]}"#)).budgets(archived: false).count == 1)
        let worse = Self.budget.replacingOccurrences(of: #""amount": "612.00""#, with: #""amount": "x""#)
        #expect(try await Self.api(OneAnswer(200, #"{"budgets": [\#(worse)]}"#)).budgets(archived: false).isEmpty)
    }

    @Test(arguments: [
        (BudgetPart.all, nil), (.everythingElse, "line=rest"),
        (.line(BudgetsAPITests.other), "line=00000000-0000-4000-8000-000000000002"),
    ] as [(BudgetPart, String?)])
    func transactionsAskForOnePart(part: BudgetPart, wanted: String?) async throws {
        let row = #"""
            {"transaction": \#(LedgerAPITests.transaction), "line_id": null, "counted": \#(Self.cad("186.42")),
             "by_hand": true}
            """#
        let server = OneAnswer(200, #"{"transactions": [\#(row)], "total": 51, "next_offset": 50}"#)
        let day = try #require(Wire.day("2026-11-30"))
        let page = try await Self.api(server).transactions(Self.id, on: day, part: part, offset: 0)
        let path = try #require(await server.asked.first?.path)
        #expect(path.contains("on=2026-11-30"))
        #expect(wanted.map(path.contains) ?? !path.contains("line="), "\(path)")
        #expect(page.transactions.first?.counted.minorUnits == 18642)
        #expect(page.transactions.first?.byHand == true)
        #expect(page.nextOffset == 50)
    }

    @Test func aPlanIsSentWhole() async throws {
        let server = OneAnswer(200, Self.budget)
        let cad = { (n: Int64) in Money(minorUnits: n, currency: "CAD", scale: 2) }
        let plan = BudgetPlanDraft(
            total: cad(1_000_000),
            lines: [
                BudgetLineDraft(
                    id: Self.other, name: nil, categoryIds: [Self.id], planned: cad(110_000),
                    carry: BudgetCarry(rollover: .both, cap: cad(5000))),
            ],
            filter: BudgetFilter(business: true), thresholds: [75])
        _ = try await Self.api(server).changePlan(Self.id, version: 3, applies: .fromNextPeriod, plan, key: "k1")
        let (asked, body) = try await Self.sent(server)
        #expect(asked.method == "POST")
        #expect(asked.path == "/v1/budgets/\(Self.id.uuidString.lowercased())/versions")
        #expect(asked.key == "k1")
        #expect(body["expected_version"] as? Int == 3)
        #expect(body["applies"] as? String == "from_next_period")
        let sent = try #require(body["plan"] as? [String: Any])
        #expect((sent["total"] as? [String: String])?["amount"] == "10000.00")
        #expect(sent["thresholds"] as? [Int] == [75])
        #expect((sent["filter"] as? [String: Any])?["business"] as? Bool == true)
        let line = try #require((sent["lines"] as? [[String: Any]])?.first)
        #expect(line["id"] as? String == Self.other.uuidString.lowercased())
        #expect((line["carry"] as? [String: Any])?["rollover"] as? String == "both")
    }

    @Test func aNewBudgetAndItsSettings() async throws {
        let created = OneAnswer(201, Self.budget)
        let plan = BudgetPlanDraft(total: Money(minorUnits: 100, currency: "CAD", scale: 2), lines: [])
        let start = try #require(Wire.day("2026-11-15"))
        _ = try await Self.api(created).create(
            NewBudget(name: "Pay", kind: .semimonthly, startOn: start, secondDay: 31, plan: plan), key: "k2")
        let (_, body) = try await Self.sent(created)
        #expect(body["period_type"] as? String == "semimonthly")
        #expect(body["start_on"] as? String == "2026-11-15")
        #expect(body["second_day"] as? Int == 31)

        let changed = OneAnswer(200, Self.budget)
        _ = try await Self.api(changed).update(Self.id, BudgetSettings(archived: true), key: "k3")
        let (asked, patch) = try await Self.sent(changed)
        #expect(asked.method == "PATCH")
        #expect(Set(patch.keys) == ["archived"])
    }

    @Test func whereATransactionCounts() async throws {
        let answer = #"""
            {"budgets": [
              {"budget_id": "00000000-0000-4000-8000-000000000001", "name": "Household",
               "counted": \#(Self.cad("186.42")), "line_id": null, "period_start": "2026-12-01", "choice": null,
               "count_on": null},
              {"budget_id": "00000000-0000-4000-8000-000000000002", "name": "Trip", "counted": null,
               "line_id": null, "period_start": null, "choice": "removed", "count_on": null}]}
            """#
        let found = try await Self.api(OneAnswer(200, answer)).countsIn(transaction: Self.id)
        #expect(found.map(\.choice) == [nil, .removed])
        #expect(found.map { $0.counted == nil } == [false, true])

        let server = OneAnswer(
            200, #"{"budget_id": "\#(Self.id)", "transaction_id": "\#(Self.other)", "choice": "added"}"#)
        let day = try #require(Wire.day("2026-11-20"))
        try await Self.api(server).pick(Self.id, transaction: Self.other, included: true, countOn: day, key: "k4")
        let (asked, body) = try await Self.sent(server)
        #expect(asked.method == "PUT")
        #expect(body["count_on"] as? String == "2026-11-20")
    }

    @Test func refusalsAreLedgerErrors() async throws {
        let stale = OneAnswer(409, #"{"code": "conflict", "message": "the plan changed"}"#)
        await #expect(throws: LedgerError.conflict(code: "conflict", message: "the plan changed")) {
            try await Self.api(stale).unpick(Self.id, transaction: Self.other, key: "k")
        }
        await #expect(throws: LedgerError.notFound) {
            try await Self.api(OneAnswer(404, "{}")).budget(Self.id, on: nil)
        }
    }
}
