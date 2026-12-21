import DGAPI
import Foundation
import Testing

/// The server writes timestamps without fractional seconds when they fall on a whole second (a
/// statement's closing balance at midnight); one such date used to empty the whole account list.
struct LenientDateTranscoderTests {
    let transcoder = LenientDateTranscoder()

    @Test func readsWholeSeconds() throws {
        let date = try transcoder.decode("2026-11-01T00:00:00Z")
        #expect(date == Date(timeIntervalSince1970: 1_793_491_200))
    }

    @Test func readsFractionalSeconds() throws {
        let date = try transcoder.decode("2026-11-01T00:00:00.250000Z")
        #expect(abs(date.timeIntervalSince1970 - 1_793_491_200.25) < 0.001)
    }

    @Test func refusesNonsense() {
        #expect(throws: (any Error).self) { try transcoder.decode("yesterday") }
    }

    @Test func writesFractionalSeconds() throws {
        let text = try transcoder.encode(Date(timeIntervalSince1970: 1_793_491_200.5))
        #expect(text == "2026-11-01T00:00:00.500Z")
    }
}
