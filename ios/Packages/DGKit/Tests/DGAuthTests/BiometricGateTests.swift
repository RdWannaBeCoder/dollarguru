import DGAuth
import Testing

@Suite struct BiometricGateTests {
    @Test func relocksAfterAMinuteInTheBackground() {
        #expect(!BiometricGate.shouldRelock(away: 59, signingInToBank: false))
        #expect(BiometricGate.shouldRelock(away: 60, signingInToBank: false))
    }

    /// Approving a sign-in in the bank's app can take more than a minute; it still has a limit.
    @Test func waitsLongerDuringABankSignIn() {
        #expect(!BiometricGate.shouldRelock(away: 599, signingInToBank: true))
        #expect(BiometricGate.shouldRelock(away: 600, signingInToBank: true))
    }
}
