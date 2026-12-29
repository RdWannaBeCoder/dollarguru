import Foundation

// Connecting a bank through Plaid Link (spec M1.3 §3.3, §7). The server runs the handshake: the
// app asks for a link session, opens Plaid's own screens with the link token, and hands back the
// public token. Only the server's worker holds Plaid's secret and the access token.

/// The free Plaid connections ("Items") used so far. The server counts; the app only shows it.
public struct LinkBudget: Sendable, Codable, Hashable {
    public enum Warning: String, Sendable, Codable, Hashable {
        /// 8 or 9 of 10 used.
        case near
        /// All used: Plaid will probably refuse a new bank (Rahul's decision: warn, don't block).
        case atCap = "at_cap"
    }

    public var itemsUsed: Int
    public var itemCap: Int
    public var itemsLeft: Int?
    public var warning: Warning?

    public init(itemsUsed: Int, itemCap: Int, itemsLeft: Int?, warning: Warning?) {
        self.itemsUsed = itemsUsed
        self.itemCap = itemCap
        self.itemsLeft = itemsLeft
        self.warning = warning
    }
}

/// `GET /v1/providers` for Plaid: whether the server can link banks now, and the budget.
public struct LinkProvider: Sendable, Codable, Hashable {
    public var enabled: Bool
    /// `sandbox` or `production`.
    public var environment: String
    public var budget: LinkBudget?

    public init(enabled: Bool, environment: String, budget: LinkBudget?) {
        self.enabled = enabled
        self.environment = environment
        self.budget = budget
    }
}

public enum LinkMode: String, Sendable, Codable, Hashable {
    /// Connect a new bank.
    case create
    /// Sign in again on an existing connection (Plaid's update mode): same accounts and history.
    case update
}

public struct LinkSession: Sendable, Codable, Hashable {
    public enum Status: String, Sendable, Codable, Hashable {
        case pending, ready, exchanging, done, duplicate, failed, expired, exited

        /// Nothing more will happen to the session.
        public var isFinal: Bool {
            switch self {
            case .done, .duplicate, .failed, .expired, .exited: true
            case .pending, .ready, .exchanging: false
            }
        }
    }

    public var id: UUID
    public var mode: LinkMode
    public var status: Status
    /// Only while `ready`, and only to the person who opened the session.
    public var linkToken: String?
    public var expiresAt: Date
    /// The new (or repaired) connection once `done`; the existing one when `duplicate`.
    public var connectionId: UUID?
    public var errorCode: String?
    public var budget: LinkBudget?

    public init(
        id: UUID, mode: LinkMode, status: Status, linkToken: String? = nil, expiresAt: Date,
        connectionId: UUID? = nil, errorCode: String? = nil, budget: LinkBudget? = nil
    ) {
        self.id = id
        self.mode = mode
        self.status = status
        self.linkToken = linkToken
        self.expiresAt = expiresAt
        self.connectionId = connectionId
        self.errorCode = errorCode
        self.budget = budget
    }
}

/// What Plaid Link reported. Only ids, names and the last digits of account numbers: never a
/// full account number or a credential (Link's own screens take those).
public enum LinkOutcome: Sendable, Hashable {
    public struct Institution: Sendable, Hashable {
        public var id: String?
        public var name: String?

        public init(id: String?, name: String?) {
            self.id = id
            self.name = name
        }
    }

    public struct Account: Sendable, Hashable {
        public var id: String
        public var name: String
        public var mask: String?

        public init(id: String, name: String, mask: String?) {
            self.id = id
            self.name = name
            self.mask = mask
        }
    }

    case success(publicToken: String, institution: Institution, accounts: [Account])
    /// The person closed Link, or Link stopped with Plaid's error code (`ITEM_LOGIN_REQUIRED`…).
    case exit(errorCode: String?, exitStatus: String?, details: ExitDetails = ExitDetails())

    /// What identifies a failed attempt to Plaid's support, and the bank it was for.
    public struct ExitDetails: Sendable, Hashable {
        public var sessionId: String?
        public var requestId: String?
        public var institutionId: String?

        public init(sessionId: String? = nil, requestId: String? = nil, institutionId: String? = nil) {
            self.sessionId = sessionId
            self.requestId = requestId
            self.institutionId = institutionId
        }
    }
}

/// One step inside Plaid's screens. Codes only: never what the person typed, searched for or
/// chose, an account, or Plaid's message text.
public struct LinkStep: Sendable, Hashable {
    public var name: String
    public var at: Date
    public var view: String?
    public var errorCode: String?
    public var mfaType: String?
    /// Plaid's `link_session_id`.
    public var sessionId: String?

    public init(
        name: String, at: Date, view: String? = nil, errorCode: String? = nil, mfaType: String? = nil,
        sessionId: String? = nil
    ) {
        self.name = name
        self.at = at
        self.view = view
        self.errorCode = errorCode
        self.mfaType = mfaType
        self.sessionId = sessionId
    }

    /// LinkKit's names in Plaid's documented spelling (`submitMFA` and `SUBMIT_MFA` both give
    /// `SUBMIT_MFA`). Anything that isn't a plain code gives nil, so free text never leaves the phone.
    public static func code(_ raw: String?) -> String? {
        guard let raw, !raw.isEmpty, raw.count <= 64 else { return nil }
        var out = ""
        var previous: Character?
        for character in raw {
            guard character.isASCII, character.isLetter || character.isNumber || character == "_" else { return nil }
            if character.isUppercase, let previous, previous.isLowercase { out.append("_") }
            out.append(contentsOf: character.uppercased())
            previous = character
        }
        return out.count <= 64 ? out : nil
    }
}

