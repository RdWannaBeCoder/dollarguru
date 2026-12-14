import Foundation
import Testing

@testable import DGAuth

@Suite struct RefreshClientDataTests {
    /// Must equal backend `tokens.refresh_client_data` byte for byte (M0.4).
    @Test func matchesTheServerFormat() {
        let date = Date(timeIntervalSince1970: 1_797_195_600)  // 2026-12-13T21:00:00Z
        let data = SessionManager.refreshClientData(
            deviceId: "0193B6A2-0000-7000-8000-000000000001", refreshToken: "dgr_example", at: date)
        let text = String(decoding: data, as: UTF8.self)
        #expect(
            text
                == "dg-refresh-v1|0193b6a2-0000-7000-8000-000000000001|"
                + "e3c1dc60522bbfb6aacc8d3c5d5fb16b76cb1cf3a8a4c93f792f2656e554d6bf|2026-12-13T21:00:00+00:00"
        )
    }
}
