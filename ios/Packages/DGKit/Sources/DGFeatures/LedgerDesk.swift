import DGModels
import DGStore
import Foundation
import Observation

/// What happened, in plain words, with the edit that Undo takes back.
public struct LedgerNotice: Sendable, Equatable {
    public var text: String
    public var editId: UUID?

    public init(text: String, editId: UUID? = nil) {
        self.text = text
        self.editId = editId
    }
}

/// What the transactions, review, rules and activity models share (spec M1.8 §7): the API, the
/// cache that lets screens open offline, and one wording per failure. Edits always need the
/// server: nothing is queued on the phone.
@MainActor
@Observable
public final class LedgerDesk {
    /// The last read got no answer, so what is on screen may be a saved copy.
    public private(set) var isOffline = false
    public var notice: LedgerNotice?

    @ObservationIgnored let api: any LedgerAPI
    @ObservationIgnored private let store: CacheStore
    @ObservationIgnored private let now: @Sendable () -> Date
    @ObservationIgnored var onSignedOut: (@MainActor () -> Void)?

    init(api: any LedgerAPI, store: CacheStore, now: @escaping @Sendable () -> Date) {
        self.api = api
        self.store = store
        self.now = now
    }

    func clear() {
        isOffline = false
        notice = nil
    }

    func saved<T: Decodable & Sendable>(_ type: T.Type, _ key: String) -> T? {
        (try? store.load(type, key: key))?.value
    }

    func save(_ value: some Encodable & Sendable, _ key: String) {
        try? store.save(value, as: key, at: now())
    }

    /// Fetch, and keep the answer when `key` is given. nil leaves the saved answer on screen.
    func read<T: Codable & Sendable>(
        _ key: String? = nil, _ work: (any LedgerAPI) async throws -> T
    ) async -> T? {
        do {
            let fresh = try await work(api)
            isOffline = false
            if let key { save(fresh, key) }
            return fresh
        } catch LedgerError.signedOut {
            onSignedOut?()
        } catch LedgerError.unreachable {
            isOffline = true
        } catch {
            // Server trouble, or the screen moved on: the saved answer stays.
        }
        return nil
    }

    /// Run a write and say what went wrong, or nil when it was saved.
    func write(_ work: (any LedgerAPI, String) async throws -> Void) async -> String? {
        do {
            try await work(api, UUID().uuidString)
            return nil
        } catch {
            return message(for: error)
        }
    }

    func message(for error: any Error) -> String {
        switch error as? LedgerError {
        case .signedOut?:
            onSignedOut?()
            return String(localized: "Please sign in again.")
        case .forbidden?:
            return String(localized: "Only adults in the household can do that.")
        case .notFound?:
            return String(localized: "That's no longer there. Pull down to refresh.")
        case .conflict(_, let reason)?, .invalid(let reason)?:
            return Self.sentence(reason) ?? String(localized: "DollarGuru didn't accept that.")
        case .server?:
            return String(localized: "Something went wrong on the server. Please try again.")
        case .unreachable?, nil:
            return String(localized: "Can't reach DollarGuru. Changes need a connection.")
        }
    }

    /// The server's reason ("a split cannot be zero") as a sentence.
    static func sentence(_ reason: String) -> String? {
        guard let first = reason.first else { return nil }
        let text = first.uppercased() + reason.dropFirst()
        return text.hasSuffix(".") || text.hasSuffix("?") ? text : text + "."
    }
}
