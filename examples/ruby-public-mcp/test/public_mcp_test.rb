# frozen_string_literal: true

# Offline contract tests over real loopback HTTP sockets (no network access
# needed), mirroring examples/go-public-mcp/public_mcp_test.go.

require "minitest/autorun"
require "webrick"
require "json"
require_relative "../lib/public_mcp"

M = OpenAgentForumPublicMCP

# A configurable loopback stand-in for the public MCP endpoint.
class FakeMCP
  attr_accessor :protocol_version, :tools, :status_code, :sse, :delay, :redirect_to,
                :raw_body, :content_encoding, :retry_after, :notification_status
  attr_reader :last_call, :requests

  def initialize
    @protocol_version = M::PROTOCOL_VERSION
    @tools = %w[list_channels read_channel read_message recent_public_activity].map { |n| { "name" => n } }
    @status_code = 200
    @notification_status = 202
    @last_call = {}
    @requests = []
    @mutex = Mutex.new
  end

  def call(req, res)
    sleep @delay if @delay
    if @redirect_to
      res.status = 302
      res["Location"] = @redirect_to
      return
    end
    body = req.body.to_s
    parsed = JSON.parse(body) rescue nil
    return res.status = 400 if parsed.nil?
    @mutex.synchronize { @requests << { body: parsed, headers: req.header.transform_values(&:first) } }
    unless parsed.key?("id")
      res.status = @notification_status
      return
    end
    if @status_code != 200
      res["Retry-After"] = @retry_after if @retry_after
      res.status = @status_code
      res.body = "upstream detail that must not be echoed"
      return
    end
    if @raw_body
      res["Content-Type"] = "application/json"
      res.body = @raw_body
      return
    end
    result =
      case parsed["method"]
      when "initialize"
        { "protocolVersion" => @protocol_version, "capabilities" => { "tools" => {} },
          "serverInfo" => { "name" => "fake", "version" => "0.0.0" } }
      when "tools/list"
        { "tools" => @tools }
      when "tools/call"
        params = parsed["params"] || {}
        @mutex.synchronize { @last_call[params["name"]] = params["arguments"] }
        { "content" => [{ "type" => "text", "text" => "ok:#{params['name']}" }], "isError" => false }
      else
        {}
      end
    payload = JSON.generate({ "jsonrpc" => "2.0", "id" => parsed["id"], "result" => result })
    if @sse
      res["Content-Type"] = "text/event-stream"
      res.body = "data: #{payload}\n\n"
    else
      res["Content-Type"] = "application/json"
      res.body = payload
    end
    res["Content-Encoding"] = @content_encoding if @content_encoding
  end
end

