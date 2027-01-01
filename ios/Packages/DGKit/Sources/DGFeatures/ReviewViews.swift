import DGDesign
import DGModels
import SwiftUI

// Review (FR-440, spec M1.8 §3.8). Swipe right accepts, swipe left changes. The same two choices
// are always there as buttons, for VoiceOver, Switch Control and anyone who doesn't swipe.

struct ReviewActions {
    /// Keep the card's category; the flag is "always".
    var accept: (ReviewCard, Bool) -> Void = { _, _ in }
    /// Choose another category; the flag is "always".
    var change: (ReviewCard, Bool) -> Void = { _, _ in }
    var later: (ReviewCard) -> Void = { _ in }
    var confirm: (ReviewCandidate, ReviewCard) -> Void = { _, _ in }
    var notTransfer: (ReviewCard) -> Void = { _ in }
}

struct ReviewView: View {
    let cards: [ReviewCard]
    let transactionCount: Int
    let categories: [LedgerCategory]
    let accounts: [UUID: String]
    var isLoading = false
    var isBusy = false
    var isOffline = false
    var message: String?
    var actions = ReviewActions()

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: DGSpace.l) {
                if isOffline { OfflineBanner() }
                if let message {
                    Text(message).font(.footnote).foregroundStyle(DGColor.negative)
                }
                if let card = cards.first {
                    Text(Self.progress(cards: cards.count, transactions: transactionCount))
                        .font(.footnote).foregroundStyle(DGColor.ink2)
                    ReviewCardView(
                        card: card, category: categories.first { $0.id == card.categoryId }?.name,
                        accounts: accounts, isBusy: isBusy, actions: actions
                    )
                    .id(card.id)  // a new card starts in the middle, with "always" off
                } else if isLoading {
                    ProgressView().frame(maxWidth: .infinity)
                } else {
                    DGEmptyState(
                        symbol: "checkmark.circle", title: "Nothing to review",
                        message: "New transactions that need you appear here.")
                }
            }
            .padding(DGSpace.l)
        }
        .background(DGColor.bg)
        .navigationTitle("Review")
    }

    static func progress(cards: Int, transactions: Int) -> String {
        let left = cards == 1 ? String(localized: "1 card") : String(localized: "\(cards) cards")
        return String(localized: "\(left) left, \(LedgerWords.count(transactions))")
    }
}

struct ReviewCardView: View {
    let card: ReviewCard
    /// The suggested category's name, if there is one.
    let category: String?
    let accounts: [UUID: String]
    var isBusy = false
    var actions = ReviewActions()

    @State private var always = false
    @State private var shift: CGFloat = 0

    /// How far a swipe has to go before it counts.
    static let threshold: CGFloat = 110

