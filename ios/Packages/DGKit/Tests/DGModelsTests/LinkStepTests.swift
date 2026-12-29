import DGModels
import Testing

@Suite struct LinkStepTests {
    @Test(arguments: [
        ("submitMFA", "SUBMIT_MFA"), ("SUBMIT_MFA", "SUBMIT_MFA"), ("closeOAuth", "CLOSE_OAUTH"),
        ("requires_code", "REQUIRES_CODE"), ("mfa", "MFA"),
    ])
    func namesUsePlaidsSpelling(raw: String, code: String) {
        #expect(LinkStep.code(raw) == code)
    }

    @Test(arguments: ["my bank password", "alex@example.com", "", "é", String(repeating: "A", count: 65)])
    func freeTextIsDropped(raw: String) {
        #expect(LinkStep.code(raw) == nil)
    }
}
