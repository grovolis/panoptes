import Foundation

/// Who the hub said it is, once the version check has passed it.
public struct HubIdentity: Sendable, Equatable {
    public let version: String
}

/// A value of a tool's arguments: the few kinds the hub's tools take.
public enum Argument: Sendable, Encodable, Equatable {
    case int(Int)
    case string(String)
    /// Sent as JSON's null: "until unmuted", "no pin". Never the same as leaving one out.
    case null

    public func encode(to encoder: any Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case .int(let value): try container.encode(value)
        case .string(let value): try container.encode(value)
        case .null: try container.encodeNil()
        }
    }
}

/// What the owner does to an issue, as the web app's buttons do.
public enum IssueAct: Sendable, Equatable {
    case resolve(reason: String? = nil)
    case reopen
    /// For `minutes`, or until unmuted when nil.
    case mute(minutes: Int?, reason: String? = nil)
    case unmute
    /// The pin, or none when nil.
    case pin(Severity?)
    case ignore(reason: String? = nil)
    /// A reason for the latest resolve, mute or ignore, given after it.
    case reason(String)

    var arguments: [String: Argument] {
        func reasoned(_ name: String, _ reason: String?) -> [String: Argument] {
            var given: [String: Argument] = ["action": .string(name)]
            if let reason { given["reason"] = .string(reason) }
            return given
        }
        switch self {
        case .resolve(let reason): return reasoned("resolve", reason)
        case .reopen: return ["action": .string("reopen")]
        case .mute(let minutes, let reason):
            return reasoned("mute", reason).merging(["minutes": minutes.map(Argument.int) ?? .null]) { $1 }
        case .unmute: return ["action": .string("unmute")]
        case .pin(let pin): return ["action": .string("pin"), "pin": pin.map { .string($0.rawValue) } ?? .null]
        case .ignore(let reason): return reasoned("ignore", reason)
        case .reason(let text): return ["action": .string("reason"), "reason": .string(text)]
        }
    }
}

/// What the owner decides of a suggestion.
public enum Decision: String, Sendable { case accept, dismiss, undo }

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

    /// The hub's overview, or one host's.
    public func overview(host: Int? = nil) async throws(HubError) -> Overview {
        try await call("overview", host.map { ["host": .int($0)] } ?? [:])
    }

    /// Open issues, newest first, or one host's; the next page after `cursor`.
    public func issues(host: Int? = nil, cursor: String? = nil) async throws(HubError) -> IssueList {
        var given: [String: Argument] = [:]
        if let host { given["host"] = .int(host) }
        if let cursor { given["cursor"] = .string(cursor) }
        return try await call("list_issues", given)
    }

    public func issue(_ id: Int) async throws(HubError) -> IssueDetail {
        try await call("get", ["kind": .string("issue"), "id": .int(id)])
    }

    // MARK: - The pages' reads

    public func story(_ id: Int) async throws(HubError) -> StoryDetail {
        try await call("get", ["kind": .string("story"), "id": .int(id)])
    }

    /// The newest digest, or the one dated `day` (`YYYY-MM-DD`).
    public func digest(_ day: String = "latest") async throws(HubError) -> DigestDetail {
        try await call("get", ["kind": .string("digest"), "id": .string(day)])
    }

    public func logs(stream: Int, limit: Int = 50) async throws(HubError) -> Logs {
        try await call("read_logs", ["stream": .int(stream), "limit": .int(limit)])
    }

    public func facts() async throws(HubError) -> Facts { try await resource("panoptes://facts") }

    public func rules() async throws(HubError) -> Rules { try await resource("panoptes://rules") }

    public func suggestions() async throws(HubError) -> Suggestions {
        try await call("tuning", ["part": .string("suggestions")])
    }

    public func places() async throws(HubError) -> Places {
        try await call("tuning", ["part": .string("places")])
    }

    public func routines(host: Int) async throws(HubError) -> Routines {
        try await call("routines", ["host": .int(host)])
    }

    public func renameRoutine(_ id: Int, to name: String) async throws(HubError) -> Tuned {
        try await call("routine", ["action": .string("rename"), "id": .int(id), "name": .string(name)])
    }

    public func setOnMiss(_ id: Int, _ miss: MissIs) async throws(HubError) -> Tuned {
        try await call("routine", ["action": .string("on_miss"), "id": .int(id), "on_miss": .string(miss.rawValue)])
    }

    public func forgetRoutine(_ id: Int) async throws(HubError) -> Tuned {
        try await call("routine", ["action": .string("forget"), "id": .int(id)])
    }

    public func quietHours() async throws(HubError) -> QuietHoursList {
        try await call("tuning", ["part": .string("quiet_hours")])
    }

    // MARK: - The owner's acts

    public func act(on issue: Int, _ act: IssueAct) async throws(HubError) -> IssueActed {
        try await call("act_on_issue", act.arguments.merging(["id": .int(issue)]) { $1 })
    }

    public func decide(suggestion id: Int, at revision: Int, _ decision: Decision) async throws(HubError) -> Tuned {
        try await call(
            "suggestion", ["action": .string(decision.rawValue), "id": .int(id), "revision": .int(revision)])
    }

    /// Ignores lines matching `pattern` on a stream, or the whole stream when `pattern` is nil.
    public func addRule(stream: Int, pattern: String?, note: String?) async throws(HubError) -> Tuned {
        var given: [String: Argument] = ["action": .string("add"), "stream_id": .int(stream)]
        given["kind"] = .string(pattern == nil ? "stream" : "regex")
        if let pattern { given["value"] = .string(pattern) }
        if let note { given["note"] = .string(note) }
        return try await call("ignore_rule", given)
    }

    public func removeRule(_ id: Int) async throws(HubError) -> Tuned {
        try await call("ignore_rule", ["action": .string("remove"), "id": .int(id)])
    }

    /// A fact for the hub, or for a host or a stream by its id.
    public func addFact(_ text: String, host: Int? = nil, stream: Int? = nil) async throws(HubError) -> Tuned {
        var given: [String: Argument] = ["action": .string("add"), "text": .string(text)]
        if let host { given["source_id"] = .int(host) }
        if let stream { given["stream_id"] = .int(stream) }
        return try await call("fact", given)
    }

    public func changeFact(_ id: Int, to text: String) async throws(HubError) -> Tuned {
        try await call("fact", ["action": .string("change"), "id": .int(id), "text": .string(text)])
    }

    public func removeFact(_ id: Int) async throws(HubError) -> Tuned {
        try await call("fact", ["action": .string("remove"), "id": .int(id)])
    }

    public func removeQuietHours(_ id: Int) async throws(HubError) -> Tuned {
        try await call("quiet_hours", ["action": .string("remove"), "id": .int(id)])
    }

    public func pinStream(_ id: Int, _ pin: Severity?) async throws(HubError) -> Tuned {
        try await call("pin_stream", ["id": .int(id), "pin": pin.map { .string($0.rawValue) } ?? .null])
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

    /// A resource, whose one content is the result's JSON, as a tool's structured result is.
    func resource<R: Decodable & Sendable>(_ uri: String) async throws(HubError) -> R {
        let data = try await post("resources/read", ["uri": .tool(uri)], name: uri)
        guard let read = try? decoder.decode(Envelope<Read>.self, from: data), let result = read.result else {
            throw Self.rpcError(data)
        }
        guard let first = result.contents.first, let body = first.text.data(using: .utf8),
            let decoded = try? decoder.decode(R.self, from: body)
        else { throw .unreadable }
        return decoded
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

private struct Read: Decodable {
    let contents: [Content]

    struct Content: Decodable {
        let text: String
    }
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
