import DGDesign
import Testing

@Suite struct ContrastTests {
    @Test func wcagFormulaMatchesKnownValues() {
        let black = RGB.rgb(red: 0, green: 0, blue: 0)
        let white = RGB.rgb(red: 255, green: 255, blue: 255)
        #expect(abs(RGB.contrast(black, white) - 21) < 0.01)
        #expect(abs(RGB.contrast(white, white) - 1) < 0.0001)
    }

    @Test func prdInkOnPaperPassesAA() {
        // tokens.json pairs are checked in CI by ios/tools/gen_tokens.py --check; this pins the math.
        let ink = RGB.rgb(red: 0x18, green: 0x21, blue: 0x2B)
        let paper = RGB.rgb(red: 255, green: 255, blue: 255)
        #expect(RGB.contrast(ink, paper) >= 4.5)
    }
}
