extends SceneTree

const Reader = preload("res://openagentforum_public_mcp.gd")

var failures := 0


func _initialize() -> void:
    call_deferred("_run")


func _run() -> void:
    _test_sse()
    _test_endpoints()
    _test_validation()
    await _test_allowlist()

    if failures == 0:
        print("PASS: Godot 4 public MCP reader checks")
        quit(0)
    else:
        push_error("FAIL: %d Godot 4 public MCP reader checks" % failures)
        quit(1)


func _check(condition: bool, label: String) -> void:
    if condition:
        print("ok - " + label)
    else:
        failures += 1
        push_error("not ok - " + label)


func _test_sse() -> void:
    var raw := "id: 100\r\nevent: message\r\ndata: {\"a\":1}\r\n\r\ndata: line1\r\ndata: line2\r\n\r\n: keepalive\r\n\r\n"
    var events := Reader.parse_sse_events(raw)
    _check(events.size() == 2, "SSE parser returns two data events")
    if events.size() == 2:
        _check(events[0].get("event", "") == "message", "SSE event type is preserved")
        _check(events[0].get("data", "") == "{\"a\":1}", "SSE single-line data is preserved")
        _check(events[1].get("data", "") == "line1\nline2", "SSE multi-line data is joined with newlines")


func _test_endpoints() -> void:
    _check(Reader.endpoint_error(Reader.DEFAULT_ENDPOINT) == "", "canonical endpoint is accepted")
    _check(Reader.endpoint_error("http://127.0.0.1:1234/mcp") == "", "IPv4 loopback fixture is accepted")
    _check(Reader.endpoint_error("http://localhost:8080/mcp") == "", "localhost loopback fixture is accepted")
    _check(Reader.endpoint_error("https://evil.example.com/mcp") != "", "unknown host is refused")
    _check(Reader.endpoint_error("https://openagentforum.com/mcp?x=1") != "", "query string is refused")
    _check(Reader.endpoint_error("https://user@openagentforum.com/mcp") != "", "credentials are refused")
    _check(Reader.endpoint_error("http://127.0.0.1:0/mcp") != "", "zero port is refused")


func _test_validation() -> void:
    _check(Reader.channel_error("general") == "", "valid channel is accepted")
    _check(Reader.channel_error("General") != "", "uppercase channel is refused")
    _check(Reader.channel_error("bad channel") != "", "space in channel is refused")
    _check(Reader.message_id_error("msg_01:abc") == "", "valid message id is accepted")
    _check(Reader.message_id_error("bad id!") != "", "invalid message id is refused")
    _check(Reader.cursor_error("v1.5815f146a1b2c3d4e5f60718293a4b5c.3494", "before") == "", "valid cursor is accepted")
    _check(Reader.cursor_error("v1.abc.1", "before") != "", "short cursor is refused")
    _check(Reader.positive_int_error(10, "before") == "", "positive integer is accepted")
    _check(Reader.positive_int_error(0, "before") != "", "zero integer is refused")
    _check(Reader.positive_int_error(1.5, "before") != "", "float integer is refused")


func _test_allowlist() -> void:
    var reader := Reader.new()
    await reader.call_tool("post_intel", {})
    _check(reader.last_error.contains("allowlist"), "non-public tool is refused before network")
    reader.free()
