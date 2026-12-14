import CryptoKit
import DGAPI
import DGModels
import Foundation
import LocalAuthentication
import OpenAPIRuntime

/// Signed-in state the UI observes.
public enum SessionState: Sendable, Equatable {
    case signedOut
    case locked  // a refresh token is in the Keychain; Face ID opens it
    case unlocked(householdId: UUID?)
}

public enum AuthError: Error, Equatable {
    case server(Int)
    case notSignedIn
    case biometryChanged
    case cancelled
}

/// Owns the session (spec M0.7 §4.3). The access token and, while unlocked, the refresh token
/// live only in memory; locking forgets both, so the next use needs Face ID again.
public actor SessionManager: AccessTokenProvider {
    private let keychain: Keychain
    private let deviceKey: any DeviceKey
    private let relay: TokenRelay
    public nonisolated let client: Client

    private var currentAccess: String?
    private var currentRefresh: String?
    private var refreshing: Task<String?, Never>?

    public init(environment: APIEnvironment, keychain: Keychain, deviceKey: any DeviceKey) async {
        self.keychain = keychain
        self.deviceKey = deviceKey
        let relay = TokenRelay()
        self.relay = relay
        self.client = DGClient.make(environment: environment, tokens: relay)
        await relay.attach(self)
    }

    public var state: SessionState {
        if currentAccess != nil { return .unlocked(householdId: nil) }
        return (try? keychain.get(.deviceId)) != nil ? .locked : .signedOut
    }

    /// Forget in-memory credentials (app backgrounded past the re-lock timeout).
    public func lock() {
        currentAccess = nil
        currentRefresh = nil
    }

    // MARK: sign in

    /// A fresh server challenge and the nonce to give Apple (hex sha256 of the challenge).
    public func challenge() async throws -> (challenge: String, nonce: String) {
        let output = try await client.createAuthChallenge(body: .json(.init()))
        guard case .ok(let ok) = output else { throw AuthError.server(0) }
        let challenge = try ok.body.json.challenge
        guard let raw = Base64URL.decode(challenge) else { throw AuthError.server(0) }
        let nonce = SHA256.hash(data: raw).map { String(format: "%02x", $0) }.joined()
        return (challenge, nonce)
    }

    public func signIn(
        identityToken: String, challenge: String, givenName: String?, familyName: String?,
        deviceName: String
    ) async throws -> UUID? {
        guard let raw = Base64URL.decode(challenge) else { throw AuthError.server(0) }
        let device = try await deviceKey.registration(challenge: raw)
        let output = try await client.signInWithApple(
            body: .json(
                .init(
                    identityToken: identityToken,
                    challenge: challenge,
                    device: .init(
                        keyId: Base64URL.encode(device.keyId),
                        attestation: device.attestation.map(Base64URL.encode),
                        publicKey: device.publicKey.map(Base64URL.encode),
                        name: String(deviceName.prefix(100)),
                        platform: "ios"
                    ),
                    givenName: givenName,
                    familyName: familyName
                )))
        guard case .ok(let ok) = output else { throw AuthError.server(0) }
        let tokens = try ok.body.json
        try store(access: tokens.accessToken, refresh: tokens.refreshToken)
        if let deviceId = tokens.deviceId {
            try keychain.set(Data("\(deviceId)".utf8), for: .deviceId)
        }
        return tokens.me?.currentHouseholdId.flatMap { UUID(uuidString: "\($0)") }
    }

    // MARK: unlock and refresh

    /// Face ID, then a refresh with a device-key proof. The LAContext that passed Face ID is
    /// handed to the Keychain so the user is asked once.
    public func unlock(context: LAContext) async throws {
        let token: String
        do {
            token = try keychain.string(.refreshToken, context: context)
        } catch .invalidated {
            await signOutLocally()
            throw AuthError.biometryChanged
        } catch .notFound {
            await signOutLocally()
            throw AuthError.notSignedIn
        } catch {
            throw AuthError.cancelled
        }
        currentRefresh = token
        guard try await refresh() != nil else { throw AuthError.notSignedIn }
    }

    public func accessToken() async -> String? { currentAccess }

    public func renewAccessToken(rejected: String) async -> String? {
        if let currentAccess, currentAccess != rejected { return currentAccess }  // someone already renewed
        if let refreshing { return await refreshing.value }
        let task = Task { (try? await self.refresh()) ?? nil }
        refreshing = task
        defer { refreshing = nil }
        return await task.value
    }

    private func refresh() async throws -> String? {
        guard let refreshToken = currentRefresh, let deviceId = try? keychain.string(.deviceId) else { return nil }
        // The server signs over the timestamp's isoformat to whole seconds (M0.4 tokens.py).
        let now = Date(timeIntervalSince1970: Date().timeIntervalSince1970.rounded(.down))
        let clientData = Self.refreshClientData(deviceId: deviceId, refreshToken: refreshToken, at: now)
        let proof = try await deviceKey.proof(over: clientData)
        let output = try await client.refreshSession(
            body: .json(
                .init(
                    refreshToken: refreshToken, deviceId: deviceId, timestamp: now,
                    assertion: Base64URL.encode(proof))))
        switch output {
        case .ok(let ok):
            let tokens = try ok.body.json
            try store(access: tokens.accessToken, refresh: tokens.refreshToken)
            return tokens.accessToken
        case .unauthorized:
            await signOutLocally()
            return nil
        default:
            return nil
        }
    }

    /// Exactly the bytes `refresh_client_data` builds on the server.
    static func refreshClientData(deviceId: String, refreshToken: String, at date: Date) -> Data {
        let digest = SHA256.hash(data: Data(refreshToken.utf8)).map { String(format: "%02x", $0) }.joined()
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        formatter.timeZone = TimeZone(identifier: "UTC")
        let stamp = formatter.string(from: date).replacingOccurrences(of: "Z", with: "+00:00")
        return Data("dg-refresh-v1|\(deviceId.lowercased())|\(digest)|\(stamp)".utf8)
    }

    private func store(access: String, refresh: String) throws {
        currentAccess = access
        currentRefresh = refresh
        try keychain.set(Data(refresh.utf8), for: .refreshToken)
    }

    // MARK: devices

    public func devices() async throws -> [DeviceSummary] {
        let mine = (try? keychain.string(.deviceId))?.lowercased()
        guard case .ok(let ok) = try await client.listDevices() else { throw AuthError.server(0) }
        return try ok.body.json
            .filter { $0.revokedAt == nil }
            .map { d in
                let id = "\(d.id)".lowercased()
                return DeviceSummary(id: id, name: d.name, lastSeen: d.lastSeenAt, isThisDevice: id == mine)
            }
    }

    public func revoke(deviceId: String) async throws {
        _ = try await client.revokeDevice(path: .init(deviceId: deviceId))
    }

    // MARK: sign out

    public func signOut() async {
        _ = try? await client.signOut()
        await signOutLocally()
    }

    private func signOutLocally() async {
        currentAccess = nil
        currentRefresh = nil
        keychain.wipe()
    }
}

/// Breaks the init cycle between the client's middleware and the session manager.
actor TokenRelay: AccessTokenProvider {
    private weak var target: SessionManager?

    func attach(_ manager: SessionManager) {
        target = manager
    }

    func accessToken() async -> String? { await target?.accessToken() }

    func renewAccessToken(rejected: String) async -> String? {
        await target?.renewAccessToken(rejected: rejected)
    }
}
