import DGModels
import Foundation

/// A Northbank chequing statement for December 2026 as the server previews it (the same Rivera
/// month as the backend's synthetic statements: opening $5,000.00, closing $3,404.64). Fictional
/// data only.
enum RiveraImports {
    typealias Riv = RiveraConnectivity

    static let batchId = Riv.id(601)
    static let chequing = Riv.accounts[0]  // Northbank Chequing

    static func batch(
        _ status: ImportStatus, needs: ImportNeed? = nil, checksOk: Bool? = true, errorCode: String? = nil,
        format: String = "csv"
    ) -> ImportBatch {
        ImportBatch(
            id: batchId, status: status, needs: needs, format: format, documentId: Riv.id(602),
            periodFrom: Riv.day("2026-12-01"), periodTo: Riv.day("2026-12-31"),
            counts: ["rows": 6, "accounts": 1], checksOk: checksOk, errorCode: errorCode,
            createdAt: Riv.at("2026-12-20T15:02:00Z"),
            committedAt: status == .committed ? Riv.at("2026-12-20T15:03:00Z") : nil)
    }

    static let rows: [ImportRow] = [
        ImportRow(index: 0, account: "0", postedOn: Riv.day("2026-12-01"), amount: Riv.cad("-1850.00"),
                  description: "NORTHBANK MORTGAGE PMT", balanceAfter: Riv.cad("3150.00")),
        ImportRow(index: 1, account: "0", postedOn: Riv.day("2026-12-03"), amount: Riv.cad("-4.50"),
                  description: "TIM HORTONS #1234", balanceAfter: Riv.cad("3145.50")),
        ImportRow(index: 2, account: "0", postedOn: Riv.day("2026-12-03"), amount: Riv.cad("-4.50"),
                  description: "TIM HORTONS #1234", balanceAfter: Riv.cad("3141.00")),
        ImportRow(index: 3, account: "0", postedOn: Riv.day("2026-12-04"), amount: Riv.cad("3200.00"),
                  description: "PAYROLL RIVERA ALEX", balanceAfter: Riv.cad("6341.00")),
        ImportRow(index: 4, account: "0", postedOn: Riv.day("2026-12-09"), amount: Riv.cad("-1701.80"),
                  description: "MAPLECARD PAYMENT", balanceAfter: Riv.cad("4639.20")),
        ImportRow(index: 5, account: "0", postedOn: Riv.day("2026-12-15"), amount: Riv.cad("-1234.56"),
                  description: "LOBLAWS 1234 OTTAWA", balanceAfter: Riv.cad("3404.64")),
    ]

    static func account(target: ImportTarget?, checksOk: Bool? = true, failed: [String] = []) -> ImportAccountPreview {
        ImportAccountPreview(
            key: "0", name: "Northbank Chequing", kind: "depository", currency: "CAD", mask: "8901",
            target: target, opening: Riv.cad("5000.00"), closing: Riv.cad("3404.64"),
            closingOn: Riv.day("2026-12-31"), checksOk: checksOk, failedChecks: failed)
    }

    /// Matched to the existing account, every check passed: ready to import.
    static let ready = ImportPreview(
        batch: batch(.ready), accounts: [account(target: .account(chequing.id))], rows: rows, rowsTotal: 6)

    /// A first import: the person picks where the account goes.
    static let needsAccount = ImportPreview(
        batch: batch(.needsInput, needs: .accounts), accounts: [account(target: nil)], rows: rows, rowsTotal: 6)

    /// The person chose a new account for it.
    static let newAccount = ImportPreview(
        batch: batch(.ready), accounts: [account(target: .new)], rows: rows, rowsTotal: 6)

    /// The running balance breaks on one row: shown, flagged, importable only after confirming.
    static let checkFailed: ImportPreview = {
        var flagged = rows
        flagged[4].balanceAfter = Riv.cad("4693.20")
        flagged[4].flagged = true
        return ImportPreview(
            batch: batch(.ready, checksOk: false),
            accounts: [account(target: .account(chequing.id), checksOk: false, failed: ["running_balance"])],
            rows: flagged, rowsTotal: 6)
    }()

    static let unknownPdf = ImportPreview(
        batch: ImportBatch(
            id: batchId, status: .needsInput, needs: .unknownPdf, format: "pdf",
            createdAt: Riv.at("2026-12-20T15:02:00Z")),
        accounts: [], rows: [], rowsTotal: 0)

