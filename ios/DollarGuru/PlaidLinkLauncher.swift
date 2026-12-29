import DGModels
@preconcurrency import LinkKit
import Synchronization
import UIKit

/// Opens Plaid Link (LinkKit 6.5.10, pinned in project.yml) over the top screen and returns what
/// it reported (spec M1.3 §7). Only the public token, institution, account ids, names, last digits
/// and diagnostic codes leave Link; the person's bank credentials stay inside Plaid's own screens. DGKit sees
/// only the `LinkLauncher` protocol, so its tests and previews never load Plaid's SDK.
@MainActor
final class PlaidLinkLauncher: LinkLauncher {
    /// LinkKit's handler must stay alive while Link is on screen.
    private var handler: (any Handler)?

    func open(linkToken: String, onStep: @escaping @MainActor @Sendable (LinkStep) -> Void) async -> LinkOutcome {
        defer { handler = nil }
        return await withCheckedContinuation { (continuation: CheckedContinuation<LinkOutcome, Never>) in
            let once = Once(continuation)
            var config = LinkTokenConfiguration(token: linkToken) { @Sendable success in
                once.resume(Self.outcome(success))
            }
            config.onExit = { @Sendable linkExit in once.resume(Self.outcome(linkExit)) }
            config.onEvent = { @Sendable event in
                let step = Self.step(event)
                Task { @MainActor in onStep(step) }
            }
            switch Plaid.create(config) {
            case .failure:
                once.resume(.exit(errorCode: "LINK_CONFIGURATION_ERROR", exitStatus: nil))
            case .success(let created):
                guard let presenter = Self.presenter() else {
                    once.resume(.exit(errorCode: "LINK_NO_WINDOW", exitStatus: nil))
                    return
                }
                handler = created
                created.open(presentUsing: .viewController(presenter))
            }
        }
    }

    // MARK: mapping (no credentials, no full account numbers)

    nonisolated static func outcome(_ success: LinkSuccess) -> LinkOutcome {
        let meta = success.metadata
        return .success(
            publicToken: success.publicToken,
            institution: .init(id: meta.institution.id, name: meta.institution.name),
            accounts: meta.accounts.map { .init(id: $0.id, name: $0.name, mask: $0.mask) })
    }

    nonisolated static func outcome(_ linkExit: LinkExit) -> LinkOutcome {
        let meta = linkExit.metadata
        return .exit(
            errorCode: code(linkExit.error),
            exitStatus: meta.status.flatMap { LinkStep.code("\($0)")?.lowercased() },
            details: .init(
                sessionId: meta.linkSessionID, requestId: meta.requestID, institutionId: meta.institution?.id))
    }

    /// Codes only: the metadata also holds what the person searched for and picked, and it stays here.
    nonisolated static func step(_ event: LinkEvent) -> LinkStep {
        let meta = event.metadata
        return LinkStep(
            name: LinkStep.code("\(event.eventName)") ?? "UNKNOWN", at: meta.timestamp,
            view: meta.viewName.flatMap { LinkStep.code("\($0)") }, errorCode: meta.errorCode.map { code($0) },
            mfaType: meta.mfaType.flatMap { LinkStep.code("\($0)") }, sessionId: meta.linkSessionID)
    }

    /// Plaid's own error code (`ITEM_LOGIN_REQUIRED`…): from the error's JSON when it carries one,
    /// else from LinkKit's typed error. The first Scotiabank attempt (2026-12-29) had a typed error
    /// without a code in its JSON, and was recorded only as `LINK_ERROR`. The message isn't sent.
    nonisolated static func code(_ error: ExitError?) -> String? {
        guard let error else { return nil }
        return LinkStep.code(jsonCode(error.errorJSON)) ?? code(error.errorCode)
    }

    nonisolated static func code(_ error: ExitErrorCode) -> String {
        switch error {
        case .itemError(let item): code(item)
        case .institutionError(let institution): code(institution)
        case .apiError(let api): code(api)
        case .invalidInput: "INVALID_INPUT"
        case .invalidRequest: "INVALID_REQUEST"
        case .rateLimitExceeded: "RATE_LIMIT_EXCEEDED"
        case .internal: "LINK_INTERNAL_ERROR"  // its text is LinkKit's own message: not sent
        case .unknown(let type, let code): LinkStep.code(code) ?? LinkStep.code(type) ?? "LINK_ERROR"
        default: "LINK_ERROR"
        }
    }

