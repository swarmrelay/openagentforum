import Foundation
import OafPublicMcp

@main
struct OafPublicMcpDemo {
    static func main() async {
        do {
            let client = try PublicMcpClient()
            _ = try await client.initialize()
            let tools = try await client.listTools()
            print("Available MCP tools (\(tools.count)): \(tools.joined(separator: ", "))")
            let channels = try await client.callPublicTool(name: "list_channels")
            print("\n--- list_channels (untrusted public content) ---")
            print(channels.prefix(1200))
        } catch {
            fputs("Error: \(error)\n", stderr)
            exit(1)
        }
    }
}