    static let dateFormat = ImportPreview(
        batch: ImportBatch(
            id: batchId, status: .needsInput, needs: .dateFormat, format: "csv", counts: ["rows": 6],
            createdAt: Riv.at("2026-12-20T15:02:00Z")),
        accounts: [], rows: [], rowsTotal: 0, dateFormatChoices: ["DD/MM/YYYY", "MM/DD/YYYY"])

    static let history: [ImportBatch] = [
        batch(.committed),
        ImportBatch(
            id: Riv.id(603), status: .undone, format: "ofx", periodFrom: Riv.day("2026-11-01"),
            periodTo: Riv.day("2026-11-30"), counts: ["rows": 41], checksOk: true,
            createdAt: Riv.at("2026-12-19T21:40:00Z"), committedAt: Riv.at("2026-12-19T21:41:00Z"),
            undoneAt: Riv.at("2026-12-19T21:45:00Z")),
        ImportBatch(
            id: Riv.id(604), status: .failed, format: "pdf", errorCode: "duplicate_file",
            createdAt: Riv.at("2026-12-18T12:10:00Z")),
    ]
}

/// A scripted import server: uploads read after `pollsUntilRead` previews.
actor FakeImportAPI: ImportAPI {
    var previewAfterRead: ImportPreview = RiveraImports.ready
    var pollsUntilRead = 1
    var failWith: ImportError?
    private(set) var uploads: [(StatementFile, UUID?, String)] = []
    private(set) var answers: [(String?, [String: ImportTarget]?)] = []
    private(set) var commits: [Bool] = []
    private(set) var commitNames: [[String: String]] = []
    private(set) var balances: [(UUID, Money, Date)] = []
    private(set) var claudeRequests = 0
    private var polls = 0

    func script(_ preview: ImportPreview, pollsUntilRead: Int = 1, failWith: ImportError? = nil) {
        previewAfterRead = preview
        self.pollsUntilRead = pollsUntilRead
        self.failWith = failWith
        polls = 0
    }

    func fail(with error: ImportError?) { failWith = error }

    func upload(_ file: StatementFile, account: UUID?, idempotencyKey: String) async throws -> UUID {
        if let failWith { throw failWith }
        uploads.append((file, account, idempotencyKey))
        return RiveraImports.batchId
    }

    func imports() async throws -> [ImportBatch] {
        if let failWith { throw failWith }
        return RiveraImports.history
    }

    func preview(_ id: UUID) async throws -> ImportPreview {
        polls += 1
        if polls < pollsUntilRead {
            var reading = previewAfterRead
            reading.batch.status = .parsing
            return reading
        }
        return previewAfterRead
    }

    func answer(
        _ id: UUID, dateFormat: String?, targets: [String: ImportTarget]?, idempotencyKey: String
    ) async throws -> ImportBatch {
        if let failWith { throw failWith }
        answers.append((dateFormat, targets))
        previewAfterRead = RiveraImports.ready
        polls = 0
        return RiveraImports.ready.batch
    }

    func commit(
        _ id: UUID, force: Bool, names: [String: String], idempotencyKey: String
    ) async throws -> ImportBatch {
        commits.append(force)
        commitNames.append(names)
        if let failWith { throw failWith }
        if previewAfterRead.checksFailed && !force { throw ImportError.conflict(code: "checks_failed") }
        return RiveraImports.batch(.committed)
    }

    func undo(_ id: UUID, idempotencyKey: String) async throws -> ImportBatch {
        if let failWith { throw failWith }
        return RiveraImports.batch(.undone)
    }

    func discard(_ id: UUID, idempotencyKey: String) async throws -> ImportBatch {
        RiveraImports.batch(.discarded)
    }

    func readWithClaude(_ id: UUID, idempotencyKey: String) async throws -> ImportBatch {
        if let failWith { throw failWith }
        claudeRequests += 1
        var read = RiveraImports.ready
        read.reviewRequired = true
        previewAfterRead = read
        polls = 0
        return read.batch
    }

    func addBalance(account: UUID, amount: Money, on day: Date, idempotencyKey: String) async throws {
        if let failWith { throw failWith }
        balances.append((account, amount, day))
    }
}
