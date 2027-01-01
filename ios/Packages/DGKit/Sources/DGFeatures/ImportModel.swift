import DGModels
import Foundation
import Observation

/// One statement import from file to commit, the list of past imports, and manual balance updates
/// (spec M1.2 §7). The server reads the file and checks it; this model uploads, waits for the
/// reading to finish, shows the preview and sends the person's answers. It never adds up amounts.
@MainActor
@Observable
public final class ImportModel {
    public enum Step: Equatable {
        /// No file yet.
        case choosing
        case uploading
        /// The server (or Claude, with consent) is reading the file.
        case reading
        case preview(ImportPreview)
        /// Committed: the rows arrive in the account in a moment.
        case done(ImportBatch)
        /// The file can't be imported; the message says why in plain words.
        case failed(String)
    }

    public private(set) var step: Step = .choosing
    public private(set) var isBusy = false
    /// The last action's problem, in plain words ("A statement check failed...").
    public var message: String?
    /// Names typed for new accounts, by file account key. Kept here because the preview is
    /// rebuilt after every answer.
    public var newNames: [String: String] = [:]
    /// Activity, holdings and GIC terms of an investment statement, shown with the preview.
    public private(set) var investments: ImportInvestments?
    /// "Keep holdings and GIC terms": on, and only ever sent after they were shown.
    public var keepHoldings = true
    public private(set) var imports: [ImportBatch] = []
    /// A file shared from another app ("Open in DollarGuru"), waiting for the import sheet.
    public var sharedFile: StatementFile?

    private let api: any ImportAPI
    private let pollInterval: Duration
    private let maxPolls: Int
    /// Kept across retries of one upload, so a retry after a timeout never uploads twice.
    private var uploadKey = UUID().uuidString
    private var importId: UUID?
    var onSignedOut: (@MainActor () -> Void)?

    public init(api: any ImportAPI, pollInterval: Duration = .seconds(1), maxPolls: Int = 180) {
        self.api = api
        self.pollInterval = pollInterval
        self.maxPolls = maxPolls
    }

    // MARK: one import

    /// Start over with no file (the sheet opened again).
    public func reset() {
        step = .choosing
        message = nil
        newNames = [:]
        investments = nil
        keepHoldings = true
        importId = nil
        uploadKey = UUID().uuidString
    }

    /// Pick up an import that was left at its preview.
    public func resume(_ id: UUID) async {
        reset()
        importId = id
        await follow(id)
    }

    /// A file that never reached the server (too large, couldn't be opened).
    public func refuse(_ reason: String) {
        reset()
        step = .failed(reason)
    }

    /// Signed out: forget everything shown.
    func clear() {
        reset()
        imports = []
        sharedFile = nil
    }

    public func start(_ file: StatementFile, account: UUID? = nil) async {
        guard file.isSupported else {
            step = .failed(String(localized: "Choose a CSV, OFX, QFX, QIF or PDF statement."))
            return
        }
        guard file.data.count <= StatementFile.maxBytes else {
            step = .failed(ImportMessages.text(for: "too_large") ?? "")
            return
        }
        message = nil
        newNames = [:]
        investments = nil
        keepHoldings = true
        step = .uploading
        do {
            let id = try await api.upload(file, account: account, idempotencyKey: uploadKey)
            uploadKey = UUID().uuidString
            importId = id
            await follow(id)
        } catch {
            step = .failed(text(for: error))
        }
    }

    /// Ask for the preview until the server has finished reading the file.
    func follow(_ id: UUID) async {
        step = .reading
        for attempt in 0..<maxPolls {
            if Task.isCancelled { return }
            do {
                let preview = try await api.preview(id)
                if !preview.batch.status.isWorking {
                    // Without these, holdings would be dropped and rows inside the account would look
                    // like transactions: a failure here asks again like any other.
                    investments = preview.hasInvestments ? try await api.investments(id) : nil
                    show(preview)
                    return
                }
            } catch ImportError.signedOut {
                onSignedOut?()
                return
            } catch {
                // Offline for a moment: keep asking until the limit.
            }
            if attempt + 1 < maxPolls { try? await Task.sleep(for: pollInterval) }
        }
        step = .failed(
            String(localized: "Reading this file is taking a while. Check Statement imports in Settings later."))
    }

    private func show(_ preview: ImportPreview) {
        switch preview.batch.status {
        case .failed, .discarded:
            let reason = ImportMessages.text(for: preview.batch.errorCode ?? "unreadable")
            step = .failed(reason ?? "")
        case .committed:
            step = .done(preview.batch)
        default:
            step = .preview(preview)
            // A Claude reading that hit the budget comes back as unknown_pdf with this code.
            if preview.batch.errorCode != nil { message = ImportMessages.text(for: preview.batch.errorCode) }
        }
    }

    public func chooseDateFormat(_ format: String) async {
        await answer { api, id in
            try await api.answer(id, dateFormat: format, targets: nil, idempotencyKey: UUID().uuidString)
        }
    }

