import DGModels
import Foundation
import OpenAPIRuntime

/// `/v1/imports`, `/v1/documents` and manual balances (spec M1.2 §5), mapped to app models.
public struct LiveImportAPI: ImportAPI {
    let client: Client
    private let uploader: StatementUploader

    public init(client: Client, uploader: StatementUploader) {
        self.client = client
        self.uploader = uploader
    }

    public func upload(_ file: StatementFile, account: UUID?, idempotencyKey: String) async throws -> UUID {
        try await uploader.upload(file, account: account, idempotencyKey: idempotencyKey)
    }

    public func imports() async throws -> [ImportBatch] {
        switch try await client.listImports() {
        case .ok(let ok): return try ok.body.json.imports.compactMap(Self.map)
        case .unauthorized: throw ImportError.signedOut
        case .forbidden: throw ImportError.forbidden
        default: throw ImportError.server(status: 0)
        }
    }

    public func preview(_ id: UUID) async throws -> ImportPreview {
        switch try await client.getImport(path: .init(importId: Wire.pathId(id)), query: .init(limit: 50)) {
        case .ok(let ok):
            let body = try ok.body.json
            guard let batch = Self.map(body.batch) else { throw ImportError.server(status: 200) }
            return ImportPreview(
                batch: batch, reviewRequired: body.reviewRequired, warnings: body.warnings,
                accounts: body.accounts.map(Self.map), rows: body.rows.compactMap(Self.map),
                rowsTotal: body.rowsTotal, dateFormatChoices: body.dateFormatChoices)
        case .unauthorized: throw ImportError.signedOut
        case .forbidden: throw ImportError.forbidden
        case .notFound: throw ImportError.notFound
        default: throw ImportError.server(status: 0)
        }
    }

    public func answer(
        _ id: UUID, dateFormat: String?, targets: [String: ImportTarget]?, idempotencyKey: String
    ) async throws -> ImportBatch {
        let body = Components.Schemas.ImportAnswers(
            dateFormat: dateFormat,
            targets: targets.map { .init(additionalProperties: $0.mapValues(\.wire)) })
        let output = try await client.answerImport(
            path: .init(importId: Wire.pathId(id)), headers: .init(idempotencyKey: idempotencyKey),
            body: .json(body))
        switch output {
        case .ok(let ok): return try Self.batch(ok.body.json)
        case .unauthorized: throw ImportError.signedOut
        case .forbidden: throw ImportError.forbidden
        case .notFound: throw ImportError.notFound
        case .conflict(let c): throw ImportError.conflict(code: Self.code(try? c.body.json))
        default: throw ImportError.server(status: 0)
        }
    }

    public func commit(
        _ id: UUID, force: Bool, names: [String: String], keepHoldings: Bool, idempotencyKey: String
    ) async throws -> ImportBatch {
        // Left out when unused: a server older than API 0.6.1 (names) or 0.8.0 refuses the keys.
        let body = Components.Schemas.CommitIn(
            force: force, names: names.isEmpty ? nil : .init(additionalProperties: names),
            includePositions: keepHoldings ? true : nil)
        let output = try await client.commitImport(
            path: .init(importId: Wire.pathId(id)), headers: .init(idempotencyKey: idempotencyKey),
            body: .json(body))
        switch output {
        case .ok(let ok): return try Self.batch(ok.body.json)
        case .unauthorized: throw ImportError.signedOut
        case .forbidden: throw ImportError.forbidden
        case .notFound: throw ImportError.notFound
        case .conflict(let c): throw ImportError.conflict(code: Self.code(try? c.body.json))
        default: throw ImportError.server(status: 0)
        }
    }

    public func undo(_ id: UUID, idempotencyKey: String) async throws -> ImportBatch {
        let output = try await client.undoImport(
            path: .init(importId: Wire.pathId(id)), headers: .init(idempotencyKey: idempotencyKey))
        switch output {
        case .ok(let ok): return try Self.batch(ok.body.json)
        case .unauthorized: throw ImportError.signedOut
        case .forbidden: throw ImportError.forbidden
        case .notFound: throw ImportError.notFound
        case .conflict(let c): throw ImportError.conflict(code: Self.code(try? c.body.json))
        default: throw ImportError.server(status: 0)
        }
    }

