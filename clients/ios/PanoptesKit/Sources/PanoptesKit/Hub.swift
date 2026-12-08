import Foundation

/// Who the hub said it is, once the version check has passed it.
public struct HubIdentity: Sendable, Equatable {
    public let version: String
}

/// A value of a tool's arguments: the few kinds the hub's tools take.
public enum Argument: Sendable, Encodable, Equatable {
    case int(Int)
    case string(String)

    public func encode(to encoder: any Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case .int(let value): try container.encode(value)
        case .string(let value): try container.encode(value)
        }
    }
}

/// The app's side of the hub's MCP server, at `/mcp`, in the stateless protocol of 2026-07-28: each
/// request stands alone and names the protocol, the client and the method itself. Only Panoptes
/// hubs are spoken to, so there is no negotiation of an older protocol.
///
/// An actor, so that a renewal is never run twice at once: the hub takes a refresh token presented
/// a second time for a stolen copy and ends the grant.
public actor Hub {
    public static let protocolVersion = "2026-07-28"
    /// The hub's minor versions this app reads. A hub of a patch release may add fields, which the
    /// models pass over; a minor release may add a value to a fixed choice, which they would refuse.
    public static let supportedMinors: Set<String> = ["0.1"]
    static let clientName = "panoptes-ios"

    private var credentials: Credentials
    private let transport: any HTTPTransport
    private let appVersion: String
    private let saved: @Sendable (Credentials) -> Void
    private var renewal: Task<Credentials, any Error>?
    /// Set by `signOut`: nothing is sent or saved after it, so that a renewal still in flight
    /// cannot put the grant back on the device.
    private(set) var isClosed = false
    private var nextID = 0

    /// `saved` is told of each renewal, so that the credentials kept on the device are always the
    /// ones the hub will take next. It is synchronous so that it runs on the actor, never
    /// interleaved with `signOut`.
    public init(
        credentials: Credentials,
        transport: any HTTPTransport = URLSessionTransport(),
        appVersion: String,
        saved: @escaping @Sendable (Credentials) -> Void
    ) {
        self.credentials = credentials
        self.transport = transport
        self.appVersion = appVersion
        self.saved = saved
    }

    public var address: HubAddress { credentials.hub }

    /// The hub's identity, refused unless it is a Panoptes hub of a version this app reads.
    public func identify() async throws(HubError) -> HubIdentity {
        let data = try await post("server/discover", [:], name: nil)
        guard let envelope = try? decoder.decode(Envelope<Discovered>.self, from: data),
            let found = envelope.result
        else { throw Self.rpcError(data) }
        guard let server = found.meta?.serverInfo, server.name == "panoptes" else {
            throw .unfit("The server at this address is not a Panoptes hub.")
        }
        guard found.supportedVersions.contains(Self.protocolVersion),
            let minor = Self.minor(of: server.version), Self.supportedMinors.contains(minor)
        else { throw .version(hub: String(server.version.prefix(32))) }
        return HubIdentity(version: server.version)
    }

    public func overview() async throws(HubError) -> Overview {
        try await call("overview", [:])
    }

    public func issues(cursor: String? = nil) async throws(HubError) -> IssueList {
        try await call("list_issues", cursor.map { ["cursor": .string($0)] } ?? [:])
    }

    public func issue(_ id: Int) async throws(HubError) -> IssueDetail {
        try await call("get", ["kind": .string("issue"), "id": .int(id)])
    }

    /// Ends the grant at the hub, and this `Hub` with it. The app forgets the credentials whether or
    /// not the hub answered.
    public func signOut() async -> Bool {
        isClosed = true
        // A renewal in flight rotates the refresh token, so it is the new one that must be ended.
        if let running = renewal, let renewed = try? await running.value { credentials = renewed }
        return await credentials.revoke(via: transport)
    }

    func call<R: Decodable & Sendable>(_ tool: String, _ arguments: [String: Argument]) async throws(HubError) -> R {
        let data = try await post("tools/call", ["name": .tool(tool), "arguments": .arguments(arguments)], name: tool)
        guard let head = try? decoder.decode(Envelope<Head>.self, from: data), let result = head.result else {
            throw Self.rpcError(data)
        }
        if result.isError == true {
            guard let refusal = try? decoder.decode(Envelope<Called<Refusal>>.self, from: data).result else {
                throw .unreadable
            }
            throw .refused(refusal.structuredContent)
        }
        do {
            guard let called = try decoder.decode(Envelope<Called<R>>.self, from: data).result else {
                throw HubError.unreadable
            }
            return called.structuredContent
        } catch {
            throw .unreadable
        }
    }

    // MARK: - The wire

    private enum Param: Encodable {
        case tool(String)
        case arguments([String: Argument])
        case meta([String: MetaValue])

        func encode(to encoder: any Encoder) throws {
            var container = encoder.singleValueContainer()
            switch self {
            case .tool(let name): try container.encode(name)
            case .arguments(let values): try container.encode(values)
            case .meta(let values): try container.encode(values)
            }
        }
    }

    private enum MetaValue: Encodable {
        case text(String)
        case object([String: String])
        case empty

        func encode(to encoder: any Encoder) throws {
            var container = encoder.singleValueContainer()
            switch self {
            case .text(let value): try container.encode(value)
            case .object(let value): try container.encode(value)
            case .empty: try container.encode([String: String]())
            }
        }
    }

    private struct Request: Encodable {
        let jsonrpc = "2.0"
        let id: Int
        let method: String
        let params: [String: Param]
    }

    private func post(_ method: String, _ params: [String: Param], name: String?) async throws(HubError) -> Data {
        if isClosed { throw .signedOut }
        nextID += 1
        var params = params
        params["_meta"] = .meta([
            "io.modelcontextprotocol/protocolVersion": .text(Self.protocolVersion),
            "io.modelcontextprotocol/clientInfo": .object(["name": Self.clientName, "version": appVersion]),
            "io.modelcontextprotocol/clientCapabilities": .empty,
        ])
        let body: Data
        do {
            body = try JSONEncoder().encode(Request(id: nextID, method: method, params: params))
        } catch {
            throw .unreadable
        }
        var request = URLRequest(url: credentials.hub.at("/mcp"))
        request.httpMethod = "POST"
        request.httpBody = body
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("application/json, text/event-stream", forHTTPHeaderField: "Accept")
        request.setValue(Self.protocolVersion, forHTTPHeaderField: "MCP-Protocol-Version")
        request.setValue(method, forHTTPHeaderField: "MCP-Method")
        if let name { request.setValue(name, forHTTPHeaderField: "MCP-Name") }

        // Renewed first when due, and once more if the hub still says the token is not valid.
        for attempt in 0..<2 {
            let token = try await accessToken(renewing: attempt > 0)
            if isClosed { throw .signedOut }
            request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
            let data: Data, response: HTTPURLResponse
            do {
                (data, response) = try await transport.send(request)
            } catch {
                throw .unreachable
            }
            switch response.statusCode {
            case 200: return data
            case 401 where attempt == 0: continue
            case 401: throw .signedOut
            case 500...: throw .unreachable
            default: throw .unfit("The hub refused the app's request (HTTP \(response.statusCode)).")
            }
        }
        throw .signedOut
    }

    private func accessToken(renewing force: Bool) async throws(HubError) -> String {
        if isClosed { throw .signedOut }
        if !force && !credentials.due() { return credentials.accessToken }
        let task: Task<Credentials, any Error>
        if let running = renewal {
            task = running
        } else {
            let current = credentials, transport = transport
            task = Task { try await current.refreshed(via: transport) }
            renewal = task
        }
        defer { renewal = nil }
        do {
            let renewed = try await task.value
            // Whichever of this call and `signOut` resumes first, a closed hub keeps the renewed
            // tokens only for `signOut` to end, and never saves them.
            if isClosed {
                credentials = renewed
                throw HubError.signedOut
            }
            if renewed != credentials {
                credentials = renewed
                saved(renewed)
            }
            return renewed.accessToken
        } catch let error as HubError {
            throw error
        } catch {
            throw .unreachable
        }
    }

    private let decoder: JSONDecoder = {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return decoder
    }()

    static func rpcError(_ data: Data) -> HubError {
        if let error = try? JSONDecoder().decode(Envelope<Head>.self, from: data).error,
            error.code == -32022
        {
            return .version(hub: "of another protocol")
        }
        return .unreadable
    }

    /// `major.minor` of a version such as `0.1.0` or `0.2.0rc1`.
    static func minor(of version: String) -> String? {
        let parts = version.split(separator: ".", maxSplits: 2)
        guard parts.count >= 2, parts[0].allSatisfy(\.isNumber), !parts[0].isEmpty else { return nil }
        let minor = parts[1].prefix(while: \.isNumber)
        return minor.isEmpty ? nil : "\(parts[0]).\(minor)"
    }
}

private struct Envelope<R: Decodable>: Decodable {
    let result: R?
    let error: RPCError?
}

private struct RPCError: Decodable {
    let code: Int
}

private struct Head: Decodable {
    let isError: Bool?
}

private struct Called<R: Decodable>: Decodable {
    let structuredContent: R
}

private struct Discovered: Decodable {
    let supportedVersions: [String]
    let meta: Meta?

    struct Meta: Decodable {
        let serverInfo: ServerInfo?
        enum CodingKeys: String, CodingKey { case serverInfo = "io.modelcontextprotocol/serverInfo" }
    }

    struct ServerInfo: Decodable {
        let name: String
        let version: String
    }

    enum CodingKeys: String, CodingKey {
        case supportedVersions
        case meta = "_meta"
    }
}
