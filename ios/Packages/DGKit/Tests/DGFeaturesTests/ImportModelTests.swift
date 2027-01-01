import DGModels
import Foundation
import Testing

@testable import DGFeatures

@MainActor
@Suite struct ImportModelTests {
    static let csv = StatementFile(data: Data("Date,Description,Amount\n".utf8), filename: "dec.csv", source: .upload)

    func makeModel(_ api: FakeImportAPI) -> ImportModel {
        ImportModel(api: api, pollInterval: .milliseconds(1), maxPolls: 5)
    }

    @Test func uploadWaitsForTheReadingThenShowsThePreview() async {
        let api = FakeImportAPI()
        await api.script(RiveraImports.ready, pollsUntilRead: 3)
        let model = makeModel(api)
        await model.start(Self.csv, account: RiveraImports.chequing.id)
        #expect(model.step == .preview(RiveraImports.ready))
        let uploads = await api.uploads
        #expect(uploads.count == 1)
        #expect(uploads.first?.1 == RiveraImports.chequing.id)
    }

    @Test func commitFinishes() async {
        let api = FakeImportAPI()
        let model = makeModel(api)
        await model.start(Self.csv)
        await model.commit()
        #expect(model.step == .done(RiveraImports.batch(.committed)))
        #expect(await api.commits == [false])
    }

    @Test func aFailedCheckNeedsForceAndSaysWhy() async {
        let api = FakeImportAPI()
        await api.script(RiveraImports.checkFailed)
        let model = makeModel(api)
        await model.start(Self.csv)
        await model.commit()
        #expect(model.message == ImportMessages.text(for: "checks_failed"))
        if case .preview = model.step {} else { Issue.record("still on the preview") }
        await model.commit(force: true)
        #expect(model.step == .done(RiveraImports.batch(.committed)))
        #expect(await api.commits == [false, true])
    }

    @Test func choosingATargetReReadsThePreview() async {
        let api = FakeImportAPI()
        await api.script(RiveraImports.needsAccount)
        let model = makeModel(api)
        await model.start(Self.csv)
        #expect(model.step == .preview(RiveraImports.needsAccount))
        await model.setTarget(.new, for: "0")
        let answers = await api.answers
        #expect(answers.first?.1 == ["0": .new])
        #expect(model.step == .preview(RiveraImports.ready))
    }

    @Test func aNewAccountTakesTheNameThatWasTyped() async {
        let api = FakeImportAPI()
        await api.script(RiveraImports.newAccount)
        let model = makeModel(api)
        await model.start(Self.csv)
        model.newNames["0"] = "  Joint chequing "
        await model.commit()
        #expect(await api.commitNames == [["0": "Joint chequing"]])
        model.reset()
        #expect(model.newNames.isEmpty)
    }

    @Test func blankNamesAndExistingAccountsSendNoName() async {
        let api = FakeImportAPI()
        await api.script(RiveraImports.newAccount)
        let model = makeModel(api)
        await model.start(Self.csv)
        model.newNames["0"] = "  "
        await model.commit()
        await api.script(RiveraImports.ready)  // goes to an existing account
        await model.start(Self.csv)
        model.newNames["0"] = "Left over"
        await model.commit()
        #expect(await api.commitNames == [[:], [:]])
    }

    @Test func aBankStatementAsksForNoInvestments() async {
        let api = FakeImportAPI()
        let model = makeModel(api)
        await model.start(Self.csv)
        await model.commit()
        #expect(model.investments == nil)
        #expect(await api.investmentReads == 0)
        #expect(await api.kept == [false])
    }

    @Test func holdingsAreKeptUnlessTurnedOff() async {
        let api = FakeImportAPI()
        await api.script(RiveraImports.investmentStatement)
        let model = makeModel(api)
        await model.start(Self.csv)
        #expect(model.investments == RiveraImports.investments)
        await model.commit()
        await model.start(Self.csv)
        model.keepHoldings = false
        await model.commit()
        await model.start(Self.csv)
        #expect(model.keepHoldings)  // each file is asked about afresh
        #expect(await api.kept == [true, false])
    }

    @Test func holdingsThatWereNeverShownAreNotKept() async {
        let api = FakeImportAPI()
        await api.script(RiveraImports.investmentStatement)
        await api.answerInvestments(nil)
        let model = makeModel(api)
        await model.start(Self.csv)
        #expect(model.step == .preview(RiveraImports.investmentStatement))
        await model.commit()
        #expect(await api.kept == [false])
    }

    @Test func aPurchasePaidFromOutsideSendsTheWholeChoice() async {
        let api = FakeImportAPI()
        await api.script(RiveraImports.investmentStatement)
        let model = makeModel(api)
        await model.start(Self.csv)
        model.keepHoldings = false
        await model.setPaidFromOutside(0, true)
        #expect(model.investments?.rows.first?.fromOutside == true)
        #expect(!model.keepHoldings)
        await model.setPaidFromOutside(1, true)
        await model.setPaidFromOutside(0, false)
        #expect(await api.outsideRows == [[0], [0, 1], [1]])
    }

