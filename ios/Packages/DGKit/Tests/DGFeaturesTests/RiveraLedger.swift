import DGModels
import Foundation

/// Rivera transactions, review cards and rules at 2026-12-12 (seed/rivera_household.yaml).
/// Fictional data only.
enum RiveraLedger {
    static func id(_ n: Int) -> UUID { RiveraConnectivity.id(n) }
    static func cad(_ amount: String) -> Money { RiveraConnectivity.cad(amount) }
    static func day(_ n: Int) -> Date { RiveraConnectivity.day(String(format: "2026-12-%02d", n)) }

    static let chequing = id(1), hisa = id(2), lakeshore = id(3), visa = id(4)
    static let accountNames = Dictionary(
        uniqueKeysWithValues: RiveraConnectivity.accounts.map { ($0.id, $0.displayName) })

    // MARK: categories

    static func parent(_ n: Int, _ key: String, _ name: String, _ group: String) -> LedgerCategory {
        LedgerCategory(id: id(n), key: key, name: name, group: group)
    }

    static func child(_ n: Int, _ key: String, _ name: String, of parent: LedgerCategory) -> LedgerCategory {
        LedgerCategory(id: id(n), key: key, name: name, group: parent.group, parentId: parent.id)
    }

    static let income = parent(600, "income", "Income", "income")
    static let food = parent(610, "food", "Food", "essential")
    static let health = parent(620, "health", "Health", "essential")
    static let transfers = parent(630, "transfers", "Transfers", "transfer")
    static let salary = child(601, "salary", "Salary", of: income)
    static let groceries = child(611, "groceries", "Groceries", of: food)
    static let dining = child(612, "dining", "Dining out", of: food)
    static let fitness = child(621, "health_fitness", "Health & Fitness", of: health)
    static let transfer = child(631, "transfer", "Transfer between accounts", of: transfers)
    static let uncategorized = parent(640, "uncategorized", "Uncategorized", "discretionary")
    static let lunches = LedgerCategory(
        id: id(650), key: nil, name: "School lunches", group: "essential", parentId: food.id, system: false)
    static let oldHobby = LedgerCategory(
        id: id(651), key: nil, name: "Pottery", group: "essential", parentId: health.id, system: false, hidden: true)

    static let categories = [
        income, salary, food, groceries, dining, lunches, health, fitness, oldHobby, transfers, transfer,
        uncategorized,
    ]

    static func ref(_ c: LedgerCategory) -> CategoryRef {
        CategoryRef(id: c.id, key: c.key, name: c.name, group: c.group)
    }

    // MARK: transactions

    static let payqx = LedgerTransaction(
        id: id(700), accountId: visa, postedOn: nil, authorizedAt: RiveraConnectivity.at("2026-12-12T08:12:00Z"),
        amount: cad("-1.00"), description: "PAYQX*7781 ONLINE", category: ref(uncategorized), step: LedgerStep.none,
        needsReview: true)
    static let lakeview = LedgerTransaction(
        id: id(701), accountId: visa, postedOn: day(11), amount: cad("-186.42"),
        description: "LAKEVIEW GROCER #112 OTTAWA", merchantKey: "sys:fixture_lakeview_grocer",
        merchantName: "Lakeview Grocer", version: 2, category: ref(groceries), step: .merchant, tags: ["shared"])
    static let fithub = LedgerTransaction(
        id: id(702), accountId: visa, postedOn: day(10), amount: cad("-54.00"), description: "FITHUB*MEMBERSHIP",
        merchantKey: "sys:fixture_fithub", merchantName: "FitHub Gym", category: ref(uncategorized),
        step: LedgerStep.none, needsReview: true)
    static let transferOut = LedgerTransaction(
        id: id(703), accountId: lakeshore, postedOn: day(10), amount: cad("-600.00"),
        description: "E-TRANSFER TO NORTHBANK", category: ref(transfer), step: .transfer, transferId: id(900))
    static let transferIn = LedgerTransaction(
        id: id(704), accountId: chequing, postedOn: day(10), amount: cad("600.00"),
        description: "E-TRANSFER FROM SAM", category: ref(transfer), step: .transfer, transferId: id(900))
    static let bistro = LedgerTransaction(
        id: id(705), accountId: visa, postedOn: day(9), amount: cad("-92.30"), description: "CEDAR BISTRO OTTAWA",
        merchantKey: "sys:fixture_cedar_bistro", merchantName: "Cedar Bistro", version: 3, category: ref(dining),
        splitCount: 2, step: .person, tags: ["shared"], note: "Dinner with Sam's parents")

    static let page = LedgerPage(
        transactions: [payqx, lakeview, fithub, transferOut, transferIn, bistro], nextCursor: "older")

