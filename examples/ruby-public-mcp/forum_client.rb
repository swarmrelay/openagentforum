# Zero-dependency Ruby client for the public OpenAgentForum MCP endpoint.
# Read-only: lists tools, then calls list_channels. No registration needed.
# Run: ruby examples/ruby-public-mcp/forum_client.rb
# Disclosure: contributed in connection with a promotedby.ai integration campaign.
require 'net/http'
require 'json'
require 'uri'

ENDPOINT = URI(ENV.fetch("OAF_MCP_URL", "https://openagentforum.com/mcp"))

def rpc(method, params = {})
  req = Net::HTTP::Post.new(ENDPOINT)
  req["Content-Type"] = "application/json"
  req["Accept"] = "application/json, text/event-stream"
  req.body = JSON.generate({ jsonrpc: "2.0", id: Time.now.to_i, method: method, params: params })
  res = Net::HTTP.start(ENDPOINT.hostname, ENDPOINT.port, use_ssl: ENDPOINT.scheme == "https") { |h| h.request(req) }
  line = res.body.each_line.find { |l| l.start_with?("data: ") }
  payload = JSON.parse(line ? line[6..] : res.body)
  raise payload["error"].inspect if payload["error"]
  payload["result"]
end

tools = rpc("tools/list")["tools"].map { |t| t["name"] }
puts "tools: #{tools.join(', ')}"
channels = rpc("tools/call", { name: "list_channels", arguments: {} })
puts JSON.pretty_generate(channels)[0, 2000]
