import Foundation

// Statement imports (spec M1.2 §7). The server reads the file, runs the statement checks and
// proposes where each account goes; the app shows that preview and sends the person's answers.
// The app never parses a statement or adds up amounts itself.

public enum ImportStatus: String, Sendable, Codable, Hashable {
    case parsing, needsInput = "needs_input", extracting, ready, committed, discarded, failed, undone

    /// The server is still reading the file (or Claude is): ask again shortly.
    public var isWorking: Bool { self == .parsing || self == .extracting }
}

/// What a `needs_input` import is waiting for.
public enum ImportNeed: String, Sendable, Codable, Hashable {
    case dateFormat = "date_format"
    /// A CSV layout no profile knows: the column mapper is in the console (spec §7).
    case mapping
    /// A PDF no template recognises: Claude may read it, with consent for this file.
    case unknownPdf = "unknown_pdf"
    /// Which ledger account each account in the file goes to.
    case accounts
}

public struct ImportBatch: Sendable, Codable, Hashable, Identifiable {
    public var id: UUID
    public var status: ImportStatus
    public var needs: ImportNeed?
    public var format: String
    public var documentId: UUID?
    public var periodFrom: Date?  // calendar days (midnight UTC)
    public var periodTo: Date?
    public var counts: [String: Int]
    public var checksOk: Bool?
    /// A plain code ("duplicate_file", "cap_reached"); `ImportMessages` turns it into words.
    public var errorCode: String?
    public var createdAt: Date
    public var committedAt: Date?
    public var undoneAt: Date?

    public init(
        id: UUID, status: ImportStatus, needs: ImportNeed? = nil, format: String, documentId: UUID? = nil,
        periodFrom: Date? = nil, periodTo: Date? = nil, counts: [String: Int] = [:], checksOk: Bool? = nil,
        errorCode: String? = nil, createdAt: Date, committedAt: Date? = nil, undoneAt: Date? = nil
    ) {
        self.id = id
        self.status = status
        self.needs = needs
        self.format = format
        self.documentId = documentId
        self.periodFrom = periodFrom
        self.periodTo = periodTo
        self.counts = counts
        self.checksOk = checksOk
        self.errorCode = errorCode
        self.createdAt = createdAt
        self.committedAt = committedAt
        self.undoneAt = undoneAt
    }

    /// Rows read from the file. Rows already in DollarGuru are skipped at commit, so importing an
    /// overlapping export adds only the new ones.
    public var rowCount: Int { counts["rows"] ?? 0 }
}

/// Where an account found in the file goes.
public enum ImportTarget: Sendable, Codable, Hashable {
    case account(UUID)
    case new

    public init?(wire: String?) {
        guard let wire else { return nil }
        if wire == "new" {
            self = .new
        } else if let id = UUID(uuidString: wire) {
            self = .account(id)
        } else {
            return nil
        }
    }

    public var wire: String {
        switch self {
        case .new: "new"
        case .account(let id): id.uuidString.lowercased()
        }
    }
}

public struct ImportAccountPreview: Sendable, Codable, Hashable, Identifiable {
    public var key: String
    public var name: String?
    public var kind: String?
    public var currency: String
    /// The last digits the file shows; the full number never leaves the server.
    public var mask: String?
    public var target: ImportTarget?
    public var opening: Money?
    public var closing: Money?
    public var closingOn: Date?
    public var checksOk: Bool?
    /// Names of the statement checks that failed ("reconciliation", "running_balance", ...).
    public var failedChecks: [String]

    public var id: String { key }

    public init(
        key: String, name: String?, kind: String?, currency: String, mask: String? = nil,
        target: ImportTarget? = nil, opening: Money? = nil, closing: Money? = nil, closingOn: Date? = nil,
        checksOk: Bool? = nil, failedChecks: [String] = []
    ) {
        self.key = key
        self.name = name
        self.kind = kind
        self.currency = currency
        self.mask = mask
        self.target = target
        self.opening = opening
        self.closing = closing
        self.closingOn = closingOn
        self.checksOk = checksOk
        self.failedChecks = failedChecks
    }

