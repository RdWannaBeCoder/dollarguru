import CryptoKit
import DeviceCheck
import Foundation

/// Device binding (M0.4 contract, docs/06): an App Attest key in the Secure Enclave, attested by
/// Apple at sign-in, signs every refresh. The simulator has no App Attest, so it uses a P-256
/// software key that only a `DG_ENV=dev` server accepts.
public protocol DeviceKey: Sendable {
    /// Sign-in: the device fields of `AppleSignInRequest` for this challenge.
    func registration(challenge: Data) async throws -> DeviceRegistration
    /// Refresh: an assertion (or software signature) over `clientData`.
    func proof(over clientData: Data) async throws -> Data
}

public struct DeviceRegistration: Sendable, Equatable {
    public var keyId: Data
    public var attestation: Data?
    public var publicKey: Data?  // simulator only (SPKI DER)
}

public enum DeviceKeyError: Error, Equatable {
    case unsupported
    case missingKey
}

/// Real devices.
public struct AppAttestKey: DeviceKey {
    private let keychain: Keychain

    public init(keychain: Keychain) {
        self.keychain = keychain
    }

    public func registration(challenge: Data) async throws -> DeviceRegistration {
        let service = DCAppAttestService.shared
        guard service.isSupported else { throw DeviceKeyError.unsupported }
        let keyId = try await service.generateKey()
        let clientDataHash = Data(SHA256.hash(data: challenge))
        let attestation = try await service.attestKey(keyId, clientDataHash: clientDataHash)
        try keychain.set(Data(keyId.utf8), for: .attestKeyId)
        guard let rawId = Data(base64Encoded: keyId) else { throw DeviceKeyError.missingKey }
        return DeviceRegistration(keyId: rawId, attestation: attestation, publicKey: nil)
    }

    public func proof(over clientData: Data) async throws -> Data {
        guard let keyId = try? keychain.string(.attestKeyId) else { throw DeviceKeyError.missingKey }
        let hash = Data(SHA256.hash(data: clientData))
        return try await DCAppAttestService.shared.generateAssertion(keyId, clientDataHash: hash)
    }
}

/// Simulator only. Compiled into Debug builds alone, so a Release binary cannot fall back to it.
#if DEBUG
    public struct SoftwareKey: DeviceKey {
        private let keychain: Keychain

        public init(keychain: Keychain) {
            self.keychain = keychain
        }

        private func key() throws -> P256.Signing.PrivateKey {
            if let raw = try? keychain.get(.softwareKey) {
                return try P256.Signing.PrivateKey(rawRepresentation: raw)
            }
            let key = P256.Signing.PrivateKey()
            try keychain.set(key.rawRepresentation, for: .softwareKey)
            return key
        }

        public func registration(challenge: Data) async throws -> DeviceRegistration {
            let spki = try key().publicKey.derRepresentation
            return DeviceRegistration(keyId: Data(SHA256.hash(data: spki)), attestation: nil, publicKey: spki)
        }

        public func proof(over clientData: Data) async throws -> Data {
            try key().signature(for: clientData).derRepresentation
        }
    }
#endif
