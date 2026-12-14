import SwiftUI
import UIKit

/// An sRGB colour from 0–255 components, as written in tokens.json.
public struct RGB: Sendable, Equatable {
    public let red: Int
    public let green: Int
    public let blue: Int

    public static func rgb(red: Int, green: Int, blue: Int) -> RGB {
        RGB(red: red, green: green, blue: blue)
    }

    var uiColor: UIColor {
        UIColor(
            red: CGFloat(red) / 255, green: CGFloat(green) / 255, blue: CGFloat(blue) / 255,
            alpha: 1)
    }

    /// WCAG 2.x relative luminance.
    public var luminance: Double {
        func channel(_ value: Int) -> Double {
            let c = Double(value) / 255
            return c <= 0.03928 ? c / 12.92 : pow((c + 0.055) / 1.055, 2.4)
        }
        return 0.2126 * channel(red) + 0.7152 * channel(green) + 0.0722 * channel(blue)
    }

    public static func contrast(_ a: RGB, _ b: RGB) -> Double {
        let (hi, lo) = a.luminance > b.luminance ? (a.luminance, b.luminance) : (b.luminance, a.luminance)
        return (hi + 0.05) / (lo + 0.05)
    }
}

extension Color {
    /// A colour that follows the system appearance.
    public static func dynamic(light: RGB, dark: RGB) -> Color {
        Color(
            uiColor: UIColor { traits in
                traits.userInterfaceStyle == .dark ? dark.uiColor : light.uiColor
            })
    }
}