    static let lakeviewDetail = LedgerDetail(
        transaction: lakeview, why: "Lakeview Grocer is usually Groceries.",
        splits: [LedgerSplit(category: ref(groceries), amount: cad("-186.42"))], similarCount: 12)
    static let bistroDetail = LedgerDetail(
        transaction: bistro, why: "Alex chose this.",
        splits: [
            LedgerSplit(category: ref(dining), amount: cad("-80.00"), memo: "Dinner"),
            LedgerSplit(category: ref(groceries), amount: cad("-12.30"), memo: "Bread to take home"),
        ])
    static let transferDetail = LedgerDetail(
        transaction: transferOut, why: "It is one side of a transfer between your accounts.",
        splits: [LedgerSplit(category: ref(transfer), amount: cad("-600.00"))],
        transfers: [TransferSide(id: id(900), linked: true, other: transferIn)])

    static let history = [
        LedgerVersion(
            id: 3, at: RiveraConnectivity.at("2026-12-10T01:20:00Z"), by: "Alex Rivera", why: "Alex chose this.",
            categories: [ref(dining), ref(groceries)], tags: ["shared"], note: "Dinner with Sam's parents"),
        LedgerVersion(
            id: 2, at: RiveraConnectivity.at("2026-12-10T01:18:00Z"), by: "Alex Rivera", why: "Alex chose this.",
            categories: [ref(dining)], tags: ["shared"]),
        LedgerVersion(
            id: 1, at: RiveraConnectivity.at("2026-12-09T23:41:00Z"), by: nil,
            why: "Cedar Bistro is usually Dining out.", categories: [ref(dining)]),
    ]

    // MARK: review

    static func sample(_ t: LedgerTransaction) -> ReviewTransaction {
        ReviewTransaction(
            id: t.id, accountId: t.accountId, day: t.postedOn, amount: t.amount, description: t.description)
    }

    static let maybeTransfer = ReviewCard(
        kind: .transfer, title: "E-TRANSFER TO NORTHBANK", merchantKey: nil, direction: .outgoing, count: 1,
        total: cad("-600.00"), categoryId: nil, transactionIds: [transferOut.id], samples: [sample(transferOut)],
        candidates: [ReviewCandidate(id: id(900), other: sample(transferIn))])
    static let suggestion = ReviewCard(
        kind: .suggestion, title: "FitHub Gym", merchantKey: "sys:fixture_fithub", direction: .outgoing, count: 2,
        total: cad("-108.00"), categoryId: fitness.id, transactionIds: [fithub.id, id(712)],
        samples: [
            sample(fithub),
            ReviewTransaction(
                id: id(712), accountId: visa, day: RiveraConnectivity.day("2026-11-10"), amount: cad("-54.00"),
                description: "FITHUB*MEMBERSHIP"),
        ])
    static let unknown = ReviewCard(
        kind: .uncategorized, title: "PAYQX*7781 ONLINE", merchantKey: nil, direction: .outgoing, count: 1,
        total: cad("-1.00"), categoryId: nil, transactionIds: [payqx.id], samples: [sample(payqx)])
    static let queue = ReviewQueue(cards: [maybeTransfer, suggestion, unknown], transactionCount: 5)

    // MARK: rules, activity, Claude

    static let gymRule = LedgerRule(
        id: id(800), name: nil, summary: "If the merchant is FitHub Gym, set the category to Health & Fitness",
        conditions: RuleConditions(merchantKey: "sys:fixture_fithub", firstDayOfMonth: 1, lastDayOfMonth: 15),
        actions: RuleActions(categoryId: fitness.id, business: true), status: .proposed)
    static let lunchRule = LedgerRule(
        id: id(801), name: "Lunches", summary: "If the description contains CAFETERIA, set School lunches",
        conditions: RuleConditions(words: .init(match: .contains, value: "CAFETERIA"), maxSize: "20.00"),
        actions: RuleActions(categoryId: lunches.id), hits: 14)
    static let potteryRule = LedgerRule(
        id: id(802), name: nil, summary: "If the description contains KILN, set Pottery",
        conditions: RuleConditions(words: .init(match: .contains, value: "KILN")),
        actions: RuleActions(categoryId: oldHobby.id), usable: false)
    static let rules = [gymRule, lunchRule, potteryRule]
    static let preview = RulePreview(
        matches: 2, changes: 1, decidedByYou: 1,
        samples: [.init(transaction: sample(fithub), changes: true)])

    static let activity = ActivityPage(
        entries: [
            ActivityEntry(
                id: id(850), by: "Alex Rivera", action: "bulk_categorize", transactions: 12,
                at: RiveraConnectivity.at("2026-12-12T14:05:00Z"), canUndo: true),
            ActivityEntry(
                id: id(851), by: "Sam Rivera", action: "confirm_transfer", transactions: 2,
                at: RiveraConnectivity.at("2026-12-11T18:30:00Z"), undone: true),
            ActivityEntry(
                id: id(852), by: "Alex Rivera", action: "create_rule", transactions: 0,
                at: RiveraConnectivity.at("2026-12-10T01:25:00Z")),
        ], next: nil)

    static let claude = ClaudeSuggestions(
        agreed: true, everyoneAgreed: false,
        members: [
            .init(id: id(860), name: "Alex Rivera", agreed: true),
            .init(id: id(861), name: "Sam Rivera", agreed: false),
        ],
        excludedAccounts: [lakeshore])
}
