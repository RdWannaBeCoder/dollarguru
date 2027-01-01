import DGModels
import Foundation
import OpenAPIRuntime

/// `/v1/accounts` and `/v1/connections` (spec M1.1 §4), mapped to app models.
public struct LiveConnectivityAPI: ConnectivityAPI {
    private let client: Client
    public static let pageSize = 50

    public init(client: Client) {
        self.client = client
    }

    public func accounts() async throws -> [AccountSummary] {
        switch try await client.listAccounts() {
        case .ok(let ok): return try ok.body.json.accounts.compactMap(Self.map)
        case .unauthorized: throw ConnectivityError.signedOut
        case .forbidden: throw ConnectivityError.forbidden
        default: throw ConnectivityError.server(status: 0)
        }
    }

    public func account(_ id: UUID) async throws -> AccountDetail {
        switch try await client.getAccount(path: .init(accountId: Wire.pathId(id))) {
        case .ok(let ok):
            let body = try ok.body.json
            guard let account = Self.map(body.account) else { throw ConnectivityError.server(status: 200) }
            return AccountDetail(
                account: account,
                routes: body.routes.compactMap { r in
                    Wire.uuid(r.connectionId).map {
                        AccountRoute(connectionId: $0, adapter: r.adapter, historyFrom: r.historyFrom.flatMap(Wire.day))
                    }
                },
                findings: body.findings.compactMap { f in
                    Wire.uuid(f.id).map { Finding(id: $0, check: f.check, fixable: f.fixable) }
                })
        case .unauthorized: throw ConnectivityError.signedOut
        case .notFound: throw ConnectivityError.notFound
        default: throw ConnectivityError.server(status: 0)
        }
    }

    public func transactions(account: UUID, before cursor: String?) async throws -> TransactionPage {
        let output = try await client.listAccountTransactions(
            path: .init(accountId: Wire.pathId(account)),
            query: .init(before: cursor, limit: Self.pageSize))
        switch output {
        case .ok(let ok):
            let body = try ok.body.json
            return TransactionPage(
                transactions: body.transactions.compactMap(Self.map), nextCursor: body.nextCursor)
        case .unauthorized: throw ConnectivityError.signedOut
        case .notFound: throw ConnectivityError.notFound
        default: throw ConnectivityError.server(status: 0)
        }
    }

    public func healthCenter() async throws -> HealthCenter {
        switch try await client.listConnections() {
        case .ok(let ok):
            let body = try ok.body.json
            guard let risk = Self.money(body.balanceAtRisk) else { throw ConnectivityError.server(status: 200) }
            return HealthCenter(
                connections: body.connections.compactMap(Self.map), needsAttention: body.needsAttention,
                balanceAtRisk: risk, asOf: body.asOf)
        case .unauthorized: throw ConnectivityError.signedOut
        default: throw ConnectivityError.server(status: 0)
        }
    }

    public func connection(_ id: UUID) async throws -> ConnectionDetail {
        switch try await client.getConnection(path: .init(connectionId: Wire.pathId(id))) {
        case .ok(let ok):
            let body = try ok.body.json
            guard let connection = Self.map(body.connection) else { throw ConnectivityError.server(status: 200) }
            return ConnectionDetail(
                connection: connection,
                runs: body.runs.compactMap { r in
                    Wire.uuid(r.id).map {
                        SyncRunSummary(
                            id: $0, trigger: r.trigger, startedAt: r.startedAt, outcome: r.outcome,
                            errorCode: r.errorCode)
                    }
                },
                notices: body.notices.compactMap { n in
                    Wire.uuid(n.id).map {
                        InstitutionNotice(id: $0, severity: n.severity, title: n.title, body: n.body)
                    }
                })
        case .unauthorized: throw ConnectivityError.signedOut
        case .notFound: throw ConnectivityError.notFound
        default: throw ConnectivityError.server(status: 0)
        }
    }

    public func refreshAll(idempotencyKey: String) async throws {
        switch try await client.refreshConnections(headers: .init(idempotencyKey: idempotencyKey)) {
        case .accepted: return
        case .unauthorized: throw ConnectivityError.signedOut
        case .forbidden: throw ConnectivityError.forbidden
        case .tooManyRequests: throw ConnectivityError.tooSoon(retryAfterSeconds: nil)
        default: throw ConnectivityError.server(status: 0)
        }
    }

    public func refresh(connection: UUID, idempotencyKey: String) async throws {
        let output = try await client.refreshConnection(
            path: .init(connectionId: Wire.pathId(connection)), headers: .init(idempotencyKey: idempotencyKey))
        switch output {
        case .accepted: return
        case .unauthorized: throw ConnectivityError.signedOut
        case .forbidden: throw ConnectivityError.forbidden
        case .notFound: throw ConnectivityError.notFound
        case .tooManyRequests: throw ConnectivityError.tooSoon(retryAfterSeconds: nil)
        default: throw ConnectivityError.server(status: 0)
        }
    }

    public func repair(connection: UUID, idempotencyKey: String) async throws -> RepairAction {
        let output = try await client.repairConnection(
            path: .init(connectionId: Wire.pathId(connection)), headers: .init(idempotencyKey: idempotencyKey))
        switch output {
        case .ok(let ok):
            guard let action = Self.map(try ok.body.json.action) else { throw ConnectivityError.server(status: 200) }
            return action
        case .unauthorized: throw ConnectivityError.signedOut
        case .forbidden: throw ConnectivityError.forbidden
        case .notFound: throw ConnectivityError.notFound
        case .tooManyRequests: throw ConnectivityError.tooSoon(retryAfterSeconds: nil)
        default: throw ConnectivityError.server(status: 0)
        }
    }

