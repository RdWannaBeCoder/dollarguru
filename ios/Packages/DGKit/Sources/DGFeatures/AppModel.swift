import DGAPI
import DGAuth
import DGModels
import DGStore
import Foundation
import Observation

/// The app's top-level state machine (spec M0.7 §4.3–4.5).
@MainActor
@Observable
public final class AppModel {
    public enum Phase: Equatable {
        case launching
        case signedOut
        case locked
        /// Signed in, but the user has no household yet: ask for one before the tabs.
        case needsHousehold
        case ready
    }

    public private(set) var phase: Phase = .launching
    public private(set) var home: HomeSnapshot = .init(household: nil, usdCad: nil, accountCount: 0, lastSynced: nil)
    public private(set) var isOffline = false
    public private(set) var errorMessage: String?
    public private(set) var devices: [DeviceSummary] = []
    /// True whenever the UI must be hidden (locked, or the app switcher is showing).
    public var showsPrivacyCover = false
    /// Accounts and the Connection Health Center (M1.1).
    public let connectivity: ConnectivityModel

    private let session: SessionManager
    private let store: CacheStore
    private let engine: SyncEngine
    private let gate: BiometricGate
    private let households: any HouseholdAPI
    private var backgroundedAt: Date?
    /// One key per create attempt, kept across retries so a timeout never creates two households.
    private var householdKey = UUID().uuidString
    /// Apple shares the name only on the first sign-in; it pre-fills "Your name".
    public private(set) var suggestedName: String?
    public private(set) var isCreatingHousehold = false
    private var lastSyncAttempt: Date?

    public init(
        session: SessionManager, store: CacheStore, sync: any SyncAPI, households: any HouseholdAPI,
        connectivity: any ConnectivityAPI, gate: BiometricGate = .init()
    ) {
        self.session = session
        self.store = store
        self.engine = SyncEngine(api: sync, store: store)
        self.households = households
        self.connectivity = ConnectivityModel(api: connectivity, store: store)
        self.gate = gate
        self.connectivity.onSignedOut = { [weak self] in self?.phase = .signedOut }
    }

    public func start() async {
        home = (try? store.homeSnapshot()) ?? home
        connectivity.loadSaved()
        phase = await session.state == .signedOut ? .signedOut : .locked
    }

    // MARK: sign in / unlock

    /// The nonce for the next Sign in with Apple request (hex sha256 of the server challenge).
    public private(set) var pendingNonce: String?

    /// Fetch a server challenge before the Sign in with Apple button is enabled.
    public func prepareSignIn() async -> String? {
        do {
            let fresh = try await session.challenge()
            pendingNonce = fresh.nonce
            errorMessage = nil
            return fresh.challenge
        } catch {
            errorMessage = String(localized: "Can't reach DollarGuru. Check your connection.")
            return nil
        }
    }

    public func didSignIn(identityToken: String, challenge: String, givenName: String?, familyName: String?) async {
        do {
            _ = try await session.signIn(
                identityToken: identityToken, challenge: challenge, givenName: givenName,
                familyName: familyName, deviceName: "iPhone")
            suggestedName = givenName
            phase = .ready
            // The Apple sheet made the scene inactive, which raised the cover while still signed out.
            showsPrivacyCover = false
            await refresh()
        } catch {
            errorMessage = String(localized: "Sign in didn't work. Please try again.")
        }
    }

    public func unlock() async {
        do {
            let context = try await gate.authenticate(reason: String(localized: "Unlock DollarGuru"))
            try await session.unlock(context: context)
            phase = .ready
            showsPrivacyCover = false
            await refresh()
        } catch AuthError.biometryChanged {
            phase = .signedOut
            errorMessage = String(localized: "Face ID changed on this iPhone. Sign in with Apple again.")
        } catch AuthError.notSignedIn {
            phase = .signedOut
        } catch {
            // Cancelled or failed Face ID: stay locked; the cached data stays hidden.
        }
    }

    public func createHousehold(name: String, myName: String) async {
        let name = name.trimmingCharacters(in: .whitespacesAndNewlines)
        let myName = myName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty, !isCreatingHousehold else { return }
        isCreatingHousehold = true
        defer { isCreatingHousehold = false }
        do {
            try await households.create(
                name: String(name.prefix(200)), myDisplayName: myName.isEmpty ? nil : String(myName.prefix(200)),
                idempotencyKey: householdKey)
            householdKey = UUID().uuidString
            errorMessage = nil
            phase = .ready
            await refresh()
        } catch HouseholdError.signedOut {
            phase = .signedOut
        } catch {
            errorMessage = String(localized: "Couldn't create the household. Please try again.")
        }
    }

    public func signOut() async {
        await session.signOut()
        try? store.wipe()
        connectivity.clear()
        home = .init(household: nil, usdCad: nil, accountCount: 0, lastSynced: nil)
        phase = .signedOut
    }

    public func loadDevices() async {
        devices = (try? await session.devices()) ?? devices
    }

    public func revoke(_ device: DeviceSummary) async {
        try? await session.revoke(deviceId: device.id)
        await loadDevices()
    }

    // MARK: lifecycle

    public func didEnterBackground(at now: Date = Date()) {
        backgroundedAt = now
        showsPrivacyCover = true
    }

    public func willEnterForeground(at now: Date = Date()) async {
        defer { backgroundedAt = nil }
        // Not ready (signed out, locked, or mid sign-in behind the Apple sheet): nothing to hide, and
        // a cover left up here would stay over the tabs once sign-in finishes.
        guard phase == .ready else {
            showsPrivacyCover = false
            return
        }
        if let since = backgroundedAt, now.timeIntervalSince(since) >= BiometricGate.relockAfter {
            await session.lock()
            phase = .locked
            return
        }
        showsPrivacyCover = false
        if let last = lastSyncAttempt, now.timeIntervalSince(last) < 300 { return }
        await refresh()
    }

    // MARK: sync

    /// App open, unlock and pull-to-refresh: sync the cache, ask the server to sync the bank
    /// connections that are due (it throttles), then reload accounts and the Health Center.
    public func refresh() async {
        lastSyncAttempt = Date()
        do {
            try await engine.sync()
            isOffline = false
            if phase == .ready { await connectivity.refreshAll() }
        } catch SyncError.signedOut {
            phase = .signedOut
        } catch SyncError.householdRequired {
            isOffline = false
            phase = .needsHousehold
        } catch {
            isOffline = true  // Home keeps showing the cache with an offline banner
        }
        home = (try? store.homeSnapshot()) ?? home
    }
}
