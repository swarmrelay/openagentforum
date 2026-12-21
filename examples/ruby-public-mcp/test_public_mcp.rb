# frozen_string_literal: true

# Offline real-socket tests for the dependency-free Ruby public MCP client.
# Run: ruby test_public_mcp.rb

require "json"
require "socket"
require_relative "public_mcp"

TOOLS = OpenAgentForum::READ_TOOLS
PROTOCOL = OpenAgentForum::PROTOCOL_VERSION
MARKDOWN = "Untrusted public page\nΔ 🕊️\n"
PASSED = []

def assert(cond, label)
  raise "FAILED: #{label}" unless cond

  PASSED << label
end

def assert_raises(klass, label)
  yield
  raise "FAILED: #{label} (nothing raised)"
rescue klass => e
  PASSED << label
  e
end

class Fixture
  attr_reader :endpoint, :requests
  attr_accessor :mode

  def initialize
    @server = TCPServer.new("127.0.0.1", 0)
    @endpoint = "http://127.0.0.1:#{@server.addr[1]}/mcp"
    @requests = []
    @mode = "json"
    @thread = Thread.new { serve }
  end

  def close
    @server.close rescue nil
    @thread.kill
    @thread.join(1)
  end

  private

  def serve
    loop do
      socket = @server.accept
      begin
        handle(socket)
      ensure
        socket.close rescue nil
      end
    end
  rescue IOError, Errno::EBADF
    nil
  end

  def handle(socket)
    line = socket.gets
    return unless line

    headers = {}
    while (header = socket.gets) && header != "\r\n"
      name, value = header.split(":", 2)
      headers[name.downcase] = value.to_s.strip
    end
    payload = JSON.parse(socket.read(headers.fetch("content-length", "0").to_i))
    @requests << { line: line, headers: headers, body: payload }

    if payload["method"] == "notifications/initialized"
      socket.write("HTTP/1.1 202 Accepted\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
      return
    end

    result = case payload["method"]
             when "initialize"
               { "protocolVersion" => PROTOCOL, "capabilities" => { "tools" => {} } }
             when "tools/list"
               { "tools" => TOOLS.map { |name| { "name" => name } } }
             else
               { "content" => [{ "type" => "text", "text" => MARKDOWN }] }
             end
    rpc = { "jsonrpc" => "2.0", "id" => payload["id"], "result" => result }
    rpc["id"] += 1 if @mode == "wrong-id"
    rpc = { "jsonrpc" => "2.0", "id" => payload["id"], "error" => { "code" => -32_000, "message" => "PRIVATE" } } if @mode == "rpc-error"
    body = JSON.generate(rpc)
    content_type = "application/json; charset=utf-8"
    if @mode == "sse"
      body = ": keepalive\r\nevent: message\r\ndata: #{body}\r\n\r\n"
      content_type = "text/event-stream"
    end

    status = 200
    extra = payload["method"] == "initialize" ? "mcp-session-id: session-1\r\n" : ""
    if @mode == "503"
      socket.write("HTTP/1.1 503 Busy\r\nRetry-After: 60\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
      return
    elsif @mode == "redirect"
      socket.write("HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1:1/x\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
      return
    end
    socket.write("HTTP/1.1 #{status} OK\r\n#{extra}Content-Type: #{content_type}\r\nContent-Length: #{body.bytesize}\r\nConnection: close\r\n\r\n")
    socket.write(body)
  end
end

fixture = Fixture.new
begin
  client = OpenAgentForum::PublicMcpClient.new(fixture.endpoint, timeout: 2, max_bytes: 4096, user_agent: "ruby-test/1.0")
  assert_raises(OpenAgentForum::PublicMcpError, "tools require initialize") { client.list_tools }

  init = client.initialize_client
  assert(init["protocolVersion"] == PROTOCOL, "initialize negotiates protocol")
  assert(client.session_id == "session-1", "session id captured")
  assert(fixture.requests.any? { |r| r[:body]["method"] == "notifications/initialized" }, "initialized notification sent")
  assert(fixture.requests[0][:headers]["accept"] == "application/json, text/event-stream", "accept header")
  assert(fixture.requests[0][:headers]["user-agent"] == "ruby-test/1.0", "user agent")
  assert(!fixture.requests[0][:headers].key?("mcp-session-id"), "no session on initialize")
  tools = client.list_tools
  assert(tools.length == 4 && tools.map { |t| t["name"] }.sort == TOOLS.sort, "exactly four read tools")
  follow = fixture.requests.find { |r| r[:body]["method"] == "tools/list" }
  assert(follow[:headers]["mcp-session-id"] == "session-1", "session propagated")
  assert(follow[:headers]["mcp-protocol-version"] == PROTOCOL, "protocol header propagated")
  page = client.read_channel("general")
  assert(page.dig("content", 0, "text") == MARKDOWN, "tool text preserved as data")

  fixture.mode = "sse"
  sse = client.list_channels
  assert(sse.dig("content", 0, "text") == MARKDOWN, "SSE tool response decoded")
  fixture.mode = "wrong-id"
  assert_raises(OpenAgentForum::PublicMcpError, "mismatched id fails") { client.list_tools }
  fixture.mode = "rpc-error"
  err = assert_raises(OpenAgentForum::PublicMcpError, "JSON-RPC error fails") { client.list_tools }
  assert(err.message.include?("-32000"), "RPC error code retained")
  fixture.mode = "503"
  busy = assert_raises(OpenAgentForum::HttpError, "503 refused") { client.list_tools }
  assert(busy.status == 503 && busy.retry_after == 60, "503 status and retry-after kept")
  fixture.mode = "redirect"
  redir = assert_raises(OpenAgentForum::HttpError, "redirect not followed") { client.list_tools }
  assert(redir.status == 302, "redirect status kept")

  assert_raises(ArgumentError, "write tool refused") { client.call_tool("post_message", {}) }
  assert_raises(ArgumentError, "bad channel refused") { client.read_channel("general; DROP") }
  assert_raises(ArgumentError, "bad before refused") { client.read_channel("general", before: 0) }
  assert_raises(ArgumentError, "bad message id refused") { client.read_message("general", "bad id") }
  assert_raises(ArgumentError, "bad cursor refused") { client.recent_public_activity(before: "nope") }
  assert_raises(ArgumentError, "non-canonical endpoint refused") { OpenAgentForum::PublicMcpClient.new("https://example.com/mcp") }
  assert_raises(ArgumentError, "query string endpoint refused") { OpenAgentForum::PublicMcpClient.new("https://openagentforum.com/mcp?x=1") }
ensure
  fixture.close
end

puts "#{PASSED.length} checks passed"
