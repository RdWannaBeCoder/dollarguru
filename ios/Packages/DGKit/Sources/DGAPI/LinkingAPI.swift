import DGModels
import Foundation
import OpenAPIRuntime

/// `/v1/providers`, `/v1/link-sessions` and the connection routes (spec M1.3 §4), mapped to app
/// models. The public token goes to the server once and is never stored or logged on the phone.
public struct LiveLinkingAPI: LinkingAPI {
    private let client: Client

    public init(client: Client) {
        self.client = client
    }

    public func plaid() async throws -> LinkProvider {
        switch try await client.listProviders() {
        case .ok(let ok):
            let providers = try ok.body.json.providers
            guard let p = providers.first(where: { $0.adapter == "plaid" }) else {
                return LinkProvider(enabled: false, environment: "", budget: nil)
            }
            return LinkProvider(enabled: p.enabled, environment: p.environment, budget: p.budget.map(Self.map))
        case .unauthorized: throw LinkingError.signedOut
        case .forbidden: throw LinkingError.forbidden
        default: throw LinkingError.server(status: 0)
        }
    }

    public func createSession(mode: LinkMode, connection: UUID?, idempotencyKey: String) async throws -> LinkSession {
        let body = Components.Schemas.LinkSessionCreate(
            mode: .init(rawValue: mode.rawValue), connectionId: connection.map(Wire.wire))
        let output = try await client.createLinkSession(
            headers: .init(idempotencyKey: idempotencyKey), body: .json(body))
        switch output {
        case .accepted(let accepted): return try Self.session(accepted.body.json)
        case .unauthorized: throw LinkingError.signedOut
        case .forbidden: throw LinkingError.forbidden
        case .notFound: throw LinkingError.notFound
        case .conflict(let c): throw LinkingError.conflict(code: Self.code(try? c.body.json))
        case .serviceUnavailable: throw LinkingError.unavailable
        default: throw LinkingError.server(status: 0)
        }
    }

    public func session(_ id: UUID) async throws -> LinkSession {
        switch try await client.getLinkSession(path: .init(sessionId: Wire.pathId(id))) {
        case .ok(let ok): return try Self.session(ok.body.json)
        case .unauthorized: throw LinkingError.signedOut
        case .forbidden: throw LinkingError.forbidden
        case .notFound: throw LinkingError.notFound
        default: throw LinkingError.server(status: 0)
        }
    }

    public func complete(_ id: UUID, outcome: LinkOutcome, idempotencyKey: String) async throws -> LinkSession {
        guard case .success(let token, let institution, let accounts) = outcome else {
            throw LinkingError.conflict(code: "not_success")
        }
        let body = Components.Schemas.LinkSessionComplete(
            publicToken: token,
            institution: Components.Schemas.LinkInstitutionIn(
                id: institution.id.map { String($0.prefix(64)) },
                name: institution.name.map { String($0.prefix(200)) }),
            // Ids, names and last digits only. Plaid's type and subtype come from the server's own
            // /accounts/get after the exchange, so the app doesn't translate LinkKit's enums.
            accounts: accounts.map { account in
                Components.Schemas.LinkAccountIn(
                    id: String(account.id.prefix(128)), name: String(account.name.prefix(200)),
                    mask: account.mask.map { String($0.suffix(8)) })
            })
        let output = try await client.completeLinkSession(
            path: .init(sessionId: Wire.pathId(id)), headers: .init(idempotencyKey: idempotencyKey),
            body: .json(body))
        switch output {
        case .accepted(let accepted): return try Self.session(accepted.body.json)
        case .unauthorized: throw LinkingError.signedOut
        case .forbidden: throw LinkingError.forbidden
        case .notFound: throw LinkingError.notFound
        case .conflict(let c): throw LinkingError.conflict(code: Self.code(try? c.body.json))
        case .serviceUnavailable: throw LinkingError.unavailable
        default: throw LinkingError.server(status: 0)
        }
    }

    public func exit(
        _ id: UUID, errorCode: String?, exitStatus: String?, details: LinkOutcome.ExitDetails, idempotencyKey: String
    ) async throws {
        let body = Components.Schemas.LinkSessionExit(
            errorCode: Self.clean(errorCode, upper: true), exitStatus: Self.clean(exitStatus, upper: false),
            providerSessionId: Self.cleanId(details.sessionId), providerRequestId: Self.cleanId(details.requestId),
            institutionId: Self.cleanId(details.institutionId, hyphens: false))
        let output = try await client.exitLinkSession(
            path: .init(sessionId: Wire.pathId(id)), headers: .init(idempotencyKey: idempotencyKey),
            body: .json(body))
        switch output {
        case .ok: return
        case .unauthorized: throw LinkingError.signedOut
        case .forbidden: throw LinkingError.forbidden
        case .notFound: throw LinkingError.notFound
        case .conflict(let c): throw LinkingError.conflict(code: Self.code(try? c.body.json))
        default: throw LinkingError.server(status: 0)
        }
    }

