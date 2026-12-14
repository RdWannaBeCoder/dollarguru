import Foundation
import LocalAuthentication
import Security

/// Keychain storage (docs/06, spec M0.7 §4.3). Items are this-device-only and never in backups
/// or iCloud Keychain. The refresh token additionally needs the *current* Face ID enrolment to
/// read: reading it is the app's lock, so a UI bypass gets nothing, and enrolling a new face
/// invalidates it (the user signs in with Apple again).
public struct Keychain: Sendable {
    public enum Item: String, Sendable {
        case refreshToken = "refresh-token"  // biometry-gated
        case deviceId = "device-id"
        case attestKeyId = "attest-key-id"
        case softwareKey = "software-key"  // simulator only (DG_ENV=dev servers)
    }

    public enum Failure: Error, Equatable {
        case notFound
        case cancelled  // Face ID failed or was cancelled
        case invalidated  // biometry changed: the item is gone for good
        case status(OSStatus)
    }

    private let service: String

    public init(service: String = "app.dollarguru.ios") {
        self.service = service
    }

    private func base(_ item: Item) -> [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: item.rawValue,
            kSecAttrSynchronizable as String: false,
        ]
    }

    public func set(_ data: Data, for item: Item) throws(Failure) {
        delete(item)
        var query = base(item)
        query[kSecValueData as String] = data
        if item == .refreshToken {
            var error: Unmanaged<CFError>?
            guard
                let access = SecAccessControlCreateWithFlags(
                    nil, kSecAttrAccessibleWhenPasscodeSetThisDeviceOnly, .biometryCurrentSet, &error)
            else { throw .status(errSecParam) }
            query[kSecAttrAccessControl as String] = access
        } else {
            query[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        }
        let status = SecItemAdd(query as CFDictionary, nil)
        guard status == errSecSuccess else { throw .status(status) }
    }

    /// Reads an item. For the refresh token, pass the LAContext that just passed Face ID so the
    /// system does not prompt a second time.
    public func get(_ item: Item, context: LAContext? = nil) throws(Failure) -> Data {
        var query = base(item)
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        if let context { query[kSecUseAuthenticationContext as String] = context }
        var out: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &out)
        switch status {
        case errSecSuccess:
            guard let data = out as? Data else { throw .status(status) }
            return data
        case errSecItemNotFound: throw .notFound
        case errSecUserCanceled, errSecAuthFailed: throw .cancelled
        case errSecInvalidData, errSecDecode: throw .invalidated
        default: throw .status(status)
        }
    }

    public func string(_ item: Item, context: LAContext? = nil) throws(Failure) -> String {
        guard let s = String(data: try get(item, context: context), encoding: .utf8) else {
            throw .status(errSecDecode)
        }
        return s
    }

    @discardableResult
    public func delete(_ item: Item) -> Bool {
        SecItemDelete(base(item) as CFDictionary) == errSecSuccess
    }

    public func wipe() {
        for item in [Item.refreshToken, .deviceId, .attestKeyId, .softwareKey] { delete(item) }
    }
}
