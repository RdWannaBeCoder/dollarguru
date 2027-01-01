import DGModels
import Foundation
import HTTPTypes
import OpenAPIRuntime
import OpenAPIURLSession

/// Where the server is. Debug builds talk to `make dev` on localhost (simulator); Release builds
/// read `DGServerURL` from Info.plist, filled from a git-ignored xcconfig (spec M0.7 §4.4).
public struct APIEnvironment: Sendable, Equatable {
    public let baseURL: URL

    public init(baseURL: URL) {
        self.baseURL = baseURL
    }

    public static func fromBundle(_ bundle: Bundle = .main) -> APIEnvironment? {
        guard let raw = bundle.object(forInfoDictionaryKey: "DGServerURL") as? String,
            let url = URL(string: raw), url.scheme == "https" || allowsLocalhost(url)
        else { return nil }
        return APIEnvironment(baseURL: url)
    }

    /// Plain HTTP only to the simulator's own `make dev`, and only in Debug builds.
    static func allowsLocalhost(_ url: URL) -> Bool {
        #if DEBUG
            return url.scheme == "http" && url.host == "localhost"
        #else
            return false
        #endif
    }
}

/// Supplies access tokens and renews them. Implemented by DGAuth's `SessionManager` (an actor),
/// which serializes refreshes so concurrent 401s cause one refresh, not many.
public protocol AccessTokenProvider: Sendable {
    /// The current access token, or nil when signed out.
    func accessToken() async -> String?
    /// Renew after a 401. Returns the new token, or nil when the session is gone.
    func renewAccessToken(rejected: String) async -> String?
}

/// Adds `Authorization: Bearer` and retries once after a refresh on 401. Never logs requests,
/// headers or bodies (docs/06: no tokens or financial data in logs).
public struct AuthMiddleware: ClientMiddleware {
    /// Sign-in endpoints carry their own credentials.
    static let anonymous: Set<String> = ["createAuthChallenge", "signInWithApple", "refreshSession"]

    private let tokens: any AccessTokenProvider

    public init(tokens: any AccessTokenProvider) {
        self.tokens = tokens
    }

    public func intercept(
        _ request: HTTPRequest,
        body: HTTPBody?,
        baseURL: URL,
        operationID: String,
        next: @Sendable (HTTPRequest, HTTPBody?, URL) async throws -> (HTTPResponse, HTTPBody?)
    ) async throws -> (HTTPResponse, HTTPBody?) {
        guard !Self.anonymous.contains(operationID), let token = await tokens.accessToken() else {
            return try await next(request, body, baseURL)
        }
        // A request body can be streamed only once; buffer small JSON bodies so a retry can resend.
        let buffered: HTTPBody? =
            if let body { HTTPBody(try await Data(collecting: body, upTo: 1 << 20)) } else { nil }
        var authed = request
        authed.headerFields[.authorization] = "Bearer \(token)"
        let (response, responseBody) = try await next(authed, buffered, baseURL)
        guard response.status == .unauthorized,
            let renewed = await tokens.renewAccessToken(rejected: token)
        else { return (response, responseBody) }
        authed.headerFields[.authorization] = "Bearer \(renewed)"
        return try await next(authed, buffered, baseURL)
    }
}

public enum DGClient {
    public static func make(
        environment: APIEnvironment, tokens: any AccessTokenProvider, session: URLSession = .dgDefault
    ) -> Client {
        Client(
            serverURL: environment.baseURL,
            configuration: Configuration(dateTranscoder: LenientDateTranscoder()),
            transport: URLSessionTransport(configuration: .init(session: session)),
            middlewares: [LedgerErrorMiddleware(), AuthMiddleware(tokens: tokens)]
        )
    }
}

extension URLSession {
    /// No URL cache (responses hold financial data), no cookies, TLS 1.2+ enforced by ATS.
    public static let dgDefault: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.urlCache = nil
        config.httpCookieStorage = nil
        config.httpShouldSetCookies = false
        config.waitsForConnectivity = false
        config.timeoutIntervalForRequest = 30
        return URLSession(configuration: config)
    }()
}

/// base64url without padding, as the API sends binary values.
public enum Base64URL {
    public static func encode(_ data: Data) -> String {
        data.base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }

    public static func decode(_ text: String) -> Data? {
        var s = text.replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        s += String(repeating: "=", count: (4 - s.count % 4) % 4)
        return Data(base64Encoded: s)
    }
}
