import Foundation

/// Money is an integer count of minor units plus a currency (CLAUDE.md #1). There is no
/// initializer from Double or Float, and parsing a decimal string never passes through one.
public struct Money: Sendable, Hashable, Codable {
    public let minorUnits: Int64
    public let currency: String
    public let scale: Int  // the currency's minor units (2 for CAD, 0 for JPY)

    public init(minorUnits: Int64, currency: String, scale: Int) {
        precondition((0...4).contains(scale), "ISO 4217 minor units are 0–4")
        self.minorUnits = minorUnits
        self.currency = currency
        self.scale = scale
    }

    public enum ParseError: Error, Equatable {
        case malformed(String)
        case tooPrecise(String)
        case overflow(String)
    }

    /// Parse the API's decimal string ("-1234.50") exactly. More fractional digits than the
    /// currency allows is an error, never a silent rounding.
    public init(decimalString text: String, currency: String, scale: Int) throws(ParseError) {
        var s = Substring(text)
        var negative = false
        if s.first == "-" {
            negative = true
            s = s.dropFirst()
        }
        let parts = s.split(separator: ".", omittingEmptySubsequences: false)
        guard (1...2).contains(parts.count), let whole = parts.first, !whole.isEmpty,
            whole.allSatisfy(\.isASCIIDigit)
        else { throw .malformed(text) }
        var fraction = parts.count == 2 ? String(parts[1]) : ""
        guard fraction.allSatisfy(\.isASCIIDigit), parts.count == 1 || !fraction.isEmpty else {
            throw .malformed(text)
        }
        while fraction.count > scale, fraction.last == "0" { fraction.removeLast() }
        guard fraction.count <= scale else { throw .tooPrecise(text) }
        fraction += String(repeating: "0", count: scale - fraction.count)
        guard let value = Int64(String(whole) + fraction) else { throw .overflow(text) }
        self.init(minorUnits: negative ? -value : value, currency: currency, scale: scale)
    }

    /// The exact decimal string, e.g. "-1234.50".
    public var decimalString: String {
        let magnitude = minorUnits.magnitude
        let sign = minorUnits < 0 ? "-" : ""
        guard scale > 0 else { return sign + String(magnitude) }
        var digits = String(magnitude)
        if digits.count <= scale { digits = String(repeating: "0", count: scale - digits.count + 1) + digits }
        let split = digits.index(digits.endIndex, offsetBy: -scale)
        return sign + String(digits[..<split]) + "." + String(digits[split...])
    }

    /// Exact Decimal value for display formatting (Decimal is base-10, not binary floating point).
    public var decimal: Decimal {
        Decimal(sign: minorUnits < 0 ? .minus : .plus, exponent: -scale, significand: Decimal(minorUnits.magnitude))
    }
}

extension Character {
    var isASCIIDigit: Bool { isASCII && isNumber }
}
