import Foundation
import LocalAuthentication

/// Face ID with no passcode fallback (spec M0.7 §11 decision 3): a shoulder-surfed passcode
/// cannot open the app. After a failure the user can try again or sign in with Apple again.
public struct BiometricGate: Sendable {
    public init() {}

    /// Re-lock after this long in the background (decision 4).
    public static let relockAfter: TimeInterval = 60
    /// While Plaid's screens are up, the bank may send the person to its own app to approve the
    /// sign-in. Locking removes the screen Plaid sits on and ends that sign-in, so allow longer.
    public static let relockAfterInBankSignIn: TimeInterval = 600

    public static func shouldRelock(away: TimeInterval, signingInToBank: Bool) -> Bool {
        away >= (signingInToBank ? relockAfterInBankSignIn : relockAfter)
    }

    public var isAvailable: Bool {
        LAContext().canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: nil)
    }

    /// Runs Face ID and returns the context to pass to the Keychain read.
    public func authenticate(reason: String) async throws -> LAContext {
        let context = LAContext()
        context.localizedFallbackTitle = ""  // hides "Enter Passcode"
        context.touchIDAuthenticationAllowableReuseDuration = 0
        try await context.evaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, localizedReason: reason)
        return context
    }
}
