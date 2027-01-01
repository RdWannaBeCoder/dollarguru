import DGModels
import DGStore
import Foundation
import Testing

@testable import DGFeatures

@MainActor
@Suite struct LedgerModelTests {
    let api = FakeLedgerAPI()
    let store: CacheStore
    let ledger: LedgerModel

    init() throws {
        store = try CacheStore.inMemory()
        ledger = LedgerModel(api: api, store: store)
    }

    // MARK: lists, online and offline

    @Test func theListOpensOfflineAndSearchesWhatWasSaved() async {
        await ledger.load(LedgerQuery())
        await ledger.reloadCategories()
        await ledger.review.reload()

        await api.set(failWith: .unreachable)
        let offline = LedgerModel(api: api, store: store)
        offline.loadSaved()
        #expect(offline.transactions.count == 6)
        #expect(offline.categories.count == RiveraLedger.categories.count)
        #expect(offline.review.cards.count == 3)
        await offline.reload()
        #expect(offline.desk.isOffline)
        #expect(offline.transactions.count == 6)

        func found(_ text: String) async -> [UUID] {
            await offline.load(LedgerQuery(text: text))
            return offline.transactions.map(\.id)
        }
        #expect(await found("lakeview shared") == [RiveraLedger.lakeview.id])
        #expect(await found("parents") == [RiveraLedger.bistro.id])
        #expect(await found("54.00") == [RiveraLedger.fithub.id])
        #expect(await found("nothing like it") == [])
        #expect(offline.nextCursor == nil)
    }

    @Test func moreRowsAreAddedOnce() async {
        await ledger.load(LedgerQuery())
        #expect(ledger.nextCursor == "older")
        await ledger.loadMore()  // the page repeats Cedar Bistro
        #expect(ledger.transactions.count == 6)
        #expect(ledger.nextCursor == nil)
        await api.forget()
        await ledger.loadMore()
        #expect(await api.calls.isEmpty)
    }

    @Test func signedOutEndsTheSession() async {
        var signedOut = false
        ledger.desk.onSignedOut = { signedOut = true }
        await api.set(failWith: .signedOut)
        await ledger.load(LedgerQuery())
        #expect(signedOut)
    }

    @Test func anUnopenedTransactionShowsItsRowOffline() async {
        await ledger.load(LedgerQuery())
        let saved = ledger.savedDetail(RiveraLedger.fithub.id)
        #expect(saved?.transaction == RiveraLedger.fithub)
        #expect(saved?.why == "")
        #expect(ledger.savedDetail(UUID()) == nil)
    }

    // MARK: edits

    @Test func anEditCarriesTheVersionAndUpdatesTheList() async {
        await ledger.load(LedgerQuery())
        let outcome = await ledger.edit(RiveraLedger.lakeview, LedgerChange(note: "Party"))
        guard case .saved(let fresh) = outcome else {
            Issue.record("not saved: \(outcome)")
            return
        }
        #expect(fresh.transaction.note == "Party")
        #expect(await api.versions == [2])
        #expect(ledger.transactions[1].note == "Party")
        #expect(ledger.savedDetail(RiveraLedger.lakeview.id) == fresh)
    }

    @Test func aChangeMadeMeanwhileIsShownNotOverwritten() async {
        await api.set(editErrors: [.conflict(code: "version_conflict", message: "changed")])
        let outcome = await ledger.edit(RiveraLedger.lakeview, LedgerChange(excluded: true))
        guard case .changedMeanwhile(let latest, let reason) = outcome else {
            Issue.record("not a conflict: \(outcome)")
            return
        }
        #expect(latest?.transaction.version == 2)
        #expect(reason.contains("in the meantime"))
        #expect(await api.changes.isEmpty)
    }

    @Test func refusalsReadAsSentences() async {
        await api.set(editErrors: [.invalid(message: "a split cannot be zero"), .forbidden, .unreachable])
        let said = [
            "A split cannot be zero.", "Only adults in the household can do that.",
            "Can't reach DollarGuru. Changes need a connection.",
        ]
        for reason in said {
            #expect(await ledger.edit(RiveraLedger.lakeview, LedgerChange(excluded: true)) == .failed(reason))
        }
    }

    @Test func followUpAppliesToSimilarAndMakesARule() async {
        let groceries = RiveraLedger.groceries.id
        #expect(await ledger.followUp(RiveraLedger.lakeview, category: groceries, similar: false, always: false) == nil)
        #expect(await !api.calls.contains { $0.hasPrefix("similar") || $0.hasPrefix("decide") })

        #expect(await ledger.followUp(RiveraLedger.lakeview, category: groceries, similar: true, always: true) == nil)
        #expect(await api.calls.contains("similar sys:fixture_lakeview_grocer"))
        #expect(await api.calls.contains("decide 1 true"))
        #expect(ledger.desk.notice == LedgerNotice(text: "Changed 12 transactions.", editId: RiveraLedger.id(950)))
    }