    public var title: String {
        let base = name ?? String(localized: "Account")
        return mask.map { "\(base) ••\($0)" } ?? base
    }
}

public struct ImportRow: Sendable, Codable, Hashable, Identifiable {
    public var index: Int
    public var account: String
    public var postedOn: Date  // a calendar day (midnight UTC)
    public var amount: Money
    public var description: String
    public var balanceAfter: Money?
    /// A statement check fails on this row.
    public var flagged: Bool

    public var id: Int { index }

    public init(
        index: Int, account: String, postedOn: Date, amount: Money, description: String,
        balanceAfter: Money? = nil, flagged: Bool = false
    ) {
        self.index = index
        self.account = account
        self.postedOn = postedOn
        self.amount = amount
        self.description = description
        self.balanceAfter = balanceAfter
        self.flagged = flagged
    }
}

/// `GET /v1/imports/{id}`: everything the preview shows.
public struct ImportPreview: Sendable, Codable, Hashable {
    public var batch: ImportBatch
    /// Claude read it: every row is an estimate to check against the statement.
    public var reviewRequired: Bool
    public var warnings: [String]
    public var accounts: [ImportAccountPreview]
    /// The first rows (the server pages the rest).
    public var rows: [ImportRow]
    public var rowsTotal: Int
    /// Date formats that read every row, when the file's dates are ambiguous (e.g. 03/04/2026).
    public var dateFormatChoices: [String]

    public init(
        batch: ImportBatch, reviewRequired: Bool = false, warnings: [String] = [], accounts: [ImportAccountPreview],
        rows: [ImportRow], rowsTotal: Int, dateFormatChoices: [String] = []
    ) {
        self.batch = batch
        self.reviewRequired = reviewRequired
        self.warnings = warnings
        self.accounts = accounts
        self.rows = rows
        self.rowsTotal = rowsTotal
        self.dateFormatChoices = dateFormatChoices
    }

    /// Every account has a target, and the server says it can be committed.
    public var canCommit: Bool { batch.status == .ready && accounts.allSatisfy { $0.target != nil } }
    public var checksFailed: Bool { batch.checksOk == false }
}

/// The file the person picked or shared.
public struct StatementFile: Sendable, Hashable {
    public enum Source: String, Sendable { case upload, shareSheet = "share_sheet" }

    public var data: Data
    public var filename: String
    public var source: Source

    public init(data: Data, filename: String, source: Source) {
        self.data = data
        self.filename = filename
        self.source = source
    }

    /// "csv", "pdf", ...: the only part of the file's name that is sent.
    public var fileExtension: String {
        let ext = (filename as NSString).pathExtension.lowercased()
        return Self.extensions.contains(ext) ? ext : "bin"
    }

    public var isSupported: Bool { Self.extensions.contains((filename as NSString).pathExtension.lowercased()) }

    /// The server refuses larger files (413); checking first saves the upload.
    public static let maxBytes = 20 * 1024 * 1024
    public static let extensions: Set<String> = ["csv", "ofx", "qfx", "qif", "pdf"]
}

public enum ImportError: Error, Equatable {
    case signedOut
    case forbidden
    case notFound
    case tooLarge
    /// 409 with the server's code ("checks_failed", "annotated", "cap_reached", ...).
    case conflict(code: String)
    /// 422 with the server's code ("bad_date_format", "unknown_target_account", ...).
    case invalid(code: String)
    /// 503: the import worker is not running.
    case unavailable
    case tooManyRequests
    case server(status: Int)
}

