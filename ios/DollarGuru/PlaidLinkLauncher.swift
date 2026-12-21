import DGModels
@preconcurrency import LinkKit
import Synchronization
import UIKit

/// Opens Plaid Link (LinkKit 6.5.10, pinned in project.yml) over the top screen and returns what
/// it reported (spec M1.3 §7). Only the public token, institution, account ids, names and last
/// digits leave Link; the person's bank credentials stay inside Plaid's own screens. DGKit sees
/// only the `LinkLauncher` protocol, so its tests and previews never load Plaid's SDK.
@MainActor
final class PlaidLinkLauncher: LinkLauncher {
    /// LinkKit's handler must stay alive while Link is on screen.
    private var handler: (any Handler)?

    func open(linkToken: String) async -> LinkOutcome {
        defer { handler = nil }
        return await withCheckedContinuation { (continuation: CheckedContinuation<LinkOutcome, Never>) in
            let once = Once(continuation)
            var config = LinkTokenConfiguration(token: linkToken) { @Sendable success in
                once.resume(Self.outcome(success))
            }
            config.onExit = { @Sendable linkExit in once.resume(Self.outcome(linkExit)) }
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
        .exit(errorCode: code(linkExit.error), exitStatus: linkExit.metadata.status.map { "\($0)" })
    }

    /// Plaid's own error code (`ITEM_LOGIN_REQUIRED`…), read from the error's JSON, which carries
    /// it verbatim. The server matches it to plain words; the message itself isn't sent.
    nonisolated static func code(_ error: ExitError?) -> String? {
        guard let error else { return nil }
        if let code = jsonCode(error.errorJSON) { return code }
        if case .unknown(_, let code) = error.errorCode { return code }
        return "LINK_ERROR"
    }

    nonisolated static func jsonCode(_ json: String?) -> String? {
        guard let data = json?.data(using: .utf8),
            let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return nil }
        return object["error_code"] as? String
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