    public func setTarget(_ target: ImportTarget, for accountKey: String) async {
        await answer { api, id in
            try await api.answer(
                id, dateFormat: nil, targets: [accountKey: target], idempotencyKey: UUID().uuidString)
        }
    }

    /// A purchase whose money came from outside the account counts as a contribution (M1.4 §3.2).
    public func setPaidFromOutside(_ row: Int, _ on: Bool) async {
        guard let rows = investments?.outsideRows(setting: row, to: on) else { return }
        await answer { api, id in
            try await api.setOutsideRows(id, rows: rows, idempotencyKey: UUID().uuidString)
        }
    }

    /// The person agreed to send this one file to Claude (spec Q4).
    public func readWithClaude() async {
        await answer { api, id in try await api.readWithClaude(id, idempotencyKey: UUID().uuidString) }
    }

    /// `force`: import although a statement check failed, after the person saw the flagged rows.
    public func commit(force: Bool = false) async {
        guard let id = importId, !isBusy else { return }
        isBusy = true
        defer { isBusy = false }
        do {
            let batch = try await api.commit(
                id, force: force, names: namesToSend,
                keepHoldings: keepHoldings && investments?.hasHoldings == true, idempotencyKey: UUID().uuidString)
            message = nil
            step = .done(batch)
        } catch {
            message = text(for: error)
        }
    }

    /// Only accounts this import creates get a name; blank ones are named by the server.
    private var namesToSend: [String: String] {
        guard case .preview(let preview) = step else { return [:] }
        var out: [String: String] = [:]
        for account in preview.accounts where account.target == .new {
            let typed = (newNames[account.key] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            if !typed.isEmpty { out[account.key] = String(typed.prefix(ConnectivityModel.nameLimit)) }
        }
        return out
    }

    public func discard() async {
        guard let id = importId, !isBusy else { return }
        isBusy = true
        defer { isBusy = false }
        _ = try? await api.discard(id, idempotencyKey: UUID().uuidString)
        reset()
    }

    /// Send an answer, then show the preview again once the server has re-read the file.
    private func answer(_ send: (any ImportAPI, UUID) async throws -> ImportBatch) async {
        guard let id = importId, !isBusy else { return }
        isBusy = true
        defer { isBusy = false }
        do {
            _ = try await send(api, id)
            message = nil
            await follow(id)
        } catch {
            message = text(for: error)
        }
    }

    // MARK: past imports

    public func loadImports() async {
        do {
            imports = try await api.imports()
        } catch ImportError.signedOut {
            onSignedOut?()
        } catch {
            // Offline: keep what is on screen.
        }
    }

    /// Undo voids what only this import brought in, while none of it has notes or splits.
    @discardableResult
    public func undo(_ batch: ImportBatch) async -> Bool {
        guard !isBusy else { return false }
        isBusy = true
        defer { isBusy = false }
        do {
            _ = try await api.undo(batch.id, idempotencyKey: UUID().uuidString)
            message = nil
            await loadImports()
            return true
        } catch {
            message = text(for: error)
            return false
        }
    }

    // MARK: manual balance

    /// "Update balance": `text` is what the person typed ("1,234.50"). For a debt it is the amount
    /// owed, stored negative (docs/01 sign convention).
    @discardableResult
    public func addBalance(account: AccountSummary, text input: String, on day: Date) async -> Bool {
        guard let typed = Self.parseAmount(input, currency: account.currency) else {
            message = String(localized: "Enter an amount like 1234.50.")
            return false
        }
        let amount =
            account.isLiability && typed.minorUnits > 0
            ? Money(minorUnits: -typed.minorUnits, currency: typed.currency, scale: typed.scale) : typed
        isBusy = true
        defer { isBusy = false }
        do {
            try await api.addBalance(account: account.id, amount: amount, on: day, idempotencyKey: UUID().uuidString)
            message = nil
            return true
        } catch {
            message = text(for: error)
            return false
        }
    }

    /// Exact parsing of a typed amount: "$1,234.50", "1234.5" or "-20". Never through Double.
    nonisolated static func parseAmount(_ text: String, currency: String) -> Money? {
        let cleaned = text.filter { !$0.isWhitespace && $0 != "," && $0 != "$" }
        guard !cleaned.isEmpty else { return nil }
        return try? Money(decimalString: cleaned, currency: currency, scale: Money.minorUnits(for: currency))
    }

    // MARK: helpers

    private func text(for error: any Error) -> String {
        switch error as? ImportError {
        case .signedOut?:
            onSignedOut?()
            return String(localized: "Please sign in again.")
        case .forbidden?:
            return String(localized: "Only adults in the household can import statements.")
        case .tooLarge?:
            return ImportMessages.text(for: "too_large") ?? ""
        case .conflict(let code)?, .invalid(let code)?:
            return ImportMessages.text(for: code) ?? ""
        case .unavailable?:
            return ImportMessages.text(for: "imports_unavailable") ?? ""
        case .tooManyRequests?:
            return String(localized: "Too many imports at once. Try again in a minute.")
        case .notFound?:
            return String(localized: "This import is gone. Start again.")
        default:
            return String(localized: "Can't reach DollarGuru. Check your connection.")
        }
    }
}