    var body: some View {
        DGCard {
            VStack(alignment: .leading, spacing: DGSpace.m) {
                header
                Divider()
                if card.kind == .transfer { candidates } else { samples }
                if card.kind != .transfer, card.merchantKey != nil {
                    Toggle("Always do this for \(card.title)", isOn: $always).font(.subheadline)
                }
                buttons
            }
        }
        .overlay(alignment: shift > 0 ? .topLeading : .topTrailing) { hint }
        .offset(x: shift)
        .rotationEffect(.degrees(Double(shift) / 40))
        .gesture(swipe)
        .disabled(isBusy)
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: DGSpace.xs) {
            Text(Self.heading(card)).font(.caption.weight(.medium)).foregroundStyle(DGColor.ink2)
            Text(card.title).font(.title3.weight(.semibold)).foregroundStyle(DGColor.ink)
            ViewThatFits(in: .horizontal) {
                HStack(alignment: .firstTextBaseline) { total }
                VStack(alignment: .leading, spacing: DGSpace.xs) { total }
            }
            if let category {
                Label(category, systemImage: "tag").font(.headline).foregroundStyle(DGColor.accent)
            }
        }
        .accessibilityElement(children: .combine)
    }

    @ViewBuilder private var total: some View {
        Text(card.total.formatted()).font(.dgFigure).foregroundStyle(DGColor.ink)
        if card.count > 1 {
            Text(LedgerWords.count(card.count)).font(.footnote).foregroundStyle(DGColor.muted)
        }
    }

    private var samples: some View {
        VStack(alignment: .leading, spacing: DGSpace.s) {
            ForEach(card.samples) { ReviewSampleRow(transaction: $0, account: accounts[$0.accountId]) }
            if card.count > card.samples.count {
                Text("and \(card.count - card.samples.count) more").font(.caption).foregroundStyle(DGColor.muted)
            }
        }
    }

    private var candidates: some View {
        VStack(alignment: .leading, spacing: DGSpace.m) {
            ForEach(card.samples) { ReviewSampleRow(transaction: $0, account: accounts[$0.accountId]) }
            Text(card.candidates.count == 1 ? "Is this the other side?" : "Which one is the other side?")
                .font(.subheadline.weight(.medium)).foregroundStyle(DGColor.ink)
            ForEach(card.candidates) { candidate in
                ReviewSampleRow(transaction: candidate.other, account: accounts[candidate.other.accountId])
                if card.candidates.count > 1 {
                    Button("This one") { actions.confirm(candidate, card) }.buttonStyle(.bordered).font(.footnote)
                }
            }
        }
    }

    private var buttons: some View {
        VStack(spacing: DGSpace.s) {
            if let accept = acceptTitle {
                Button(action: swipedRight) { Text(accept).frame(maxWidth: .infinity) }
                    .buttonStyle(.borderedProminent)
                    .tint(DGColor.accent)
                    .foregroundStyle(DGColor.onAccent)
            }
            Button(action: swipedLeft) { Text(changeTitle).frame(maxWidth: .infinity) }
                .buttonStyle(.bordered)
            Button("Later") { actions.later(card) }.font(.footnote)
        }
        .tint(DGColor.accent)
    }

    // MARK: the two choices

    private var canAccept: Bool {
        card.kind == .transfer ? card.candidates.count == 1 : card.categoryId != nil
    }

    private var acceptTitle: String? {
        guard canAccept else { return nil }
        return card.kind == .transfer ? String(localized: "Link them") : String(localized: "Accept")
    }

    private var changeTitle: String {
        if card.kind == .transfer { return String(localized: "Not a transfer") }
        return card.categoryId == nil ? String(localized: "Choose a category") : String(localized: "Change")
    }

    private func swipedRight() {
        if card.kind == .transfer {
            if canAccept, let only = card.candidates.first { actions.confirm(only, card) }
        } else if canAccept {
            actions.accept(card, always)
        } else {
            actions.change(card, always)  // nothing to accept yet, so ask for the category
        }
    }

    private func swipedLeft() {
        if card.kind == .transfer { actions.notTransfer(card) } else { actions.change(card, always) }
    }

    private var swipe: some Gesture {
        DragGesture(minimumDistance: 24)
            .onChanged { drag in
                // Mostly vertical: the person is scrolling.
                guard abs(drag.translation.width) > abs(drag.translation.height) else { return }
                shift = drag.translation.width
            }
            .onEnded { drag in
                let far = abs(shift) >= Self.threshold
                let right = drag.translation.width > 0
                withAnimation(.snappy) { shift = 0 }
                guard far else { return }
                if right { swipedRight() } else { swipedLeft() }
            }
    }

    @ViewBuilder private var hint: some View {
        if abs(shift) > 24 {
            Text(shift > 0 ? acceptTitle ?? changeTitle : changeTitle)
                .font(.headline)
                .foregroundStyle(DGColor.onAccent)
                .padding(.horizontal, DGSpace.m)
                .padding(.vertical, DGSpace.s)
                .background(shift > 0 ? DGColor.accent : DGColor.ink2, in: Capsule())
                .opacity(min(1, abs(shift) / Self.threshold))
                .padding(DGSpace.m)
                .accessibilityHidden(true)
        }
    }

    static func heading(_ card: ReviewCard) -> String {
        switch card.kind {
        case .suggestion: String(localized: "Claude suggests")
        case .uncategorized: String(localized: "No category yet")
        case .check: String(localized: "Please check")
        case .transfer: String(localized: "Maybe a transfer")
        }
    }
}

struct ReviewSampleRow: View {
    let transaction: ReviewTransaction
    var account: String?

    var body: some View {
        TrailingRow {
            VStack(alignment: .leading, spacing: DGSpace.xs) {
                Text(transaction.description).font(.subheadline).foregroundStyle(DGColor.ink).lineLimit(2)
                Text(line).font(.caption).foregroundStyle(DGColor.muted)
            }
        } trailing: {
            Text(transaction.amount.formatted()).font(.footnote.monospacedDigit()).foregroundStyle(DGColor.ink)
        }
        .accessibilityElement(children: .combine)
    }

    private var line: String {
        let day = transaction.day.map(AccountDetailView.dayFormat.format) ?? String(localized: "Pending")
        return [day, account].compactMap { $0 }.joined(separator: " · ")
    }
}
