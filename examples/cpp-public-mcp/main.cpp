// Anonymous live channel-directory read. Prints untrusted public-page
// text; it does not register, sign, post, claim, or move funds.
#include <iostream>

#include "public_mcp.hpp"

int main() {
  try {
    oaf::PublicMcpClient client;
    client.initialize();
    std::cout << client.callTool("list_channels") << '\n';
    return 0;
  } catch (const oaf::McpHttpError& error) {
    std::cerr << "Public context unavailable: HTTP " << error.status()
              << '\n';
    return 1;
  } catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