/// The import API (`/v1/documents`, `/v1/imports`, `/v1/accounts/{id}/balances`); tests
/// substitute a fake. Every write takes an idempotency key kept across retries of one attempt.
public protocol ImportAPI: Sendable {
    /// Upload and start reading; returns the new import's id.
    func upload(_ file: StatementFile, account: UUID?, idempotencyKey: String) async throws -> UUID
    func imports() async throws -> [ImportBatch]
    func preview(_ id: UUID) async throws -> ImportPreview
    func answer(
        _ id: UUID, dateFormat: String?, targets: [String: ImportTarget]?, idempotencyKey: String
    ) async throws -> ImportBatch
    /// Activity, holdings and GIC terms; nil from a server that doesn't have them yet.
    func investments(_ id: UUID) async throws -> ImportInvestments?
    /// Every purchase that was paid from outside the account; replaces the earlier choice.
    func setOutsideRows(_ id: UUID, rows: [Int], idempotencyKey: String) async throws -> ImportBatch
    /// `names`: what the person calls the new accounts, by file account key.
    /// `keepHoldings`: also store the holdings and GIC terms the person was shown.
    func commit(
        _ id: UUID, force: Bool, names: [String: String], keepHoldings: Bool, idempotencyKey: String
    ) async throws -> ImportBatch
    func undo(_ id: UUID, idempotencyKey: String) async throws -> ImportBatch
    func discard(_ id: UUID, idempotencyKey: String) async throws -> ImportBatch
    /// The person agreed to let Claude read this one file.
    func readWithClaude(_ id: UUID, idempotencyKey: String) async throws -> ImportBatch
    /// "Update balance" on a manual or imported account.
    func addBalance(account: UUID, amount: Money, on day: Date, idempotencyKey: String) async throws
}

/// Server codes in plain words (the same wording as the console).
public enum ImportMessages {
    public static func text(for code: String?) -> String? {
        guard let code else { return nil }
        return messages[code] ?? String(localized: "Something went wrong with this import.")
    }

    private static let unreadable = String(
        localized: "DollarGuru couldn't read this statement. Try a CSV or OFX export instead.")
    private static let unavailable = String(localized: "Imports aren't available right now. Try again shortly.")
    private static let claudeOff = String(localized: "Reading statements with Claude is turned off on this server.")
    private static let notPossible = String(localized: "That isn't possible for this import any more.")

    private static let messages: [String: String] = [
        "unsupported_format": String(localized: "This file isn't a CSV, OFX, QFX, QIF or PDF statement."),
        "too_large": String(localized: "Statements can be at most 20 MB."),
        "empty_file": String(localized: "The file is empty."),
        "unsafe_file": String(localized: "This file was refused: it contains a declaration statements never need."),
        "not_a_purchase": String(localized: "Only a purchase can be paid from outside the account."),
        "duplicate_file": String(localized: "You already imported this exact file."),
        "unreadable": unreadable, "bad_pdf": unreadable, "no_rows": unreadable, "no_period": unreadable,
        "bad_date_format": String(localized: "That date format doesn't fit every row."),
        "imports_unavailable": unavailable, "worker_unavailable": unavailable,
        "cap_reached": String(localized: "This month's Claude reading budget is used up."),
        "claude_unavailable": claudeOff, "claude_disabled": claudeOff,
        "checks_failed": String(localized: "A statement check failed. Review the flagged rows, then import anyway."),
        "annotated": String(
            localized: "Some of these transactions have notes or splits now, so this import can't be undone."),
        "sync_running": String(localized: "This import is still being applied. Try again in a moment."),
        "not_committed": notPossible, "not_discardable": notPossible, "not_editable": notPossible,
        "not_ready": notPossible,
    ]

    /// Statement check names in words.
    public static func check(_ name: String) -> String {
        switch name {
        case "reconciliation": String(localized: "Opening balance plus the rows doesn't match the closing balance")
        case "running_balance": String(localized: "A running balance doesn't follow from the row before it")
        case "period": String(localized: "Some rows fall outside the statement period")
        case "totals": String(localized: "The rows don't add up to the statement's totals")
        case "positions_total": String(localized: "The holdings and cash don't add up to the closing value")
        case "unit_price": String(localized: "A holding's units times its price isn't its value")
        case "gic_dates": String(localized: "A GIC matures before it was issued")
        case "text_layer": String(localized: "Some amounts don't appear in the PDF's text")
        default: name
        }
    }
}