    @Test func undoSaysWhatItSkipped() async {
        await ledger.undo(RiveraLedger.id(950))
        #expect(ledger.desk.notice?.text == "Undone, except 1 transaction changed again since.")
        #expect(await api.calls.contains("activity"))
    }

    @Test func aTransferIsLinkedFromEitherSide() async {
        let partners = await ledger.partners(for: RiveraLedger.transferOut, matching: "")
        #expect(partners.count == 1)  // the one that is already linked is left out
        #expect(await api.calls.last == "search all '' -600.00 ")
        #expect(await ledger.link(RiveraLedger.transferOut, with: RiveraLedger.transferIn) == nil)
        #expect(await ledger.link(RiveraLedger.transferIn, with: RiveraLedger.transferOut) == nil)
        #expect(await api.calls.filter { $0.hasPrefix("link") } == ["link true", "link true"])
    }

    // MARK: entries typed by hand

    func typed(_ note: String = "", category: UUID? = nil) -> NewTransaction {
        NewTransaction(
            account: RiveraConnectivity.accounts[0], day: RiveraLedger.day(11), amount: RiveraLedger.cad("-12.00"),
            merchant: " Farm stand ", categoryId: category, note: note)
    }

    @Test func aRetryAfterATimeoutAddsItOnce() async {
        await api.set(failWith: .unreachable)
        #expect(await ledger.add(typed()) != nil)
        await api.set(failWith: nil)
        #expect(await ledger.add(typed()) == nil)
        #expect(await ledger.add(typed()) == nil)  // typed again on purpose: a second one
        let keys = await api.keys
        #expect(keys.count == 3)
        #expect(keys[0] == keys[1])
        #expect(keys[1] != keys[2])
        #expect(await api.calls.contains("add Farm stand -12.00"))
        #expect(await !api.calls.contains("edit"))  // nothing to add to it
    }

    @Test func detailsFollowEvenWhenTheServerSortsItFirst() async {
        await api.set(editErrors: [.conflict(code: "version_conflict", message: "changed")])
        #expect(await ledger.add(typed("Tomatoes", category: RiveraLedger.groceries.id)) == nil)
        #expect(await api.versions == [2, 3])
        #expect(await api.changes == [LedgerChange(categoryId: RiveraLedger.groceries.id, note: "Tomatoes")])
        #expect(ledger.desk.notice?.text == "Added Farm stand.")
    }

    @Test func aFailedSecondStepIsToldButTheEntryIsIn() async {
        await api.set(editErrors: [.invalid(message: "this category is hidden")])
        #expect(await ledger.add(typed(category: RiveraLedger.oldHobby.id)) == nil)
        #expect(ledger.desk.notice?.text == "Added Farm stand, but not its details: This category is hidden.")
    }

    // MARK: review

    @Test func acceptingACardSendsExactlyItsRowsAndOffersUndo() async {
        let review = ledger.review
        await review.reload()
        await review.decide(RiveraLedger.suggestion, category: RiveraLedger.fitness.id, always: true)
        #expect(await api.calls.contains("decide 2 true"))
        #expect(review.cards.map(\.kind) == [.transfer, .uncategorized])
        #expect(
            ledger.desk.notice
                == LedgerNotice(text: "Sorted FitHub Gym, 2 transactions.", editId: RiveraLedger.id(954)))
    }

    @Test func laterPutsACardAtTheEndAndItStaysThere() async {
        let review = ledger.review
        await review.reload()
        review.later(RiveraLedger.maybeTransfer)
        #expect(review.cards.map(\.kind) == [.suggestion, .uncategorized, .transfer])
        await review.reload()
        #expect(review.cards.last?.kind == .transfer)
        await review.confirm(RiveraLedger.maybeTransfer.candidates[0], on: RiveraLedger.maybeTransfer)
        #expect(review.cards.map(\.kind) == [.suggestion, .uncategorized])
    }

    @Test func aFailedDecisionKeepsTheCard() async {
        let review = ledger.review
        await review.reload()
        await api.set(failWith: .unreachable)
        await review.decide(RiveraLedger.suggestion, category: RiveraLedger.fitness.id, always: false)
        #expect(review.cards.count == 3)
        #expect(review.problem == "Can't reach DollarGuru. Changes need a connection.")
        #expect(ledger.desk.notice == nil)
    }

    // MARK: settings

    @Test func rulesKeepTheServersOrderWhenAMoveIsRefused() async {
        let rules = ledger.rules
        await rules.reload()
        #expect(rules.proposals == [RiveraLedger.gymRule])
        #expect(rules.ordered == [RiveraLedger.lunchRule, RiveraLedger.potteryRule])
        await rules.reorder([RiveraLedger.potteryRule.id, RiveraLedger.lunchRule.id])
        #expect(rules.ordered == [RiveraLedger.lunchRule, RiveraLedger.potteryRule])  // what the server said
        await rules.set(RiveraLedger.gymRule, .active)
        #expect(await api.calls.contains("setRule active"))
    }

    @Test func theClaudeSwitchFollowsTheServer() async {
        let claude = ledger.claude
        await claude.reload()
        await api.set(failWith: .forbidden)
        await claude.setAgreed(false)
        #expect(claude.state?.agreed == true)
        #expect(claude.problem != nil)
    }

    @Test func signingOutForgetsEverything() async {
        await ledger.load(LedgerQuery())
        await ledger.review.reload()
        await ledger.rules.reload()
        ledger.clear()
        #expect(ledger.transactions.isEmpty)
        #expect(ledger.review.cards.isEmpty)
        #expect(ledger.rules.rules.isEmpty)
    }
}