    nonisolated private static func code(_ error: InstitutionErrorCode) -> String {
        switch error {
        case .institutionDown: "INSTITUTION_DOWN"
        case .institutionNotResponding: "INSTITUTION_NOT_RESPONDING"
        case .institutionNotAvailable: "INSTITUTION_NOT_AVAILABLE"
        case .institutionNoLongerSupported: "INSTITUTION_NO_LONGER_SUPPORTED"
        case .unknown(let raw): LinkStep.code(raw) ?? "INSTITUTION_ERROR"
        default: "INSTITUTION_ERROR"
        }
    }

    nonisolated private static func code(_ error: ApiErrorCode) -> String {
        switch error {
        case .internalServerError: "INTERNAL_SERVER_ERROR"
        case .plannedMaintenance: "PLANNED_MAINTENANCE"
        case .unknown(let raw): LinkStep.code(raw) ?? "API_ERROR"
        default: "API_ERROR"
        }
    }

    // One flat list of codes. swiftlint:disable:next cyclomatic_complexity
    nonisolated private static func code(_ error: ItemErrorCode) -> String {
        switch error {
        case .insufficientCredentials: "INSUFFICIENT_CREDENTIALS"
        case .invalidCredentials: "INVALID_CREDENTIALS"
        case .invalidMfa: "INVALID_MFA"
        case .invalidSendMethod: "INVALID_SEND_METHOD"
        case .invalidUpdatedUsername: "INVALID_UPDATED_USERNAME"
        case .itemLocked: "ITEM_LOCKED"
        case .itemLoginRequired: "ITEM_LOGIN_REQUIRED"
        case .itemNoError: "ITEM_NO_ERROR"
        case .itemNotSupported: "ITEM_NOT_SUPPORTED"
        case .incorrectDepositAmounts: "INCORRECT_DEPOSIT_AMOUNTS"
        case .userSetupRequired: "USER_SETUP_REQUIRED"
        case .mfaNotSupported: "MFA_NOT_SUPPORTED"
        case .noAccounts: "NO_ACCOUNTS"
        case .noAuthAccounts: "NO_AUTH_ACCOUNTS"
        case .noInvestmentAccounts: "NO_INVESTMENT_ACCOUNTS"
        case .noLiabilityAccounts: "NO_LIABILITY_ACCOUNTS"
        case .productNotReady: "PRODUCT_NOT_READY"
        case .productsNotSupported: "PRODUCTS_NOT_SUPPORTED"
        case .instantMatchFailed: "INSTANT_MATCH_FAILED"
        case .unknown(let raw): LinkStep.code(raw) ?? "ITEM_ERROR"
        default: "ITEM_ERROR"
        }
    }

    nonisolated static func jsonCode(_ json: String?) -> String? {
        guard let data = json?.data(using: .utf8),
            let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return nil }
        return (object["error_code"] ?? object["errorCode"]) as? String
    }

    /// The screen on top (the Connect sheet), which Link presents over.
    static func presenter() -> UIViewController? {
        let scene = UIApplication.shared.connectedScenes
            .compactMap { $0 as? UIWindowScene }
            .first { $0.activationState == .foregroundActive }
        var top = scene?.keyWindow?.rootViewController
        while let presented = top?.presentedViewController { top = presented }
        return top
    }
}

/// Resumes the continuation exactly once, whichever of Link's callbacks (or a setup failure)
/// comes first.
private final class Once: Sendable {
    private let slot: Mutex<CheckedContinuation<LinkOutcome, Never>?>

    init(_ continuation: CheckedContinuation<LinkOutcome, Never>) {
        slot = Mutex(continuation)
    }

    func resume(_ outcome: LinkOutcome) {
        let pending = slot.withLock { value -> CheckedContinuation<LinkOutcome, Never>? in
            let current = value
            value = nil
            return current
        }
        pending?.resume(returning: outcome)
    }
}
