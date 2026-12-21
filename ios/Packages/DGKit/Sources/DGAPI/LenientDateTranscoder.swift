import Foundation
import OpenAPIRuntime

/// ISO 8601 dates from the API, with or without fractional seconds.
///
/// The server (Pydantic) writes `2026-11-01T00:00:00Z` when a timestamp has no microseconds, such
/// as a statement's closing balance at midnight, and `…T21:43:12.123456Z` otherwise. The runtime's
/// `.iso8601WithFractionalSeconds` rejects the first form, which made the whole account list fail
/// to decode once an imported account existed. Dates we send keep fractional seconds.
public struct LenientDateTranscoder: DateTranscoder, @unchecked Sendable {
    // ISO8601DateFormatter isn't thread-safe, so both formatters are only touched under the lock
    // (the same approach as OpenAPIRuntime's own ISO8601DateTranscoder).
    private let lock = NSLock()
    private let fractional: ISO8601DateFormatter
    private let whole: ISO8601DateFormatter

    public init() {
        fractional = ISO8601DateFormatter()
        fractional.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        whole = ISO8601DateFormatter()
        whole.formatOptions = [.withInternetDateTime]
    }

    public func encode(_ date: Date) throws -> String {
        lock.withLock { fractional.string(from: date) }
    }

    public func decode(_ string: String) throws -> Date {
        let date = lock.withLock { fractional.date(from: string) ?? whole.date(from: string) }
        guard let date else {
            throw DecodingError.dataCorrupted(
                .init(codingPath: [], debugDescription: "Expected an ISO 8601 date-time (\(string.count) characters)."))
        }
        return date
    }
}
