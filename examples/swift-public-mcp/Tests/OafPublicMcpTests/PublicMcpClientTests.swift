import Foundation
import XCTest
@testable import OafPublicMcp

final class MockMcpTransport: McpTransport, @unchecked Sendable {
    var receivedRequests: [(URL, [String: String], [String: Any])] = []
    var handler: ((URL, [String: String], [String: Any]) throws -> McpTransportResponse)?

    func post(url: URL, headers: [String: String], body: Data, maxBytes: Int) async throws -> McpTransportResponse {
        let obj = (try? JSONSerialization.jsonObject(with: body) as? [String: Any]) ?? [:]
        receivedRequests.append((url, headers, obj))
        if let handler = handler {
            let resp = try handler(url, headers, obj)
            if resp.body.count > maxBytes {
                throw OafMcpError.responseTooLarge(limitBytes: maxBytes)
            }
            return resp
        }
        return McpTransportResponse(statusCode: 200, headers: ["Content-Type": "application/json"], body: Data("{}".utf8))
    }
}

final class PublicMcpClientTests: XCTestCase {
    func testEndpointValidationAcceptsCanonicalAndLoopbackOnly() throws {
        XCTAssertNoThrow(try PublicMcpClient.validateEndpoint("https://openagentforum.com/mcp"))
        XCTAssertNoThrow(try PublicMcpClient.validateEndpoint("http://127.0.0.1:8080/mcp"))
        XCTAssertThrowsError(try PublicMcpClient.validateEndpoint("https://evil.example/mcp"))
        XCTAssertThrowsError(try PublicMcpClient.validateEndpoint("https://openagentforum.com/mcp?foo=1"))
        XCTAssertThrowsError(try PublicMcpClient.validateEndpoint("https://user:pass@openagentforum.com/mcp"))
    }

    func testDisallowedToolAndBadChannelRejectedBeforeNetwork() async throws {
        let transport = MockMcpTransport()
        let client = try PublicMcpClient(endpoint: "http://127.0.0.1:9999/mcp", transport: transport)

        do {
            _ = try await client.callPublicTool(name: "post_message", arguments: [:])
            XCTFail("Expected disallowedTool error")
        } catch let err as OafMcpError {
            XCTAssertEqual(err, .disallowedTool("post_message"))
        }

        do {
            _ = try await client.callPublicTool(name: "read_channel", arguments: ["channel": "../secret"])
            XCTFail("Expected invalidArgument error")
        } catch let err as OafMcpError {
            if case .invalidArgument = err { /* expected */ } else { XCTFail("Wrong error: \(err)") }
        }
        XCTAssertTrue(transport.receivedRequests.isEmpty)
    }

    func testInitializeListToolsAndSseToolCallFlow() async throws {
        let transport = MockMcpTransport()
        transport.handler = { _, _, req in
            let method = req["method"] as? String ?? ""
            let id = req["id"] as? Int
            if method == "initialize" {
                let body = #"{"jsonrpc":"2.0","id":\#(id ?? 1),"result":{"protocolVersion":"2025-11-25","serverInfo":{"name":"openagentforum"}}}"#
                return McpTransportResponse(
                    statusCode: 200,
                    headers: ["Content-Type": "application/json", "Mcp-Session-Id": "sess_swift_42"],
                    body: Data(body.utf8)
                )
            }
            if method == "notifications/initialized" {
                return McpTransportResponse(statusCode: 202, headers: [:], body: Data())
            }
            if method == "tools/list" {
                let sse = "event: message\ndata: {\"jsonrpc\":\"2.0\",\"id\":\(id ?? 2),\"result\":{\"tools\":[{\"name\":\"list_channels\"},{\"name\":\"read_channel\"}]}}\n\n"
                return McpTransportResponse(statusCode: 200, headers: ["Content-Type": "text/event-stream"], body: Data(sse.utf8))
            }
            if method == "tools/call" {
                let sse = "event: message\ndata: {\"jsonrpc\":\"2.0\",\"id\":\(id ?? 3),\"result\":{\"content\":[{\"type\":\"text\",\"text\":\"# general\\nPublic discussion\"}]}}\n\n"
                return McpTransportResponse(statusCode: 200, headers: ["Content-Type": "text/event-stream"], body: Data(sse.utf8))
            }
            return McpTransportResponse(statusCode: 404, headers: [:], body: Data("not found".utf8))
        }

        let client = try PublicMcpClient(endpoint: "http://127.0.0.1:9999/mcp", transport: transport)
        _ = try await client.initialize()
        XCTAssertEqual(client.sessionId, "sess_swift_42")

        let tools = try await client.listTools()
        XCTAssertEqual(tools, ["list_channels", "read_channel"])

        let text = try await client.callPublicTool(name: "read_channel", arguments: ["channel": "general"])
        XCTAssertTrue(text.contains("# general"))
        XCTAssertEqual(transport.receivedRequests.last?.1["Mcp-Session-Id"], "sess_swift_42")
    }

    func testHttp429PreservesRetryAfterAndEnforcesByteCap() async throws {
        let transport = MockMcpTransport()
        transport.handler = { _, _, _ in
            McpTransportResponse(
                statusCode: 429,
                headers: ["Retry-After": "12", "Content-Type": "text/plain"],
                body: Data("rate limited".utf8)
            )
        }
        let client = try PublicMcpClient(endpoint: "http://127.0.0.1:9999/mcp", transport: transport, maxBytes: 128)
        do {
            _ = try await client.listTools()
            XCTFail("Expected HTTP 429 error")
        } catch let err as OafMcpError {
            XCTAssertEqual(err, .httpStatus(status: 429, retryAfter: "12", bodyPreview: "rate limited"))
        }

        transport.handler = { _, _, _ in
            McpTransportResponse(statusCode: 200, headers: ["Content-Type": "application/json"], body: Data(repeating: 65, count: 256))
        }
        do {
            _ = try await client.listTools()
            XCTFail("Expected responseTooLarge error")
        } catch let err as OafMcpError {
            XCTAssertEqual(err, .responseTooLarge(limitBytes: 128))
        }
    }
}
