import DGModels
import Foundation
import Testing

@testable import DGStore

@Suite struct ReadModelTests {
    let account = AccountSummary(
        id: UUID(uuidString: "00000000-0000-4000-8000-000000000004")!, name: "Maplecard Visa", kind: "credit_card",
        isLiability: true, currency: "CAD",
        balance: Money(minorUnits: -312_000, currency: "CAD", scale: 2), balanceAsOf: day(2026, 12, 9),
        stale: true, status: .needsAttention)

    @Test func savedAnswersRoundTripExactly() throws {
        let store = try CacheStore.inMemory()
        try store.save([account], as: CacheStore.ReadModelKey.accounts, at: day(2026, 12, 12))
        let saved = try #require(try store.load([AccountSummary].self, key: CacheStore.ReadModelKey.accounts))
        #expect(saved.value == [account])
        #expect(saved.value[0].balance?.decimalString == "-3120.00")
        #expect(saved.savedAt == day(2026, 12, 12))
    }

    @Test func missingOrUndecodableIsAMiss() throws {
        let store = try CacheStore.inMemory()
        #expect(try store.load(HealthCenter.self, key: CacheStore.ReadModelKey.healthCenter) == nil)
        try store.save(["not", "a", "health", "center"], as: CacheStore.ReadModelKey.healthCenter, at: Date())
        #expect(try store.load(HealthCenter.self, key: CacheStore.ReadModelKey.healthCenter) == nil)
    }

    @Test func wipeForgetsSavedAnswers() throws {
        let store = try CacheStore.inMemory()
        try store.save([account], as: CacheStore.ReadModelKey.accounts, at: Date())
        try store.wipe()
        #expect(try store.load([AccountSummary].self, key: CacheStore.ReadModelKey.accounts) == nil)
    }
}