    public func discard(_ id: UUID, idempotencyKey: String) async throws -> ImportBatch {
        let output = try await client.discardImport(
            path: .init(importId: Wire.pathId(id)), headers: .init(idempotencyKey: idempotencyKey))
        switch output {
        case .ok(let ok): return try Self.batch(ok.body.json)
        case .unauthorized: throw ImportError.signedOut
        case .forbidden: throw ImportError.forbidden
        case .notFound: throw ImportError.notFound
        case .conflict(let c): throw ImportError.conflict(code: Self.code(try? c.body.json))
        default: throw ImportError.server(status: 0)
        }
    }

    public func readWithClaude(_ id: UUID, idempotencyKey: String) async throws -> ImportBatch {
        let output = try await client.extractImportWithClaude(
            path: .init(importId: Wire.pathId(id)), headers: .init(idempotencyKey: idempotencyKey))
        switch output {
        case .ok(let ok): return try Self.batch(ok.body.json)
        case .unauthorized: throw ImportError.signedOut
        case .forbidden: throw ImportError.forbidden
        case .notFound: throw ImportError.notFound
        case .conflict(let c): throw ImportError.conflict(code: Self.code(try? c.body.json))
        case .serviceUnavailable: throw ImportError.conflict(code: "claude_unavailable")
        default: throw ImportError.server(status: 0)
        }
    }

    public func addBalance(account: UUID, amount: Money, on day: Date, idempotencyKey: String) async throws {
        let body = Components.Schemas.BalanceIn(
            amount: .init(amount: amount.decimalString, currency: amount.currency), on: Wire.dayString(day))
        let output = try await client.addManualBalance(
            path: .init(accountId: Wire.pathId(account)), headers: .init(idempotencyKey: idempotencyKey),
            body: .json(body))
        switch output {
        case .created: return
        case .unauthorized: throw ImportError.signedOut
        case .forbidden: throw ImportError.forbidden
        case .notFound: throw ImportError.notFound
        case .conflict(let c): throw ImportError.conflict(code: Self.code(try? c.body.json))
        default: throw ImportError.server(status: 0)
        }
    }

    // MARK: mapping

    static func code(_ problem: Components.Schemas.Problem?) -> String { problem?.code ?? "conflict" }

    static func batch(_ b: Components.Schemas.ImportOut) throws -> ImportBatch {
        guard let batch = map(b) else { throw ImportError.server(status: 200) }
        return batch
    }

    static func map(_ b: Components.Schemas.ImportOut) -> ImportBatch? {
        guard let id = Wire.uuid(b.id), let status = ImportStatus(rawValue: b.status.rawValue) else { return nil }
        return ImportBatch(
            id: id, status: status, needs: b.needs.flatMap { ImportNeed(rawValue: $0.rawValue) },
            format: b.format.rawValue, documentId: b.documentId.flatMap(Wire.uuid),
            periodFrom: b.periodFrom.flatMap(Wire.day), periodTo: b.periodTo.flatMap(Wire.day),
            counts: b.counts.additionalProperties, checksOk: b.checksOk, errorCode: b.errorCode,
            createdAt: b.createdAt, committedAt: b.committedAt, undoneAt: b.undoneAt)
    }

    static func map(_ a: Components.Schemas.ImportAccountOut) -> ImportAccountPreview {
        let failed = a.checks.additionalProperties.filter { $0.value.verdict.rawValue == "fail" }.map(\.key).sorted()
        return ImportAccountPreview(
            key: a.key, name: a.name, kind: a.kind, currency: a.currency, mask: a.mask,
            target: ImportTarget(wire: a.target), opening: LiveConnectivityAPI.money(a.opening),
            closing: LiveConnectivityAPI.money(a.closing), closingOn: a.closingOn.flatMap(Wire.day),
            checksOk: a.checksOk, failedChecks: failed)
    }

    static func map(_ r: Components.Schemas.ImportRowOut) -> ImportRow? {
        guard let day = Wire.day(r.postedOn), let amount = LiveConnectivityAPI.money(r.amount) else { return nil }
        return ImportRow(
            index: r.index, account: r.account, postedOn: day, amount: amount, description: r.description,
            balanceAfter: LiveConnectivityAPI.money(r.balanceAfter), flagged: r.flagged)
    }
}

