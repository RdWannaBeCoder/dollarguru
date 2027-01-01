import Foundation

// The investment side of a statement import (spec M1.4 §3.5, §3.6). Everything here was copied from
// the statement and checked by the server; the app shows it and never calculates a value.

/// What a row on an investment account is. Only some of it enters the ledger.
public struct ImportActivity: Sendable, Codable, Hashable, Identifiable {
    /// The row's index in the preview.
    public var index: Int
    /// "contribution", "buy", "dividend", ...
    public var kind: String
    /// False: it happens inside the account and becomes no transaction.
    public var entersLedger: Bool
    /// A purchase the person marked as paid from outside the account.
    public var fromOutside: Bool

    public var id: Int { index }
    public var isPurchase: Bool { kind == "buy" }

    public init(index: Int, kind: String, entersLedger: Bool, fromOutside: Bool = false) {
        self.index = index
        self.kind = kind
        self.entersLedger = entersLedger
        self.fromOutside = fromOutside
    }
}

public struct ImportPosition: Sendable, Codable, Hashable {
    public var account: String
    public var name: String
    public var symbol: String?
    /// Exact decimals as printed ("100.123"); never a floating-point number.
    public var units: String?
    public var price: String?
    public var value: Money?
    public var asOf: Date?
    public var bookCost: Money?
    /// A statement check fails on it.
    public var flagged: Bool

    public init(
        account: String, name: String, symbol: String? = nil, units: String? = nil, price: String? = nil,
        value: Money? = nil, asOf: Date? = nil, bookCost: Money? = nil, flagged: Bool = false
    ) {
        self.account = account
        self.name = name
        self.symbol = symbol
        self.units = units
        self.price = price
        self.value = value
        self.asOf = asOf
        self.bookCost = bookCost
        self.flagged = flagged
    }
}

public struct ImportGic: Sendable, Codable, Hashable {
    public var account: String
    public var name: String
    public var principal: Money
    /// As printed: "4.25" is 4.25% a year.
    public var ratePercent: String?
    public var issuedOn: Date?
    public var maturesOn: Date?
    public var redeemable: Bool?
    /// Only when the document prints it.
    public var maturityValue: Money?
    public var flagged: Bool

    public init(
        account: String, name: String, principal: Money, ratePercent: String? = nil, issuedOn: Date? = nil,
        maturesOn: Date? = nil, redeemable: Bool? = nil, maturityValue: Money? = nil, flagged: Bool = false
    ) {
        self.account = account
        self.name = name
        self.principal = principal
        self.ratePercent = ratePercent
        self.issuedOn = issuedOn
        self.maturesOn = maturesOn
        self.redeemable = redeemable
        self.maturityValue = maturityValue
        self.flagged = flagged
    }
}

/// `GET /v1/imports/{id}/investments`.
public struct ImportInvestments: Sendable, Codable, Hashable {
    /// Registered plan per file account key, proposed for a new account.
    public var plans: [String: String]
    public var rows: [ImportActivity]
    public var positions: [ImportPosition]
    public var gics: [ImportGic]

    public init(
        plans: [String: String] = [:], rows: [ImportActivity] = [], positions: [ImportPosition] = [],
        gics: [ImportGic] = []
    ) {
        self.plans = plans
        self.rows = rows
        self.positions = positions
        self.gics = gics
    }

    public var hasHoldings: Bool { !positions.isEmpty || !gics.isEmpty }

    /// Every purchase marked as paid from outside once `index` is switched; the server replaces
    /// the earlier choice with this list.
    public func outsideRows(setting index: Int, to on: Bool) -> [Int] {
        rows.filter { $0.index == index ? on : $0.fromOutside }.map(\.index)
    }
}

extension ImportPreview {
    /// The file has an investment or GIC account, so there is more to ask the server for.
    public var hasInvestments: Bool {
        accounts.contains { $0.kind == "investment" || $0.kind == "fixed_income_holder" }
    }
}