    public func record(_ steps: [LinkStep], session: UUID, idempotencyKey: String) async throws {
        let body = Components.Schemas.LinkEventsIn(
            providerSessionId: Self.cleanId(steps.lazy.compactMap(\.sessionId).first),
            events: steps.map { step in
                Components.Schemas.LinkEventIn(
                    name: Self.clean(step.name, upper: true) ?? "UNKNOWN", at: step.at,
                    view: Self.clean(step.view, upper: true), errorCode: Self.clean(step.errorCode, upper: true),
                    mfaType: Self.clean(step.mfaType, upper: true))
            })
        let output = try await client.recordLinkEvents(
            path: .init(sessionId: Wire.pathId(session)), headers: .init(idempotencyKey: idempotencyKey),
            body: .json(body))
        guard case .accepted = output else { throw LinkingError.server(status: 0) }
    }

    public func alternatives(connection: UUID) async throws -> [AlternativeRoute] {
        switch try await client.listAlternativeRoutes(path: .init(connectionId: Wire.pathId(connection))) {
        case .ok(let ok):
            return try ok.body.json.routes.compactMap { r in
                AlternativeRoute.Action(rawValue: r.action.rawValue).map {
                    AlternativeRoute(adapter: r.adapter, action: $0, label: r.label)
                }
            }
        case .unauthorized: throw LinkingError.signedOut
        case .forbidden: throw LinkingError.forbidden
        case .notFound: throw LinkingError.notFound
        default: throw LinkingError.server(status: 0)
        }
    }

    public func disconnect(connection: UUID, idempotencyKey: String) async throws {
        let output = try await client.disconnectConnection(
            path: .init(connectionId: Wire.pathId(connection)), headers: .init(idempotencyKey: idempotencyKey))
        switch output {
        case .ok: return
        case .unauthorized: throw LinkingError.signedOut
        case .forbidden: throw LinkingError.forbidden
        case .notFound: throw LinkingError.notFound
        case .conflict(let c): throw LinkingError.conflict(code: Self.code(try? c.body.json))
        default: throw LinkingError.server(status: 0)
        }
    }

    // MARK: mapping

    static func code(_ problem: Components.Schemas.Problem?) -> String { problem?.code ?? "conflict" }

    /// Plaid's codes pass the server's pattern (`^[A-Z0-9_]+$` / `^[a-z0-9_]+$`, at most 64) or
    /// are dropped, so an odd value from LinkKit never fails the whole exit report.
    static func clean(_ value: String?, upper: Bool) -> String? {
        guard let value, !value.isEmpty, value.count <= 64 else { return nil }
        let allowed = upper ? "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_" : "abcdefghijklmnopqrstuvwxyz0123456789_"
        return value.allSatisfy { allowed.contains($0) } ? value : nil
    }

    /// Plaid's ids, against the server's `^[A-Za-z0-9_-]+$` (institutions have no hyphen).
    static func cleanId(_ value: String?, hyphens: Bool = true) -> String? {
        guard let value, !value.isEmpty, value.count <= 64 else { return nil }
        let plain = value.allSatisfy { character in
            character.isASCII
                && (character.isLetter || character.isNumber || character == "_" || (hyphens && character == "-"))
        }
        return plain ? value : nil
    }

    static func map(_ b: Components.Schemas.BudgetOut) -> LinkBudget {
        LinkBudget(
            itemsUsed: b.itemsUsed, itemCap: b.itemCap, itemsLeft: b.itemsLeft,
            warning: b.warning.flatMap { LinkBudget.Warning(rawValue: $0.rawValue) })
    }

    static func session(_ s: Components.Schemas.LinkSessionOut) throws -> LinkSession {
        guard let id = Wire.uuid(s.id), let mode = LinkMode(rawValue: s.mode.rawValue),
            let status = LinkSession.Status(rawValue: s.status.rawValue)
        else { throw LinkingError.server(status: 200) }
        return LinkSession(
            id: id, mode: mode, status: status, linkToken: s.linkToken, expiresAt: s.expiresAt,
            connectionId: s.connectionId.flatMap(Wire.uuid), errorCode: s.errorCode, budget: s.budget.map(Self.map))
    }
}

extension Wire {
    /// Request bodies: the same id whichever Swift type the generator picks for `format: uuid`.
    static func wire(_ id: UUID) -> String { id.uuidString.lowercased() }
    static func wire(_ id: UUID) -> UUID { id }
}