extension Wire {
    /// A calendar day (midnight UTC) as the API's `YYYY-MM-DD`.
    static func dayString(_ day: Date) -> String {
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = TimeZone(identifier: "UTC") ?? .gmt
        let c = cal.dateComponents([.year, .month, .day], from: day)
        return String(format: "%04d-%02d-%02d", c.year ?? 0, c.month ?? 0, c.day ?? 0)
    }
}

/// `POST /v1/documents` as multipart/form-data, sent directly with URLSession rather than through
/// the generated client: statements run up to 20 MB, and the auth middleware buffers request
/// bodies (up to 1 MiB) so it can resend them after a token refresh. This sends the file from
/// memory once, and once more only if the token had to be renewed. Never logs the file, its
/// name or the response.
public struct StatementUploader: Sendable {
    private let environment: APIEnvironment
    private let tokens: any AccessTokenProvider
    private let session: URLSession

    public init(environment: APIEnvironment, tokens: any AccessTokenProvider, session: URLSession = .dgDefault) {
        self.environment = environment
        self.tokens = tokens
        self.session = session
    }

    public func upload(_ file: StatementFile, account: UUID?, idempotencyKey: String) async throws -> UUID {
        guard file.data.count <= StatementFile.maxBytes else { throw ImportError.tooLarge }
        guard let token = await tokens.accessToken() else { throw ImportError.signedOut }
        let boundary = "dg-\(UUID().uuidString)"
        let body = Self.multipart(file, account: account, boundary: boundary)
        var (data, status) = try await send(body, boundary: boundary, token: token, key: idempotencyKey)
        if status == 401 {
            guard let renewed = await tokens.renewAccessToken(rejected: token) else { throw ImportError.signedOut }
            (data, status) = try await send(body, boundary: boundary, token: renewed, key: idempotencyKey)
        }
        guard status == 200 || status == 202 else { throw Self.error(status: status, body: data) }
        return try JSONDecoder().decode(CreatedImport.self, from: data).id
    }

    static func error(status: Int, body: Data) -> ImportError {
        switch status {
        case 401: .signedOut
        case 403: .forbidden
        case 409: .conflict(code: problemCode(body) ?? "conflict")
        case 413: .tooLarge
        case 422: .invalid(code: problemCode(body) ?? "invalid_input")
        case 429: .tooManyRequests
        case 503: .unavailable
        default: .server(status: status)
        }
    }

    private func send(_ body: Data, boundary: String, token: String, key: String) async throws -> (Data, Int) {
        var request = URLRequest(url: environment.baseURL.appending(path: "v1/documents"))
        request.httpMethod = "POST"
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        request.setValue(key, forHTTPHeaderField: "Idempotency-Key")
        request.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        request.timeoutInterval = 120
        let (data, response) = try await session.upload(for: request, from: body)
        return (data, (response as? HTTPURLResponse)?.statusCode ?? 0)
    }

    static func multipart(_ file: StatementFile, account: UUID?, boundary: String) -> Data {
        var out = Data()
        func line(_ text: String) { out.append(Data((text + "\r\n").utf8)) }
        func field(_ name: String, _ value: String) {
            line("--\(boundary)")
            line("Content-Disposition: form-data; name=\"\(name)\"")
            line("")
            line(value)
        }
        field("captured_via", file.source.rawValue)
        if let account { field("account_id", account.uuidString.lowercased()) }
        line("--\(boundary)")
        // The server reads only the bytes; the file's own name (often an account number) stays here.
        line("Content-Disposition: form-data; name=\"file\"; filename=\"statement.\(file.fileExtension)\"")
        line("Content-Type: application/octet-stream")
        line("")
        out.append(file.data)
        line("")
        line("--\(boundary)--")
        return out
    }

    static func problemCode(_ data: Data) -> String? {
        (try? JSONDecoder().decode(ProblemCode.self, from: data))?.code
    }
}

private struct CreatedImport: Decodable { let id: UUID }

private struct ProblemCode: Decodable { let code: String? }