@Suite struct LedgerFormTests {
    let total = RiveraLedger.cad("-92.30")

    @Test func splitsSaveOnlyWhenEverythingIsGivenOut() {
        var form = SplitForm(total: total, splits: [], first: RiveraLedger.dining.id)
        #expect(form.rows.map(\.amount) == ["92.30", ""])
        #expect(form.drafts == nil)  // the second part has no category
        form.rows[0].amount = "80"
        #expect(form.remaining == RiveraLedger.cad("-12.30"))
        form.rows[1].categoryId = RiveraLedger.groceries.id
        form.fill(form.rows[1].id)
        #expect(form.rows[1].amount == "12.30")
        #expect(
            form.drafts == [
                SplitDraft(categoryId: RiveraLedger.dining.id, amount: RiveraLedger.cad("-80.00")),
                SplitDraft(categoryId: RiveraLedger.groceries.id, amount: RiveraLedger.cad("-12.30")),
            ])
        form.rows[1].amount = "12.x"
        #expect(form.remaining == nil)
        form.rows[1].amount = "0"
        form.rows[0].amount = "92.30"
        #expect(form.drafts == nil)  // a part of zero
    }

    @Test func aDiscountIsAPartTheOtherWay() {
        let parts = [
            SplitDraft(categoryId: RiveraLedger.dining.id, amount: RiveraLedger.cad("-100.00")),
            SplitDraft(categoryId: RiveraLedger.groceries.id, amount: RiveraLedger.cad("7.70"), memo: "Coupon"),
        ]
        let form = SplitForm(total: total, splits: parts)
        #expect(form.rows.map(\.amount) == ["100.00", "-7.70"])
        #expect(form.drafts == parts)
    }

    @Test func hugeAmountsDontOverflow() {
        var form = SplitForm(total: total, splits: [], first: RiveraLedger.dining.id)
        form.rows[0].amount = "92233720368547758.07"
        form.rows[1].amount = "92233720368547758.07"
        #expect(form.remaining == nil)
    }

    @Test func aRuleKeepsWhatTheEditorCantShow() {
        var form = RuleForm(RiveraLedger.gymRule)
        form.name = " Gym "
        form.maxSize = "$60"
        let draft = form.draft
        #expect(draft?.name == "Gym")
        #expect(draft?.conditions.merchantKey == "sys:fixture_fithub")
        #expect(draft?.conditions.lastDayOfMonth == 15)
        #expect(draft?.conditions.maxSize == "60")
        #expect(draft?.actions.business == true)
    }

    @Test func aRuleNeedsAWhenAndAThen() {
        var form = RuleForm()
        #expect(form.draft == nil)
        form.words = "CAFETERIA"
        #expect(form.draft == nil)
        form.tags = "school, lunch,school"
        #expect(form.draft?.actions.tags == ["school", "lunch"])
        for unreadable in ["12.", "-5", "1.2.3", "abc", "1.23456"] {
            form.minSize = unreadable
            #expect(form.draft == nil, "\(unreadable)")
        }
    }

    @Test func aTypedEntryTakesItsSignAndCurrencyFromTheForm() {
        let accounts = RiveraConnectivity.accounts
        var form = NewTransactionForm(accountId: accounts[0].id, day: RiveraLedger.day(11))
        form.amount = "1,234.5"
        #expect(form.signedAmount(in: accounts) == RiveraLedger.cad("-1234.50"))
        #expect(form.transaction(in: accounts) == nil)  // no shop yet
        form.merchant = "Farm stand"
        form.isOut = false
        #expect(form.transaction(in: accounts)?.amount == RiveraLedger.cad("1234.50"))
        for unreadable in ["0", "-3", "1.234", ""] {
            form.amount = unreadable
            #expect(form.signedAmount(in: accounts) == nil, "\(unreadable)")
        }
    }

    @Test func categoriesAreGroupedAndSearchable() {
        let groups = CategoryGroup.all(RiveraLedger.categories)
        #expect(groups.map(\.parent.name) == ["Income", "Food", "Health", "Transfers"])
        #expect(groups[1].members.map(\.name) == ["Food", "Groceries", "Dining out", "School lunches"])
        #expect(groups[2].members.map(\.name) == ["Health", "Health & Fitness"])  // Pottery is hidden
        #expect(CategoryGroup.all(RiveraLedger.categories, matching: "lunch").map(\.members.count) == [1])
        #expect(CategoryGroup.all(RiveraLedger.categories, matching: "zz").isEmpty)
    }
}