    public func decideDuplicate(review: UUID, confirm: Bool, idempotencyKey: String) async throws {
        let path = Wire.pathId(review)
        if confirm {
            let output = try await client.confirmDuplicate(
                path: .init(reviewId: path), headers: .init(idempotencyKey: idempotencyKey))
            if case .ok = output { return }
            throw Self.reviewError(output)
        }
        let output = try await client.dismissDuplicate(
            path: .init(reviewId: path), headers: .init(idempotencyKey: idempotencyKey))
        if case .ok = output { return }
        throw Self.reviewError(output)
    }

    public func rename(account: UUID, to nickname: String?, idempotencyKey: String) async throws {
        let output = try await client.updateAccount(
            path: .init(accountId: Wire.pathId(account)), headers: .init(idempotencyKey: idempotencyKey),
            body: .json(.init(nickname: nickname, clearNickname: nickname == nil)))
        switch output {
        case .ok: return
        case .unauthorized: throw ConnectivityError.signedOut
        case .forbidden: throw ConnectivityError.forbidden
        case .notFound: throw ConnectivityError.notFound
        default: throw ConnectivityError.server(status: 0)
        }
    }

    public func setType(account: UUID, kind: String, plan: String?, idempotencyKey: String) async throws {
        let output = try await client.updateAccount(
            path: .init(accountId: Wire.pathId(account)), headers: .init(idempotencyKey: idempotencyKey),
            body: .json(.init(kind: kind, registeredPlan: plan, clearRegisteredPlan: plan == nil)))
        switch output {
        case .ok: return
        case .unauthorized: throw ConnectivityError.signedOut
        case .forbidden: throw ConnectivityError.forbidden
        case .notFound: throw ConnectivityError.notFound
        default: throw ConnectivityError.server(status: 0)
        }
    }

    public func confirmType(account: UUID, idempotencyKey: String) async throws {
        let output = try await client.confirmAccountType(
            path: .init(accountId: Wire.pathId(account)), headers: .init(idempotencyKey: idempotencyKey))
        switch output {
        case .ok: return
        case .unauthorized: throw ConnectivityError.signedOut
        case .forbidden: throw ConnectivityError.forbidden
        case .notFound: throw ConnectivityError.notFound
        default: throw ConnectivityError.server(status: 0)
        }
    }

    static func reviewError(_ output: Operations.ConfirmDuplicate.Output) -> ConnectivityError {
        switch output {
        case .unauthorized: .signedOut
        case .forbidden: .forbidden
        case .notFound: .notFound
        default: .server(status: 0)
        }
    }

    static func reviewError(_ output: Operations.DismissDuplicate.Output) -> ConnectivityError {
        switch output {
        case .unauthorized: .signedOut
        case .forbidden: .forbidden
        case .notFound: .notFound
        default: .server(status: 0)
        }
    }

    // MARK: mapping

    static func money(_ m: Components.Schemas.MoneyOut?) -> Money? {
        m.flatMap { Money.api(amount: $0.amount, currency: $0.currency) }
    }

    static func map(_ a: Components.Schemas.AccountOut) -> AccountSummary? {
        guard let id = Wire.uuid(a.id), let status = AccountStatus(rawValue: a.status.rawValue) else { return nil }
        return AccountSummary(
            id: id, name: a.name, nickname: a.nickname, kind: a.kind, isLiability: a.side.rawValue == "liability",
            currency: a.currency, balance: money(a.balance), balanceAsOf: a.balanceAsOf, stale: a.stale,
            status: status, hidden: a.hidden, connectionIds: Wire.uuids(a.connectionIds),
            registeredPlan: a.registeredPlan)
    }

    static func map(_ t: Components.Schemas.TxnOut) -> BankTransaction? {
        guard let id = Wire.uuid(t.id), let amount = money(t.amount) else { return nil }
        return BankTransaction(
            id: id, postedOn: t.postedOn.flatMap(Wire.day), authorizedAt: t.authorizedAt, pending: t.pending,
            amount: amount, description: t.description,
            duplicateReviewId: t.duplicate.flatMap { Wire.uuid($0.reviewId) },
            duplicateStatus: t.duplicate.flatMap { BankTransaction.Review(rawValue: $0.status) })
    }

    static func map(_ c: Components.Schemas.ConnectionOut) -> ConnectionSummary? {
        guard let id = Wire.uuid(c.id), let status = ConnectionStatus(rawValue: c.status.rawValue),
            let risk = money(c.balanceAtRisk)
        else { return nil }
        return ConnectionSummary(
            id: id, institutionName: c.institutionName, adapter: c.adapter, displayName: c.displayName,
            status: status, statusSince: c.statusSince, lastSuccessAt: c.lastSuccessAt, syncing: c.syncing,
            accountIds: Wire.uuids(c.accountIds), balanceAtRisk: risk, repair: c.repair.flatMap(map))
    }

    static func map(_ r: Components.Schemas.RepairOut) -> RepairAction? {
        RepairKind(rawValue: r.kind.rawValue).map { RepairAction(kind: $0, reason: r.reason) }
    }
}

extension Wire {
    static func uuids(_ values: [String]) -> [UUID] { values.compactMap(UUID.init(uuidString:)) }
    static func uuids(_ values: [UUID]) -> [UUID] { values }
    /// Path parameters: the generator spells `format: uuid` as String.
    static func pathId(_ id: UUID) -> String { id.uuidString.lowercased() }
}