/// Another way to bring a bank in (FR-323), from the institution's routing on the server.
public struct AlternativeRoute: Sendable, Codable, Hashable, Identifiable {
    public enum Action: String, Sendable, Codable, Hashable {
        case importStatement = "import_statement"
        case connectPlaid = "connect_plaid"
    }

    public var adapter: String
    public var action: Action
    public var label: String

    public var id: String { "\(adapter):\(action.rawValue)" }

    public init(adapter: String, action: Action, label: String) {
        self.adapter = adapter
        self.action = action
        self.label = label
    }
}

public enum LinkingError: Error, Equatable {
    case signedOut
    case forbidden
    case notFound
    /// 503: the server's worker has no Plaid keys yet, or Plaid isn't reachable.
    case unavailable
    /// 409 with the server's code (`duplicate`, `not_plaid`…).
    case conflict(code: String)
    case server(status: Int)
}

/// `/v1/providers`, `/v1/link-sessions`, alternatives and disconnect; tests substitute a fake.
/// Every write takes an idempotency key that stays the same across retries of one attempt.
public protocol LinkingAPI: Sendable {
    func plaid() async throws -> LinkProvider
    func createSession(mode: LinkMode, connection: UUID?, idempotencyKey: String) async throws -> LinkSession
    func session(_ id: UUID) async throws -> LinkSession
    func complete(_ id: UUID, outcome: LinkOutcome, idempotencyKey: String) async throws -> LinkSession
    func exit(
        _ id: UUID, errorCode: String?, exitStatus: String?, details: LinkOutcome.ExitDetails, idempotencyKey: String
    ) async throws
    /// Diagnostics while Link is open, at most 50 steps a call.
    func record(_ steps: [LinkStep], session: UUID, idempotencyKey: String) async throws
    func alternatives(connection: UUID) async throws -> [AlternativeRoute]
    /// Stops syncing and removes the connection at Plaid; history and accounts stay.
    func disconnect(connection: UUID, idempotencyKey: String) async throws
}

/// Opens Plaid Link with a link token and returns when Link closes. The app target implements it
/// with Plaid's LinkKit; tests and previews use a fake, so DGKit never links Plaid's SDK.
@MainActor
public protocol LinkLauncher: AnyObject {
    /// `onStep` gets each step inside Plaid's screens as it happens; one may arrive after the outcome.
    func open(linkToken: String, onStep: @escaping @MainActor @Sendable (LinkStep) -> Void) async -> LinkOutcome
}

/// Plaid and server codes in plain words (the same wording as the console and the runbook).
public enum LinkMessages {
    public static func text(for code: String?) -> String {
        guard let code else { return String(localized: "Connecting the bank didn't finish.") }
        // The code is for looking the failure up (Plaid's docs, its support, the server console).
        return messages[code]
            ?? String(localized: "Connecting the bank didn't finish. Please try again later. (Plaid: \(code))")
    }

    /// Codes where importing a statement is the useful next step.
    public static func offersImport(_ code: String?) -> Bool {
        guard let code else { return false }
        return !["expired", "worker_unavailable", "offline"].contains(code)
    }

    static let messages: [String: String] = [
        "item_limit": String(
            localized: "Plaid's free plan has no connections left. You can import statements from this bank instead."),
        "TRIAL_CONNECTION_LIMIT": String(
            localized: "Plaid's free plan has no connections left. You can import statements from this bank instead."),
        "offline": String(localized: "Can't reach DollarGuru. Check your connection."),
        "expired": String(localized: "That took too long, so the connection request expired. Please start again."),
        "worker_unavailable": String(localized: "DollarGuru's server isn't ready to connect banks. Try again later."),
        "provider_unavailable": String(localized: "Plaid isn't responding right now. Try again later."),
        "credential_store": String(localized: "DollarGuru couldn't save the connection safely, so it was undone."),
        "INVALID_CREDENTIALS": String(localized: "The bank didn't accept those sign-in details."),
        "INSUFFICIENT_CREDENTIALS": String(localized: "The bank didn't accept those sign-in details."),
        "INVALID_MFA": String(localized: "The bank didn't confirm the sign-in approval or code."),
        "INVALID_SEND_METHOD": String(localized: "The bank couldn't send the sign-in approval or code."),
        "MFA_NOT_SUPPORTED": String(
            localized: "Plaid can't use the kind of sign-in approval this bank asks for."),
        "USER_SETUP_REQUIRED": String(
            localized: "The bank needs you to finish something first. Sign in on its own site or app, then try again."),
        "INTERNAL_SERVER_ERROR": String(localized: "Plaid had a problem of its own. Try again later."),
        "PLANNED_MAINTENANCE": String(localized: "Plaid is down for maintenance. Try again later."),
        "ITEM_LOCKED": String(
            localized: "The bank locked the account after too many attempts. Unlock it with the bank first."),
        "INSTITUTION_DOWN": String(localized: "The bank isn't available through Plaid right now."),
        "INSTITUTION_NOT_RESPONDING": String(localized: "The bank isn't responding right now."),
        "INSTITUTION_NOT_AVAILABLE": String(localized: "Plaid can't connect to this bank at the moment."),
        "INSTITUTION_NO_LONGER_SUPPORTED": String(localized: "Plaid no longer supports this bank."),
        "INSTITUTION_NOT_SUPPORTED": String(localized: "Plaid doesn't support this bank yet."),
        "NO_ACCOUNTS": String(localized: "The bank didn't share any accounts."),
        "ITEM_NOT_SUPPORTED": String(localized: "Plaid can't connect to this kind of account."),
    ]
}