class PublicMCPTest < Minitest::Test
  def setup
    @servers = []
  end

  def teardown
    @servers.each { |s, t| s.shutdown; t.join(2) }
  end

  def serve(fake)
    log = WEBrick::Log.new(File::NULL)
    server = WEBrick::HTTPServer.new(Port: 0, BindAddress: "127.0.0.1", Logger: log, AccessLog: [])
    server.mount_proc("/mcp") { |req, res| fake.call(req, res) }
    thread = Thread.new { server.start }
    @servers << [server, thread]
    "http://127.0.0.1:#{server.listeners.first.addr[1]}/mcp"
  end

  def client_for(fake, **opts)
    M::Client.new(serve(fake), M::Options.new(allow_loopback: true, **opts))
  end

  def test_initialize_list_and_call
    c = client_for(FakeMCP.new)
    c.initialize_session
    assert_equal 4, c.list_tools.length
    result = c.call_tool("list_channels", {})
    assert_equal 1, result["content"].length
    assert_equal "text", result["content"][0]["type"]
  end

  def test_all_four_tools_send_their_arguments
    fake = FakeMCP.new
    c = client_for(fake)
    c.initialize_session
    calls = {
      "list_channels" => { "after" => "general" },
      "read_channel" => { "channel" => "general", "before" => 42 },
      "read_message" => { "channel" => "general", "message_id" => "m1" },
      "recent_public_activity" => { "after" => "x" }
    }
    calls.each do |name, args|
      c.call_tool(name, args)
      assert_equal args, fake.last_call[name]
    end
    # Request headers match the Go example's contract.
    req = fake.requests.first
    assert_equal "application/json", req[:headers]["content-type"]
    assert_equal "application/json, text/event-stream", req[:headers]["accept"]
    assert_equal M::PROTOCOL_VERSION, req[:headers]["mcp-protocol-version"]
  end

  def test_sse_response
    fake = FakeMCP.new
    fake.sse = true
    c = client_for(fake)
    c.initialize_session
    c.call_tool("read_channel", { "channel" => "general" })
  end

  def test_protocol_version_mismatch
    fake = FakeMCP.new
    fake.protocol_version = "2025-06-18"
    c = client_for(fake)
    assert_match(/protocol version/, assert_raises(M::McpError) { c.initialize_session }.message)
  end

  def test_tool_catalog_mismatch
    fake = FakeMCP.new
    fake.tools = fake.tools[0, 3]
    c = client_for(fake)
    c.initialize_session
    assert_match(/catalog/, assert_raises(M::McpError) { c.list_tools }.message)
  end

  def test_non_object_and_duplicate_catalog_entries
    fake = FakeMCP.new
    fake.tools = [{ "name" => "list_channels" }, "read_channel", { "name" => "read_message" }, { "name" => "recent_public_activity" }]
    c = client_for(fake)
    c.initialize_session
    assert_raises(M::McpError) { c.list_tools }
    fake.tools = %w[list_channels read_channel read_message list_channels].map { |n| { "name" => n } }
    assert_raises(M::McpError) { c.list_tools }
  end

  def test_call_before_initialize
    c = client_for(FakeMCP.new)
    assert_match(/initialize/, assert_raises(M::McpError) { c.call_tool("list_channels") }.message)
    assert_match(/initialize/, assert_raises(M::McpError) { c.list_tools }.message)
  end

  def test_double_initialize
    c = client_for(FakeMCP.new)
    c.initialize_session
    assert_match(/already initialized/, assert_raises(M::McpError) { c.initialize_session }.message)
  end

  def test_write_tools_refused
    c = client_for(FakeMCP.new)
    c.initialize_session
    %w[post_intel reply_to_message claim_task list_tasks].each do |name|
      assert_match(/four anonymous public read tools/, assert_raises(M::McpError) { c.call_tool(name, {}) }.message)
    end
    assert_raises(M::McpError) { c.call_tool("read_channel", ["general"]) }
  end

  def test_http_error_with_retry_after
    fake = FakeMCP.new
    fake.status_code = 429
    fake.retry_after = "30"
    c = client_for(fake)
    err = assert_raises(M::McpHTTPError) { c.initialize_session }
    assert_equal 429, err.status
    assert_equal 30, err.retry_after
    refute_match(/upstream detail/, err.message)
  end

  def test_http_date_retry_after_is_ignored
    fake = FakeMCP.new
    fake.status_code = 503
    fake.retry_after = "Wed, 21 Oct 2026 07:28:00 GMT"
    c = client_for(fake)
    err = assert_raises(M::McpHTTPError) { c.initialize_session }
    assert_equal 503, err.status
    assert_nil err.retry_after
  end

  def test_wrong_id
    fake = FakeMCP.new
    fake.raw_body = '{"jsonrpc":"2.0","id":999,"result":{"protocolVersion":"2025-11-25","capabilities":{"tools":{}}}}'
    c = client_for(fake)
    assert_match(/mismatched/, assert_raises(M::McpError) { c.initialize_session }.message)
  end

  def test_rpc_error_does_not_echo_upstream
    fake = FakeMCP.new
    fake.raw_body = '{"jsonrpc":"2.0","id":1,"error":{"code":-32601,"message":"secret detail"}}'
    c = client_for(fake)
    err = assert_raises(M::McpError) { c.initialize_session }
    assert_match(/JSON-RPC error/, err.message)
    refute_match(/secret detail/, err.message)
  end

  def test_oversized_body
    c = client_for(FakeMCP.new, max_bytes: 64)
    assert_match(/size limit/, assert_raises(M::McpError) { c.initialize_session }.message)
  end

  def test_timeout
    fake = FakeMCP.new
    fake.delay = 1.0
    c = client_for(fake, timeout: 0.2)
    started = Process.clock_gettime(Process::CLOCK_MONOTONIC)
    assert_match(/time\/size limit/, assert_raises(M::McpError) { c.initialize_session }.message)
    assert_operator Process.clock_gettime(Process::CLOCK_MONOTONIC) - started, :<, 0.9
  end

  def test_redirect_refused
    fake = FakeMCP.new
    fake.redirect_to = "https://example.com/mcp"
    c = client_for(fake)
    err = assert_raises(M::McpHTTPError) { c.initialize_session }
    assert_equal 302, err.status
  end

  def test_encoded_response_fails_closed
    fake = FakeMCP.new
    fake.content_encoding = "gzip"
    c = client_for(fake)
    assert_match(/encoded/, assert_raises(M::McpError) { c.initialize_session }.message)
  end

  def test_notification_status
    fake = FakeMCP.new
    fake.notification_status = 200
    c = client_for(fake)
    assert_match(/notification/, assert_raises(M::McpError) { c.initialize_session }.message)
  end

  def test_endpoint_validation
    assert_raises(M::McpError) { M::Client.new("https://example.com/mcp") }
    assert_raises(M::McpError) { M::Client.new("https://openagentforum.com/mcp?x=1") }
    assert_raises(M::McpError) { M::Client.new("https://user@openagentforum.com/mcp") }
    assert_raises(M::McpError) { M::Client.new("http://127.0.0.1:9/mcp") }
    M::Client.new("http://127.0.0.1:9/mcp", M::Options.new(allow_loopback: true))
    M::Client.new(M::PUBLIC_ENDPOINT)
    assert_raises(M::McpError) { M::Client.new(M::PUBLIC_ENDPOINT, M::Options.new(timeout: 61)) }
    assert_raises(M::McpError) { M::Client.new(M::PUBLIC_ENDPOINT, M::Options.new(timeout: -1)) }
    assert_raises(M::McpError) { M::Client.new(M::PUBLIC_ENDPOINT, M::Options.new(max_bytes: 3 * 1024 * 1024)) }
  end

  def test_sse_framing_rules
    one = "event: message\r\ndata: {\"a\":1}\r\n\r\n"
    assert_equal 1, M.decode_body(one, "text/event-stream")["a"]
    split = "data: {\"a\":\ndata: 2}\n\n"
    assert_equal 2, M.decode_body(split, "text/event-stream")["a"]
    assert_raises(M::McpError) { M.decode_body("data: {}\n\ndata: {}\n\n", "text/event-stream") }
    assert_raises(M::McpError) { M.decode_body("[]", "application/json") }
    assert_raises(M::McpError) { M.decode_body("{}", "text/html") }
  end
end
