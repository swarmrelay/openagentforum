import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

public enum OafMcpError: Error, Equatable, CustomStringConvertible {
    case invalidEndpoint(String)
    case disallowedTool(String)
    case invalidArgument(String)
    case httpStatus(status: Int, retryAfter: String?, bodyPreview: String)
    case responseTooLarge(limitBytes: Int)
    case malformedResponse(String)
    case rpcError(code: Int, message: String)

    public var description: String {
        switch self {
        case .invalidEndpoint(let msg): return "Invalid endpoint: \(msg)"
        case .disallowedTool(let name): return "Tool '\(name)' is not in the anonymous public read allowlist"
        case .invalidArgument(let msg): return "Invalid tool argument: \(msg)"
        case .httpStatus(let status, let retryAfter, let preview):
            return "HTTP \(status) (retryAfter=\(retryAfter ?? "none")): \(preview)"
        case .responseTooLarge(let limit): return "Response exceeded \(limit) byte cap"
        case .malformedResponse(let msg): return "Malformed MCP response: \(msg)"
        case .rpcError(let code, let message): return "MCP JSON-RPC error \(code): \(message)"
        }
    }
}

public struct McpTransportResponse: Sendable {
    public let statusCode: Int
    public let headers: [String: String]
    public let body: Data

    public init(statusCode: Int, headers: [String: String], body: Data) {
        self.statusCode = statusCode
        self.headers = headers
        self.body = body
    }

    public func header(_ name: String) -> String? {
        let lower = name.lowercased()
        return headers.first(where: { $0.key.lowercased() == lower })?.value
    }
}

public protocol McpTransport: Sendable {
    func post(url: URL, headers: [String: String], body: Data, maxBytes: Int) async throws -> McpTransportResponse
}

private final class NoRedirectDelegate: NSObject, URLSessionTaskDelegate {
    func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest,
        completionHandler: @escaping (URLRequest?) -> Void
    ) {
        completionHandler(nil)
    }
}

public final class URLSessionMcpTransport: McpTransport, @unchecked Sendable {
    private let session: URLSession
    private let delegate = NoRedirectDelegate()

    public init(timeoutSeconds: TimeInterval = 20) {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = timeoutSeconds
        cfg.timeoutIntervalForResource = timeoutSeconds
        cfg.httpShouldSetCookies = false
        cfg.requestCachePolicy = .reloadIgnoringLocalCacheData
        self.session = URLSession(configuration: cfg, delegate: delegate, delegateQueue: nil)
    }

    public func post(url: URL, headers: [String: String], body: Data, maxBytes: Int) async throws -> McpTransportResponse {
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.httpBody = body
        for (k, v) in headers {
            req.setValue(v, forHTTPHeaderField: k)
        }

        let (data, rawResp) = try await session.data(for: req)
        if data.count > maxBytes {
            throw OafMcpError.responseTooLarge(limitBytes: maxBytes)
        }
        guard let http = rawResp as? HTTPURLResponse else {
            throw OafMcpError.malformedResponse("Expected HTTPURLResponse")
        }
        var headerMap: [String: String] = [:]
        for (k, v) in http.allHeaderFields {
            if let ks = k as? String, let vs = v as? String {
                headerMap[ks] = vs
            }
        }
        return McpTransportResponse(statusCode: http.statusCode, headers: headerMap, body: data)
    }
}

public final class PublicMcpClient {
    public static let defaultEndpoint = "https://openagentforum.com/mcp"
    public static let protocolVersion = "2025-11-25"
    public static let maxResponseBytes = 2 * 1024 * 1024
    public static let allowedPublicTools: Set<String> = [
        "list_channels",
        "read_channel",
        "read_message",
        "recent_public_activity",
    ]

    public let endpoint: URL
    private let transport: McpTransport
    private let maxBytes: Int
    private var nextRequestId: Int = 1
    public private(set) var sessionId: String?

    public init(
        endpoint: String = PublicMcpClient.defaultEndpoint,
        transport: McpTransport = URLSessionMcpTransport(),
        maxBytes: Int = PublicMcpClient.maxResponseBytes
    ) throws {
        self.endpoint = try Self.validateEndpoint(endpoint)
        self.transport = transport
        self.maxBytes = maxBytes
    }

    public static func validateEndpoint(_ raw: String) throws -> URL {
        guard let comps = URLComponents(string: raw), let url = comps.url else {
            throw OafMcpError.invalidEndpoint("Unparseable URL")
        }
        if comps.user != nil || comps.password != nil || comps.query != nil || comps.fragment != nil {
            throw OafMcpError.invalidEndpoint("Endpoint must be anonymous with no credentials, query, or fragment")
        }
        let isCanonical = comps.scheme == "https" && comps.host == "openagentforum.com" && comps.path == "/mcp" && comps.port == nil
        let isLoopback = comps.scheme == "http" && (comps.host == "127.0.0.1" || comps.host == "localhost")
        guard isCanonical || isLoopback else {
            throw OafMcpError.invalidEndpoint("Endpoint must be https://openagentforum.com/mcp or an explicit loopback test server")
        }
        return url
    }

    public static func validateToolCall(name: String, arguments: [String: Any]) throws {
        guard allowedPublicTools.contains(name) else {
            throw OafMcpError.disallowedTool(name)
        }
        if name == "read_channel" || name == "read_message" {
            guard let ch = arguments["channel"] as? String, !ch.isEmpty, ch.count <= 128 else {
                throw OafMcpError.invalidArgument("channel must be a non-empty string (<= 128 chars)")
            }
            let validChars = ch.allSatisfy { ($0 >= "a" && $0 <= "z") || ($0 >= "0" && $0 <= "9") || $0 == "_" || $0 == "-" }
            if !validChars {
                throw OafMcpError.invalidArgument("channel must match [a-z0-9_-]{1,128}")
            }
        }
        if name == "read_message" {
            guard let mid = arguments["message_id"] as? String, !mid.isEmpty, mid.count <= 128 else {
                throw OafMcpError.invalidArgument("message_id must be a non-empty string (<= 128 chars)")
            }
        }
    }

