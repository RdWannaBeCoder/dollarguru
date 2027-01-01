import DGModels
import Foundation
import OpenAPIRuntime

/// The investment side of an import (spec M1.4 §4), mapped to app models.
extension LiveImportAPI {
    public func investments(_ id: UUID) async throws -> ImportInvestments? {
        let output: Operations.GetImportInvestments.Output
        do {
            output = try await client.getImportInvestments(path: .init(importId: Wire.pathId(id)))
        } catch let error as ClientError where error.response?.status.code == 404 {
            return nil  // a server older than API 0.8.0: no such address, so not our error shape either
        }
        switch output {
        case .ok(let ok): return Self.map(try ok.body.json)
        case .unauthorized: throw ImportError.signedOut
        case .forbidden: throw ImportError.forbidden
        case .notFound: throw ImportError.notFound
        default: throw ImportError.server(status: 0)
        }
    }

    public func setOutsideRows(_ id: UUID, rows: [Int], idempotencyKey: String) async throws -> ImportBatch {
        let output = try await client.answerImport(
            path: .init(importId: Wire.pathId(id)), headers: .init(idempotencyKey: idempotencyKey),
            body: .json(.init(outsideRows: rows)))
        switch output {
        case .ok(let ok): return try Self.batch(ok.body.json)
        case .unauthorized: throw ImportError.signedOut
        case .forbidden: throw ImportError.forbidden
        case .notFound: throw ImportError.notFound
        case .conflict(let c): throw ImportError.conflict(code: Self.code(try? c.body.json))
        default: throw ImportError.server(status: 0)
        }
    }

    static func map(_ body: Components.Schemas.ImportInvestmentsOut) -> ImportInvestments {
        var plans: [String: String] = [:]
        for account in body.accounts { plans[account.key] = account.registeredPlan }
        return ImportInvestments(
            plans: plans,
            rows: body.rows.map {
                ImportActivity(
                    index: $0.index, kind: $0.activity.rawValue, entersLedger: $0.entersLedger,
                    fromOutside: $0.fromOutside)
            },
            positions: body.positions.map(map), gics: body.gics.compactMap(map))
    }

    static func map(_ p: Components.Schemas.ImportPositionOut) -> ImportPosition {
        ImportPosition(
            account: p.account, name: p.name, symbol: p.symbol, units: p.units, price: p.price,
            value: LiveConnectivityAPI.money(p.value), asOf: p.asOf.flatMap(Wire.day),
            bookCost: LiveConnectivityAPI.money(p.bookCost), flagged: p.flagged)
    }

    static func map(_ g: Components.Schemas.ImportGicOut) -> ImportGic? {
        guard let principal = LiveConnectivityAPI.money(g.principal) else { return nil }
        return ImportGic(
            account: g.account, name: g.name, principal: principal, ratePercent: g.ratePercent,
            issuedOn: g.issuedOn.flatMap(Wire.day), maturesOn: g.maturesOn.flatMap(Wire.day),
            redeemable: g.redeemable, maturityValue: LiveConnectivityAPI.money(g.maturityValue), flagged: g.flagged)
    }
}
