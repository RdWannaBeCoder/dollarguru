import DGModels
import Foundation
import HTTPTypes
import OpenAPIRuntime

/// Turns every refusal of a transactions or budgets call into a `LedgerError` that carries the server's code
/// and reason, in one place instead of a switch per operation. It sits outside the sign-in
/// middleware, so a 401 arrives here only when renewing the token didn't help.
struct LedgerErrorMiddleware: ClientMiddleware {
    static let operations: Set<String> = [
        "searchTransactions", "getTransaction", "getTransactionHistory", "editTransaction", "bulkEditTransactions",
        "addManualTransaction", "searchMerchants", "linkTransfer", "confirmTransfer", "unlinkTransfer",
        "getReviewQueue", "decideReview", "listRules", "createRule", "updateRule", "previewRule", "orderRules",
        "listCategories", "createCategory", "updateCategory", "listEdits", "undoEdit",
        "getClaudeCategoriesConsent", "setClaudeCategoriesConsent", "listAiExclusions", "setAccountAiExclusion",
        "listBudgets", "createBudget", "getBudget", "updateBudget", "changeBudgetPlan", "listBudgetPeriods",
        "listBudgetTransactions", "pickBudgetTransaction", "resetBudgetTransaction", "getBudgetSuggestions",
        "listTransactionBudgets",
    ]

    func intercept(
        _ request: HTTPRequest,
        body: HTTPBody?,
        baseURL: URL,
        operationID: String,
        next: @Sendable (HTTPRequest, HTTPBody?, URL) async throws -> (HTTPResponse, HTTPBody?)
    ) async throws -> (HTTPResponse, HTTPBody?) {
        let (response, answer) = try await next(request, body, baseURL)
        guard Self.operations.contains(operationID), response.status.code >= 400 else { return (response, answer) }
        var problem: Problem?
        if let answer, let data = try? await Data(collecting: answer, upTo: 1 << 16) {
            problem = try? JSONDecoder().decode(Problem.self, from: data)
        }
        throw Self.error(status: response.status.code, problem: problem)
    }

    struct Problem: Decodable {
        let code: String
        let message: String
    }

    static func error(status: Int, problem: Problem?) -> LedgerError {
        switch status {
        case 401: .signedOut
        case 403: .forbidden
        case 404: .notFound
        case 409: .conflict(code: problem?.code ?? "conflict", message: problem?.message ?? "")
        case 422: .invalid(message: problem?.message ?? "")
        default: .server(status: status)
        }
    }

    /// Run one call and throw only `LedgerError`s: the runtime wraps what a middleware or the
    /// network throws in its own `ClientError`.
    static func calling<T: Sendable>(_ work: () async throws -> T) async throws -> T {
        do {
            return try await work()
        } catch let error as ClientError {
            switch error.underlyingError {
            case let known as LedgerError: throw known
            case let network as URLError where network.code == .cancelled: throw CancellationError()
            case is URLError: throw LedgerError.unreachable
            case is CancellationError: throw CancellationError()
            default: throw LedgerError.server(status: error.response?.status.code ?? 0)
            }
        }
    }
}
