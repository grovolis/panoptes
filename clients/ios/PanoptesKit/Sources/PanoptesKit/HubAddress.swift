import Foundation

/// A hub's address as the owner typed it, held to what the hub signs a client in at: its own
/// origin, over https, or over plain http only on this device's loopback interface (a hub run on
/// the Mac the Simulator runs on).
public struct HubAddress: Sendable, Hashable, Codable {
    /// `scheme://host[:port]`, lower case, with no path.
    public let origin: String

    public init(_ typed: String) throws(HubError) {
        let trimmed = typed.trimmingCharacters(in: .whitespacesAndNewlines)
        let text = trimmed.contains("://") ? trimmed : "https://\(trimmed)"
        guard let parts = URLComponents(string: text),
            let scheme = parts.scheme?.lowercased(),
            let named = parts.host?.lowercased(), !named.isEmpty
        else { throw .address(Self.unreadable) }
        // Foundation keeps an IPv6 address's brackets on some systems and not on others.
        let host = named.hasPrefix("[") && named.hasSuffix("]") ? String(named.dropFirst().dropLast()) : named
        guard parts.user == nil, parts.password == nil, parts.query == nil, parts.fragment == nil,
            parts.path.isEmpty || parts.path == "/"
        else { throw .address(Self.notOrigin) }
        guard scheme == "https" || (scheme == "http" && Self.loopback.contains(host)) else {
            throw .address(Self.notHTTPS)
        }
        let shownHost = host.contains(":") ? "[\(host)]" : host
        let port = parts.port.map { ":\($0)" } ?? ""
        origin = "\(scheme)://\(shownHost)\(port)"
    }

    public var url: URL { URL(string: origin)! }

    func at(_ path: String) -> URL { URL(string: origin + path)! }

    static let loopback: Set<String> = ["127.0.0.1", "localhost", "::1"]
    static let unreadable = "That is not an address. Give the hub's address, such as https://panoptes.example.net."
    static let notOrigin = "Give the hub's address alone, with no path or anything after it."
    static let notHTTPS = "The app signs in only at an https:// address, since the code and tokens would otherwise cross the network in clear."
}
