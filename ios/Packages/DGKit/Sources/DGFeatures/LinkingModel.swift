import DGModels
import Foundation
import Observation

/// Connect a bank, or sign in again, through Plaid Link (spec M1.3 §3.3, §7). The server runs the
/// handshake and counts the free connections; this model asks for a link session, waits for its
/// link token, opens Link and reports the outcome. It never sees Plaid's secret or an access token.
@MainActor
@Observable
public final class LinkingModel {
    public enum Step: Equatable {
        /// Before Link: what happens, read-only, and the free connections left.
        case intro
        /// Waiting for the server's link token.
        case preparing
        /// Plaid's own screens are up.
        case inLink
        /// Link finished; the server is exchanging the token.
        case connecting
        /// Done. The first sync brings in up to 2 years of history.
        case connected(connection: UUID?, mode: LinkMode)
        /// This person already connected this bank: repair that connection instead.
        case duplicate(connection: UUID?)
        /// The person closed Link without an error.
        case cancelled
        case failed(code: String?)
    }

    public private(set) var step: Step = .intro
    public private(set) var mode: LinkMode = .create
    /// The connection being repaired (update mode).
    public private(set) var connection: UUID?
    public private(set) var provider: LinkProvider?
    public private(set) var isBusy = false

    private let api: any LinkingAPI
    private let launcher: any LinkLauncher
    private let pollInterval: Duration
    /// Up to about 15 s for the link token, 2 min for the exchange.
    private let tokenPolls: Int
    private let exchangePolls: Int
    /// One key per attempt, kept across retries of that attempt.
    private var attemptKey = UUID().uuidString
    private var sessionId: UUID?
    var onSignedOut: (@MainActor () -> Void)?

    public init(
        api: any LinkingAPI, launcher: any LinkLauncher, pollInterval: Duration = .milliseconds(500),
        tokenPolls: Int = 30, exchangePolls: Int = 240
    ) {
        self.api = api
        self.launcher = launcher
        self.pollInterval = pollInterval
        self.tokenPolls = tokenPolls
        self.exchangePolls = exchangePolls
    }

    /// Set up the sheet for a new bank, or for signing in again on `connection`, before it shows.
    public func begin(mode: LinkMode, connection: UUID? = nil) {
        self.mode = mode
        self.connection = connection
        step = .intro
        sessionId = nil
        attemptKey = UUID().uuidString
    }

    public func loadProvider() async {
        do {
            provider = try await api.plaid()
        } catch LinkingError.signedOut {
            onSignedOut?()
        } catch {
            // Offline: the intro still shows; Continue will say what's wrong.
        }
    }

    /// The person tapped Continue: get a link token, open Link, then follow the exchange.
    public func start() async {
        guard !isBusy else { return }
        isBusy = true
        defer { isBusy = false }
        step = .preparing
        do {
            let created = try await api.createSession(
                mode: mode, connection: connection, idempotencyKey: attemptKey + ":create")
            sessionId = created.id
            let ready = try await follow(created, polls: tokenPolls) { $0.status != .pending }
            guard ready.status == .ready, let token = ready.linkToken else {
                // Still pending after ~15 s: the worker isn't picking up jobs (or has no Plaid keys).
                step = ready.status.isFinal ? Self.finished(ready) : .failed(code: "worker_unavailable")
                return
            }
            step = .inLink
            let outcome = await launcher.open(linkToken: token)
            try await report(outcome, session: ready.id)
        } catch LinkingError.signedOut {
            onSignedOut?()
            step = .failed(code: nil)
        } catch LinkingError.unavailable {
            step = .failed(code: "worker_unavailable")
        } catch LinkingError.conflict(let code) {
            step = .failed(code: code)
        } catch {
            step = .failed(code: "offline")
        }
    }

    /// Start over after a failure or a cancel, with a fresh session.
    public func retry() async {
        attemptKey = UUID().uuidString
        sessionId = nil
        step = .intro
        await start()
    }

    // MARK: connection detail

    /// FR-323: other routes for this connection's bank; empty when offline.
    public func alternatives(for connection: UUID) async -> [AlternativeRoute] {
        do {
            return try await api.alternatives(connection: connection)
        } catch LinkingError.signedOut {
            onSignedOut?()
            return []
        } catch {
            return []
        }
    }

    /// Stop syncing and remove the connection at Plaid. History and accounts stay.
    public func disconnect(_ connection: UUID) async -> Bool {
        do {
            try await api.disconnect(connection: connection, idempotencyKey: UUID().uuidString)
            await loadProvider()
            return true
        } catch LinkingError.signedOut {
            onSignedOut?()
            return false
        } catch {
            return false
        }
    }

    // MARK: helpers

    private func report(_ outcome: LinkOutcome, session: UUID) async throws {
        switch outcome {
        case .success:
            step = .connecting
            let completed = try await api.complete(session, outcome: outcome, idempotencyKey: attemptKey + ":complete")
            let final = try await follow(completed, polls: exchangePolls) { $0.status.isFinal }
            step = Self.finished(final)
            if case .connected = step { await loadProvider() }
        case .exit(let code, let status):
            // Tell the server so the session ends now (best effort: it also expires on its own).
            try? await api.exit(session, errorCode: code, exitStatus: status, idempotencyKey: attemptKey + ":exit")
            step = code == nil ? .cancelled : .failed(code: code)
        }
    }

    /// Poll the session until `isDone`, or give up after `polls` tries (shown as still connecting
    /// in the background: the server finishes on its own and the Health Center shows the result).
    private func follow(
        _ first: LinkSession, polls: Int, until isDone: (LinkSession) -> Bool
    ) async throws -> LinkSession {
        var current = first
        var left = polls
        while !isDone(current), left > 0 {
            try await Task.sleep(for: pollInterval)
            current = try await api.session(current.id)
            left -= 1
        }
        return current
    }

    static func finished(_ session: LinkSession) -> Step {
        switch session.status {
        case .done: .connected(connection: session.connectionId, mode: session.mode)
        case .duplicate: .duplicate(connection: session.connectionId)
        case .exited: .cancelled
        case .failed, .expired: .failed(code: session.errorCode ?? (session.status == .expired ? "expired" : nil))
        // Still working after the polls: the server finishes in the background.
        case .pending, .ready, .exchanging: .connected(connection: session.connectionId, mode: session.mode)
        }
    }
}