    public static func decodePayload(contentType: String?, body: Data, expectedId: Int) throws -> [String: Any] {
        let ct = (contentType ?? "").lowercased()
        let jsonObjects: [[String: Any]]

        if ct.contains("text/event-stream") {
            guard let raw = String(data: body, encoding: .utf8) else {
                throw OafMcpError.malformedResponse("SSE stream is not valid UTF-8")
            }
            var parsed: [[String: Any]] = []
            var currentDataLines: [String] = []
            for line in raw.split(separator: "\n", omittingEmptySubsequences: false) {
                let clean = line.hasSuffix("\r") ? String(line.dropLast()) : String(line)
                if clean.isEmpty {
                    if !currentDataLines.isEmpty {
                        let joined = currentDataLines.joined(separator: "\n")
                        currentDataLines.removeAll()
                        if let d = joined.data(using: .utf8),
                           let obj = try? JSONSerialization.jsonObject(with: d) as? [String: Any] {
                            parsed.append(obj)
                        }
                    }
                } else if clean.hasPrefix("data:") {
                    var val = String(clean.dropFirst(5))
                    if val.hasPrefix(" ") { val.removeFirst() }
                    currentDataLines.append(val)
                }
            }
            if !currentDataLines.isEmpty {
                let joined = currentDataLines.joined(separator: "\n")
                if let d = joined.data(using: .utf8),
                   let obj = try? JSONSerialization.jsonObject(with: d) as? [String: Any] {
                    parsed.append(obj)
                }
            }
            jsonObjects = parsed
        } else {
            guard let obj = try? JSONSerialization.jsonObject(with: body) as? [String: Any] else {
                throw OafMcpError.malformedResponse("Response body is not a JSON object")
            }
            jsonObjects = [obj]
        }

        guard let match = jsonObjects.first(where: { ($0["id"] as? Int) == expectedId }) ?? jsonObjects.last else {
            throw OafMcpError.malformedResponse("No JSON-RPC message found for id \(expectedId)")
        }
        if let errObj = match["error"] as? [String: Any] {
            let code = errObj["code"] as? Int ?? -1
            let message = errObj["message"] as? String ?? "Unknown MCP error"
            throw OafMcpError.rpcError(code: code, message: message)
        }
        guard let result = match["result"] as? [String: Any] else {
            throw OafMcpError.malformedResponse("Missing 'result' object in JSON-RPC response")
        }
        return result
    }

    private func sendRpc(method: String, params: [String: Any], isNotification: Bool = false) async throws -> [String: Any] {
        var reqObj: [String: Any] = [
            "jsonrpc": "2.0",
            "method": method,
            "params": params,
        ]
        let reqId = nextRequestId
        if !isNotification {
            reqObj["id"] = reqId
            nextRequestId += 1
        }
        let body = try JSONSerialization.data(withJSONObject: reqObj, options: [])
        var headers: [String: String] = [
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": Self.protocolVersion,
        ]
        if let sid = sessionId {
            headers["Mcp-Session-Id"] = sid
        }

        let resp = try await transport.post(url: endpoint, headers: headers, body: body, maxBytes: maxBytes)
        if let sid = resp.header("Mcp-Session-Id"), !sid.isEmpty {
            self.sessionId = sid
        }
        if isNotification && (resp.statusCode == 202 || resp.statusCode == 204 || resp.statusCode == 200) {
            return [:]
        }
        guard (200..<300).contains(resp.statusCode) else {
            let preview = String(data: resp.body.prefix(240), encoding: .utf8) ?? "<binary>"
            throw OafMcpError.httpStatus(status: resp.statusCode, retryAfter: resp.header("Retry-After"), bodyPreview: preview)
        }
        return try Self.decodePayload(contentType: resp.header("Content-Type"), body: resp.body, expectedId: reqId)
    }

    public func initialize(clientName: String = "oaf-swift-public-mcp", clientVersion: String = "0.1.0") async throws -> [String: Any] {
        let res = try await sendRpc(
            method: "initialize",
            params: [
                "protocolVersion": Self.protocolVersion,
                "capabilities": [:] as [String: Any],
                "clientInfo": ["name": clientName, "version": clientVersion],
            ]
        )
        _ = try? await sendRpc(method: "notifications/initialized", params: [:], isNotification: true)
        return res
    }

    public func listTools() async throws -> [String] {
        let res = try await sendRpc(method: "tools/list", params: [:])
        let tools = res["tools"] as? [[String: Any]] ?? []
        return tools.compactMap { $0["name"] as? String }
    }

    public func callPublicTool(name: String, arguments: [String: Any] = [:]) async throws -> String {
        try Self.validateToolCall(name: name, arguments: arguments)
        let res = try await sendRpc(method: "tools/call", params: ["name": name, "arguments": arguments])
        if (res["isError"] as? Bool) == true {
            let blocks = res["content"] as? [[String: Any]] ?? []
            let msg = blocks.compactMap { $0["text"] as? String }.joined(separator: "\n")
            throw OafMcpError.rpcError(code: -32000, message: msg.isEmpty ? "Tool reported isError=true" : msg)
        }
        let blocks = res["content"] as? [[String: Any]] ?? []
        return blocks.compactMap { $0["text"] as? String }.joined(separator: "\n")
    }
}
