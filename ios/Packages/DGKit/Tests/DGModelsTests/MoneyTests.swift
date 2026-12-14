import DGModels
import Foundation
import Testing

@Suite struct MoneyTests {
    @Test(arguments: [
        ("0", 0), ("12.5", 1250), ("12.50", 1250), ("-1234.56", -123456), ("7500", 750000),
        ("0.01", 1), ("26025.000", 2602500),
    ])
    func parsesExactly(text: String, minor: Int64) throws {
        let m = try Money(decimalString: text, currency: "CAD", scale: 2)
        #expect(m.minorUnits == minor)
    }

    @Test func roundTripsThroughTheDecimalString() throws {
        for text in ["0.00", "-0.05", "1234567.89", "-26025.00"] {
            #expect(try Money(decimalString: text, currency: "CAD", scale: 2).decimalString == text)
        }
        #expect(try Money(decimalString: "500", currency: "JPY", scale: 0).decimalString == "500")
    }

    @Test(arguments: ["", "-", "1.", ".5", "1.2.3", "1e3", "١٢", " 1", "1,000", "NaN"])
    func refusesMalformedText(text: String) {
        #expect(throws: Money.ParseError.self) { try Money(decimalString: text, currency: "CAD", scale: 2) }
    }

    @Test func neverRoundsSilently() {
        #expect(throws: Money.ParseError.tooPrecise("0.005")) {
            try Money(decimalString: "0.005", currency: "CAD", scale: 2)
        }
    }

    @Test func decimalValueIsExact() throws {
        let m = try Money(decimalString: "0.10", currency: "CAD", scale: 2)
        #expect(m.decimal == Decimal(string: "0.10"))
    }

    @Test func ratesParseAsDecimalNotDouble() {
        #expect(FxRate.parseRate("1.3712000000") == Decimal(string: "1.3712"))
        #expect(FxRate.parseRate("1e5") == nil)
        #expect(FxRate.parseRate("-1.0") == nil)
    }
}