    @Test func investmentWords() {
        #expect(InvestmentWords.units(RiveraImports.investments.positions[0]) == "MBF100 · 1200.5 units at 40.00")
        #expect(InvestmentWords.units(RiveraImports.investments.positions[1]) == nil)
        #expect(
            InvestmentWords.terms(RiveraImports.investments.gics[0])
                == "4.25% a year · matures Jun 15, 2027 · not redeemable")
        #expect(InvestmentWords.activity("something_new") == "Other")
    }

    @Test func claudeReadsOnlyAfterConsent() async {
        let api = FakeImportAPI()
        await api.script(RiveraImports.unknownPdf)
        let model = makeModel(api)
        await model.start(StatementFile(data: Data("%PDF-1.7".utf8), filename: "x.pdf", source: .shareSheet))
        #expect(await api.claudeRequests == 0)
        await model.readWithClaude()
        #expect(await api.claudeRequests == 1)
        guard case .preview(let read) = model.step else {
            Issue.record("no preview")
            return
        }
        #expect(read.reviewRequired)
    }

    @Test func refusesUnsupportedAndOversizeFilesBeforeUploading() async {
        let api = FakeImportAPI()
        let model = makeModel(api)
        await model.start(StatementFile(data: Data("x".utf8), filename: "notes.txt", source: .upload))
        if case .failed = model.step {} else { Issue.record("txt accepted") }
        let big = StatementFile(data: Data(count: StatementFile.maxBytes + 1), filename: "a.pdf", source: .upload)
        await model.start(big)
        #expect(model.step == .failed(ImportMessages.text(for: "too_large") ?? ""))
        #expect(await api.uploads.isEmpty)
    }

    @Test func aReadingThatNeverFinishesStopsAsking() async {
        let api = FakeImportAPI()
        await api.script(RiveraImports.ready, pollsUntilRead: 100)
        let model = makeModel(api)
        await model.start(Self.csv)
        if case .failed = model.step {} else { Issue.record("kept waiting") }
    }

    @Test func undoReloadsAndExplainsARefusal() async {
        let api = FakeImportAPI()
        let model = makeModel(api)
        await model.loadImports()
        #expect(model.imports.count == 3)
        #expect(await model.undo(model.imports[0]))
        await api.fail(with: .conflict(code: "annotated"))
        #expect(!(await model.undo(model.imports[0])))
        #expect(model.message == ImportMessages.text(for: "annotated"))
    }

    @Test func aDebtBalanceIsStoredNegative() async {
        let api = FakeImportAPI()
        let model = makeModel(api)
        let visa = RiveraConnectivity.accounts[3]
        let day = RiveraConnectivity.day("2026-12-15")
        #expect(await model.addBalance(account: visa, text: "$3,120.00", on: day))
        #expect(await model.addBalance(account: RiveraImports.chequing, text: "8420.5", on: day))
        let saved = await api.balances
        #expect(saved.map(\.1.decimalString) == ["-3120.00", "8420.50"])
        #expect(!(await model.addBalance(account: visa, text: "12.345", on: day)))
        #expect(model.message == "Enter an amount like 1234.50.")
    }

    @Test func amountsParseExactly() {
        #expect(ImportModel.parseAmount("1,234.50", currency: "CAD")?.minorUnits == 123_450)
        #expect(ImportModel.parseAmount("-20", currency: "CAD")?.minorUnits == -2000)
        #expect(ImportModel.parseAmount("1.5", currency: "JPY") == nil)
        #expect(ImportModel.parseAmount("", currency: "CAD") == nil)
    }

    @Test func targetsTravelAsTheServerSpellsThem() {
        let id = UUID(uuidString: "6F0F1B47-6B3B-4B25-9C3A-2E8D3D5A1C10")!
        #expect(ImportTarget.account(id).wire == "6f0f1b47-6b3b-4b25-9c3a-2e8d3d5a1c10")
        #expect(ImportTarget(wire: "new") == .new)
        #expect(ImportTarget(wire: "6f0f1b47-6b3b-4b25-9c3a-2e8d3d5a1c10") == .account(id))
        #expect(ImportTarget(wire: nil) == nil)
    }

    @Test func aPickedDayIsTheSameCalendarDay() {
        // 9 PM Dec 15 in Toronto is already Dec 16 in UTC; the balance is for Dec 15.
        let evening = ISO8601DateFormatter().date(from: "2026-12-16T02:00:00Z")!
        let day = UpdateBalanceView.calendarDay(evening, in: TimeZone(identifier: "America/Toronto")!)
        #expect(day == RiveraConnectivity.day("2026-12-15"))
    }
}
