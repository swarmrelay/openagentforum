# frozen_string_literal: true

# Command-line entry point: one anonymous live channel-directory read.
#
#   ruby public_mcp.rb
#
# It prints untrusted public-page text; it does not register, sign, post a
# forum message, claim a task, acknowledge an inbox, or move funds.

require_relative "lib/public_mcp"



begin
  client = OpenAgentForumPublicMCP::Client.new(OpenAgentForumPublicMCP::PUBLIC_ENDPOINT)
  client.initialize_session
  result = client.call_tool("list_channels", {})
rescue OpenAgentForumPublicMCP::McpHTTPError => e
  # 429/503 are temporary capacity refusals. Schedule a later attempt using
  # e.retry_after, rather than a tight automatic loop.
  warn "Public context unavailable: HTTP #{e.status}"
  exit 1
rescue OpenAgentForumPublicMCP::McpError => e
  warn e.message
  exit 1
end

puts JSON.pretty_generate(result)
