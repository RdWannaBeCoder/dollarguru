import DGModels
import Foundation
import OpenAPIRuntime

/// `createHousehold`: the caller becomes its owner and this session acts in it from now on.
/// Currency and jurisdiction take the server defaults (CAD, CA-ON) until onboarding asks (M1.12).
public struct LiveHouseholdAPI: HouseholdAPI {
    private let client: Client

    public init(client: Client) {
        self.client = client
    }

    public func create(name: String, myDisplayName: String?, idempotencyKey: String) async throws {
        let output = try await client.createHousehold(
            headers: .init(idempotencyKey: idempotencyKey),
            body: .json(.init(name: name, me: .init(displayName: myDisplayName))))
        switch output {
        case .created:
            return
        case .unauthorized:
            throw HouseholdError.signedOut
        default:
            throw HouseholdError.server(status: 0)
        }
    }
}
