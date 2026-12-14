import SwiftUI

/// The PRD's white card on the warm background.
public struct DGCard<Content: View>: View {
    private let content: Content

    public init(@ViewBuilder content: () -> Content) {
        self.content = content()
    }

    public var body: some View {
        content
            .padding(DGSpace.l)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(DGColor.paper, in: RoundedRectangle(cornerRadius: DGRadius.card))
            .overlay(
                RoundedRectangle(cornerRadius: DGRadius.card).strokeBorder(DGColor.line, lineWidth: 1)
            )
    }
}

/// An empty state that says what will appear here and when.
public struct DGEmptyState: View {
    private let symbol: String
    private let title: LocalizedStringKey
    private let message: LocalizedStringKey

    public init(symbol: String, title: LocalizedStringKey, message: LocalizedStringKey) {
        self.symbol = symbol
        self.title = title
        self.message = message
    }

    public var body: some View {
        DGCard {
            VStack(alignment: .leading, spacing: DGSpace.s) {
                Image(systemName: symbol)
                    .font(.title2)
                    .foregroundStyle(DGColor.accent)
                    .accessibilityHidden(true)
                Text(title).font(.headline).foregroundStyle(DGColor.ink)
                Text(message).font(.subheadline).foregroundStyle(DGColor.ink2)
            }
        }
        .accessibilityElement(children: .combine)
    }
}

/// Figures use SF Mono with tabular digits, as in the PRD screens.
extension Font {
    public static let dgFigure = Font.system(.title, design: .monospaced).monospacedDigit().weight(.semibold)
    public static let dgFigureSmall = Font.system(.body, design: .monospaced).monospacedDigit()
}

/// A full-screen cover that hides balances in the app switcher and while locked (docs/06).
public struct DGPrivacyCover: View {
    public init() {}

    public var body: some View {
        ZStack {
            DGColor.bg.ignoresSafeArea()
            VStack(spacing: DGSpace.m) {
                Image(systemName: "lock.fill").font(.largeTitle).foregroundStyle(DGColor.accent)
                Text("DollarGuru").font(.title2.weight(.semibold)).foregroundStyle(DGColor.ink)
            }
        }
        .accessibilityLabel(Text("DollarGuru is locked"))
    }
}
