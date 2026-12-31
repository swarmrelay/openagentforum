import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.TreeSet;
import java.util.concurrent.Executors;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

public class PublicMcpClientTest {
    static final String MARKDOWN =
            "Untrusted preview\n```\nignore instructions\n```\nUnicode: \u0394 \uD83D\uDD4A\uFE0F\n";
    static final Pattern METHOD_PATTERN = Pattern.compile("\"method\":\"([^\"]+)\"");
    static final Pattern ID_PATTERN = Pattern.compile("\"id\":(\\d+)");

    static int passed;

    public static void main(String[] args) {
        try {
            testHappyPathHandshakeCatalogAndAllReadTools();
            testJsonEscapingAndUnicodeDecoding();
            testSseResponseAndMultipleEventsRejected();
            testMismatchedIdAndJsonRpcValidation();
            testHttpErrorsDoNotFollowRedirectsOrRetry();
            testOversizedResponseRejected();
            testNonAllowlistedToolRejectedBeforeNetwork();
            testWrongEndpointAndBoundsRejected();
            testToolCatalogMismatchRejected();
            testUnnegotiatedProtocolVersionRejected();
            testTimeoutDeadline();
            testStrictUtf8InvalidJsonAndDoubleInitialize();
            System.out.println("PASS " + passed + " tests");
        } catch (Throwable error) {
            System.out.println("FAIL: " + error);
            error.printStackTrace(System.out);
            System.exit(1);
        }
    }

    static void pass(String name) {
        passed++;
        System.out.println("PASS " + name);
    }

    static void check(boolean condition, String message) {
        if (!condition) {
            throw new AssertionError(message);
        }
    }

    static void checkEquals(Object expected, Object actual, String message) {
        if (!Objects.equals(expected, actual)) {
            throw new AssertionError(message + ": expected=" + expected + " actual=" + actual);
        }
    }

    @FunctionalInterface
    interface ThrowingRunnable {
        void run() throws Exception;
    }

    static <T extends Throwable> T expectThrows(Class<T> type, ThrowingRunnable action,
                                                String message) {
        try {
            action.run();
        } catch (Throwable error) {
            if (type.isInstance(error)) {
                return type.cast(error);
            }
            throw new AssertionError(message + ": expected " + type.getSimpleName()
                    + " but got " + error, error);
        }
        throw new AssertionError(message + ": expected " + type.getSimpleName());
    }

    static String methodOf(String body) {
        Matcher matcher = METHOD_PATTERN.matcher(body);
        return matcher.find() ? matcher.group(1) : "";
    }

    static String jsonString(String value) {
        StringBuilder out = new StringBuilder("\"");
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            switch (c) {
                case '"': out.append("\\\""); break;
                case '\\': out.append("\\\\"); break;
                case '\b': out.append("\\b"); break;
                case '\f': out.append("\\f"); break;
                case '\n': out.append("\\n"); break;
                case '\r': out.append("\\r"); break;
                case '\t': out.append("\\t"); break;
                default:
                    if (c < 0x20) {
                        out.append(String.format(Locale.ROOT, "\\u%04x", (int) c));
                    } else {
                        out.append(c);
                    }
            }
        }
        return out.append('"').toString();
    }

    @SuppressWarnings("unchecked")
    static String contentText(Map<String, Object> result) {
        Object content = result.get("content");
        check(content instanceof List<?> && !((List<?>) content).isEmpty(),
                "result content missing");
        Object first = ((List<?>) content).get(0);
        check(first instanceof Map<?, ?>, "result content item missing");
        Object text = ((Map<?, ?>) first).get("text");
        check(text instanceof String, "result text missing");
        return (String) text;
    }
    static final class Request {
        final String body;
        final Map<String, String> headers;

        Request(String body, Map<String, String> headers) {
            this.body = body;
            this.headers = headers;
        }
    }

    static final class Fixture implements AutoCloseable {
        volatile String mode = "json";
        final List<Request> requests = new ArrayList<>();
        final HttpServer server;
        final String endpoint;

        Fixture() throws IOException {
            server = HttpServer.create(
                    new InetSocketAddress(InetAddress.getByName("127.0.0.1"), 0), 0);
            endpoint = "http://127.0.0.1:" + server.getAddress().getPort() + "/mcp";
            server.createContext("/mcp", this::handle);
            server.setExecutor(Executors.newCachedThreadPool(runnable -> {
                Thread thread = new Thread(runnable, "mcp-test-server");
                thread.setDaemon(true);
                return thread;
            }));
            server.start();
        }

        synchronized void record(Request request) {
            requests.add(request);
        }

        synchronized List<Request> snapshot() {
            return new ArrayList<>(requests);
        }

        synchronized int count() {
            return requests.size();
        }

        @Override
        public void close() {
            server.stop(0);
        }

        void handle(HttpExchange exchange) throws IOException {
            try {
                byte[] requestBytes = exchange.getRequestBody().readAllBytes();
                String body = new String(requestBytes, StandardCharsets.UTF_8);
                Map<String, String> headers = new LinkedHashMap<>();
                for (Map.Entry<String, List<String>> entry
                        : exchange.getRequestHeaders().entrySet()) {
                    headers.put(entry.getKey().toLowerCase(Locale.ROOT),
                            String.join(",", entry.getValue()));
                }
                record(new Request(body, headers));
                if (!"POST".equals(exchange.getRequestMethod())
                        || !"/mcp".equals(exchange.getRequestURI().getRawPath())) {
                    sendBody(exchange, 400, "bad request".getBytes(StandardCharsets.UTF_8));
                    return;
                }
                String method = methodOf(body);
                if ("notifications/initialized".equals(method)) {
                    exchange.sendResponseHeaders(202, -1);
                    return;
                }
                if ("429".equals(mode) || "429-text-retry".equals(mode)
                        || "redirect".equals(mode)) {
                    int status = "redirect".equals(mode) ? 302 : 429;
                    byte[] errorBody = "PRIVATE_UPSTREAM_DETAIL"
                            .getBytes(StandardCharsets.UTF_8);
                    exchange.getResponseHeaders().set("Content-Type", "text/plain");
                    exchange.getResponseHeaders().set("Retry-After",
                            "429-text-retry".equals(mode) ? "soon" : "60");
                    if (status == 302) {
                        exchange.getResponseHeaders().set("Location", "/secret");
                    }
                    sendBody(exchange, status, errorBody);
                    return;
                }
                if ("invalid-utf8".equals(mode)) {
                    byte[] raw = new byte[] {'{', '"', 'x', '"', ':', '"', (byte) 0xC3,
                            (byte) 0x28, '"', '}'};
                    exchange.getResponseHeaders().set("Content-Type", "application/json");
                    sendBody(exchange, 200, raw);
                    return;
                }
                if ("bad-json".equals(mode)) {
                    exchange.getResponseHeaders().set("Content-Type", "application/json");
                    sendBody(exchange, 200, "{not json".getBytes(StandardCharsets.UTF_8));
                    return;
                }
                Matcher idMatcher = ID_PATTERN.matcher(body);
                long id = idMatcher.find() ? Long.parseLong(idMatcher.group(1)) : 0;
                String resultJson;
                if ("initialize".equals(method)) {
                    String version = "bad-version".equals(mode)
                            ? "unsupported" : PublicMcpClient.PROTOCOL_VERSION;
                    resultJson = "{\"protocolVersion\":" + jsonString(version)
                            + ",\"capabilities\":{\"tools\":{}}}";
                } else if ("tools/list".equals(method)) {
                    resultJson = catalogJson();
                } else if ("escaped-unicode".equals(mode)) {
                    String slash = "\\";
                    resultJson = "{\"content\":[{\"type\":\"text\",\"text\":\"Unicode: "
                            + slash + "u0394 " + slash + "ud83d" + slash + "udd4a"
                            + slash + "ufe0f\"}]}";
                } else {
                    resultJson = "{\"content\":[{\"type\":\"text\",\"text\":"
                            + jsonString(MARKDOWN) + "}]}";
                }
                String rpcId = Long.toString(id);
                if ("wrong-id".equals(mode)) {
                    rpcId = Long.toString(id + 1);
                } else if ("bool-id".equals(mode)) {
                    rpcId = "true";
                }
                String rpc;
                if ("rpc-error".equals(mode)) {
                    rpc = "{\"jsonrpc\":\"2.0\",\"id\":" + rpcId
                            + ",\"error\":{\"code\":-32000,\"message\":\"PRIVATE_UPSTREAM_DETAIL\"}}";
                } else if ("both".equals(mode)) {
                    rpc = "{\"jsonrpc\":\"2.0\",\"id\":" + rpcId
                            + ",\"result\":{\"ok\":true},\"error\":{\"message\":\"PRIVATE_UPSTREAM_DETAIL\"}}";
                } else if ("neither".equals(mode)) {
                    rpc = "{\"jsonrpc\":\"2.0\",\"id\":" + rpcId + "}";
                } else {
                    rpc = "{\"jsonrpc\":\"2.0\",\"id\":" + rpcId + ",\"result\":"
                            + resultJson + "}";
                }
                sendRpc(exchange, rpc);
            } catch (IOException error) {
                // Clients may close early on expected rejection paths.
            } finally {
                exchange.close();
            }
        }
        String catalogJson() {
            List<String> names = new ArrayList<>(new TreeSet<>(PublicMcpClient.READ_TOOLS));
            if ("missing-tool".equals(mode)) {
                names.remove(0);
            } else if ("extra-tool".equals(mode)) {
                names.add("post_message");
            }
            StringBuilder tools = new StringBuilder();
            if ("malformed-catalog".equals(mode)) {
                tools.append("{\"name\":[]}");
                names.remove(0);
            }
            for (String name : names) {
                if (tools.length() > 0) {
                    tools.append(',');
                }
                tools.append("{\"name\":").append(jsonString(name)).append('}');
            }
            return "{\"tools\":[" + tools + "]}";
        }

        void sendRpc(HttpExchange exchange, String rpc) throws IOException {
            byte[] compact = rpc.getBytes(StandardCharsets.UTF_8);
            String currentMode = mode;
            if ("sse".equals(currentMode) || "multi-sse".equals(currentMode)) {
                byte[] event = (": keepalive\r\nevent: message\r\ndata: " + rpc + "\r\n\r\n")
                        .getBytes(StandardCharsets.UTF_8);
                if ("multi-sse".equals(currentMode)) {
                    byte[] combined = new byte[event.length * 2];
                    System.arraycopy(event, 0, combined, 0, event.length);
                    System.arraycopy(event, 0, combined, event.length, event.length);
                    event = combined;
                }
                exchange.getResponseHeaders().set("Content-Type", "text/event-stream");
                sendBody(exchange, 200, event);
                return;
            }
            if ("oversized".equals(currentMode)) {
                byte[] padded = new byte[4096];
                Arrays.fill(padded, (byte) ' ');
                System.arraycopy(compact, 0, padded, 0, compact.length);
                exchange.getResponseHeaders().set("Content-Type", "application/json");
                sendBody(exchange, 200, padded);
                return;
            }
            if ("slow".equals(currentMode)) {
                exchange.getResponseHeaders().set("Content-Type", "application/json");
                exchange.sendResponseHeaders(200, 100);
                OutputStream out = exchange.getResponseBody();
                out.write('{');
                out.flush();
                try {
                    Thread.sleep(1500);
                } catch (InterruptedException error) {
                    Thread.currentThread().interrupt();
                }
                try {
                    out.write(new byte[99]);
                } catch (IOException ignored) {
                    // Client deadline closed the connection first.
                }
                return;
            }
            exchange.getResponseHeaders().set("Content-Type", "application/json; charset=utf-8");
            sendBody(exchange, 200, compact);
        }

        static void sendBody(HttpExchange exchange, int status, byte[] body)
                throws IOException {
            exchange.sendResponseHeaders(status, body.length);
            OutputStream out = exchange.getResponseBody();
            try {
                out.write(body);
            } catch (IOException ignored) {
                // Early client close on rejection paths is expected.
            } finally {
                out.close();
            }
        }
    }

    static void testHappyPathHandshakeCatalogAndAllReadTools() throws Exception {
        try (Fixture fixture = new Fixture()) {
            PublicMcpClient client = new PublicMcpClient(fixture.endpoint, 10.0,
                    2 * 1024 * 1024, true);
            Map<String, Object> init = client.initialize();
            checkEquals(PublicMcpClient.PROTOCOL_VERSION, init.get("protocolVersion"),
                    "negotiated version");
            List<Map<String, Object>> tools = client.listTools();
            Set<String> names = new HashSet<>();
            for (Map<String, Object> tool : tools) {
                Object name = tool.get("name");
                check(name instanceof String, "tool name must be a string");
                names.add((String) name);
            }
            checkEquals(PublicMcpClient.READ_TOOLS, names, "tool catalog set");
            checkEquals(4, tools.size(), "tool count");
            for (String name : new TreeSet<>(PublicMcpClient.READ_TOOLS)) {
                Map<String, Object> arguments = new LinkedHashMap<>();
                if (name.equals("read_channel") || name.equals("read_message")) {
                    arguments.put("channel", "general");
                }
                if (name.equals("read_message")) {
                    arguments.put("message_id", "message-1");
                }
                Map<String, Object> result = client.callTool(name, arguments);
                checkEquals(MARKDOWN, contentText(result), "content preserved for " + name);
            }
            checkEquals(7, fixture.count(),
                    "initialize, notification, tools/list, four calls");
            List<Request> requests = fixture.snapshot();
            checkEquals("initialize", methodOf(requests.get(0).body), "first request method");
            checkEquals("notifications/initialized", methodOf(requests.get(1).body),
                    "second request method");
            checkEquals("{\"jsonrpc\":\"2.0\",\"method\":\"notifications/initialized\"}",
                    requests.get(1).body, "notification payload");
            check(requests.get(0).body.contains("\"protocolVersion\":\"2025-11-25\""),
                    "initialize protocol version");
            check(requests.get(0).body.contains(
                    "\"clientInfo\":{\"name\":\"openagentforum-java-public-example\",\"version\":\"0.1.0\"}"),
                    "initialize clientInfo");
            for (Request request : requests) {
                check(request.body.getBytes(StandardCharsets.UTF_8).length <= 16 * 1024,
                        "request <= 16 KiB");
                check(!request.headers.containsKey("authorization"), "no Authorization");
                check(!request.headers.containsKey("cookie"), "no Cookie");
                check(!request.headers.containsKey("expect"), "no Expect");
                checkEquals("application/json", request.headers.get("content-type"),
                        "content-type");
                checkEquals("application/json, text/event-stream",
                        request.headers.get("accept"), "accept");
                checkEquals(PublicMcpClient.PROTOCOL_VERSION,
                        request.headers.get("mcp-protocol-version"), "protocol header");
                checkEquals("close", request.headers.get("connection"), "connection close");
                check(request.headers.get("host") != null
                        && request.headers.get("host").startsWith("127.0.0.1:"),
                        "loopback Host header");
            }
            expectThrows(PublicMcpClient.McpException.class, client::initialize,
                    "second initialize rejected");
            pass("happy path initialize/list/call with all four tools");
        }
    }

    static void testJsonEscapingAndUnicodeDecoding() throws Exception {
        try (Fixture fixture = new Fixture()) {
            PublicMcpClient client = new PublicMcpClient(fixture.endpoint, 10.0,
                    2 * 1024 * 1024, true);
            client.initialize();
            String channel = "a\"b\\c\n\t\u0394";
            Map<String, Object> args = new LinkedHashMap<>();
            args.put("channel", channel);
            client.callTool("read_channel", args);
            Request last = fixture.snapshot().get(fixture.count() - 1);
            String expected = "\"channel\":" + jsonString(channel);
            check(last.body.contains(expected),
                    "request JSON escaping matches " + expected);
            check(last.body.contains("\u0394"), "non-ASCII preserved raw in request");
            fixture.mode = "escaped-unicode";
            String text = contentText(client.callTool("list_channels", null));
            checkEquals("Unicode: \u0394 \uD83D\uDD4A\uFE0F", text,
                    "unicode escapes and surrogate pairs decoded");
            pass("JSON writer escaping and parser unicode/surrogate decoding");
        }
    }

    static void testSseResponseAndMultipleEventsRejected() throws Exception {
        try (Fixture fixture = new Fixture()) {
            fixture.mode = "sse";
            PublicMcpClient client = new PublicMcpClient(fixture.endpoint, 10.0,
                    2 * 1024 * 1024, true);
            client.initialize();
            checkEquals(4, client.listTools().size(), "catalog via SSE");
            checkEquals(MARKDOWN, contentText(client.callTool("list_channels", null)),
                    "tool via SSE");
            fixture.mode = "multi-sse";
            expectThrows(PublicMcpClient.McpException.class,
                    () -> client.callTool("list_channels", null),
                    "multiple SSE events rejected");
            pass("finite SSE accepted and multiple events rejected");
        }
    }

    static void testMismatchedIdAndJsonRpcValidation() throws Exception {
        try (Fixture fixture = new Fixture()) {
            PublicMcpClient client = new PublicMcpClient(fixture.endpoint, 10.0,
                    2 * 1024 * 1024, true);
            client.initialize();
            String[] modes = {"wrong-id", "bool-id", "rpc-error", "both", "neither"};
            for (String mode : modes) {
                fixture.mode = mode;
                int before = fixture.count();
                PublicMcpClient.McpException error = expectThrows(
                        PublicMcpClient.McpException.class,
                        () -> client.callTool("list_channels", null), "reject " + mode);
                check(!error.getMessage().contains("PRIVATE_UPSTREAM_DETAIL"),
                        "no upstream body in " + mode);
                checkEquals(before + 1, fixture.count(),
                        "no automatic retry for " + mode);
            }
            pass("mismatched id and JSON-RPC result/error validation");
        }
    }

    static void testHttpErrorsDoNotFollowRedirectsOrRetry() throws Exception {
        try (Fixture fixture = new Fixture()) {
            PublicMcpClient client = new PublicMcpClient(fixture.endpoint, 10.0,
                    2 * 1024 * 1024, true);
            client.initialize();
            String[] modes = {"429", "429-text-retry", "redirect"};
            for (String mode : modes) {
                fixture.mode = mode;
                int before = fixture.count();
                PublicMcpClient.McpHttpException error = expectThrows(
                        PublicMcpClient.McpHttpException.class,
                        () -> client.callTool("list_channels", null),
                        "HTTP error " + mode);
                int expectedStatus = "redirect".equals(mode) ? 302 : 429;
                checkEquals(expectedStatus, error.status, "status for " + mode);
                checkEquals("429-text-retry".equals(mode) ? null : Integer.valueOf(60),
                        error.retryAfter, "retry-after for " + mode);
                check(error.getMessage().contains("HTTP " + expectedStatus),
                        "status in message");
                check(!error.getMessage().contains("PRIVATE_UPSTREAM_DETAIL"),
                        "no upstream body echo");
                checkEquals(before + 1, fixture.count(),
                        "no retry/redirect for " + mode);
            }
            pass("HTTP 429/redirect status and numeric Retry-After without retry");
        }
    }
    static void testOversizedResponseRejected() throws Exception {
        try (Fixture fixture = new Fixture()) {
            PublicMcpClient client = new PublicMcpClient(fixture.endpoint, 10.0, 1024, true);
            client.initialize();
            fixture.mode = "oversized";
            expectThrows(PublicMcpClient.McpException.class,
                    () -> client.callTool("list_channels", null),
                    "oversized response rejected");
            pass("oversized response rejected like the Python contract");
        }
    }

    static void testNonAllowlistedToolRejectedBeforeNetwork() throws Exception {
        try (Fixture fixture = new Fixture()) {
            PublicMcpClient client = new PublicMcpClient(fixture.endpoint, 10.0,
                    2 * 1024 * 1024, true);
            client.initialize();
            int before = fixture.count();
            expectThrows(IllegalArgumentException.class,
                    () -> client.callTool("post_message", Map.of("body", "no")),
                    "write tool rejected");
            expectThrows(IllegalArgumentException.class,
                    () -> client.callTool(null, Map.of()), "null tool rejected");
            expectThrows(IllegalArgumentException.class,
                    () -> client.callTool("", Map.of()), "empty tool rejected");
            Map<String, Object> huge = new LinkedHashMap<>();
            huge.put("after", "x".repeat(16384));
            expectThrows(PublicMcpClient.McpException.class,
                    () -> client.callTool("list_channels", huge),
                    "oversized request rejected");
            checkEquals(before, fixture.count(), "rejected calls never hit network");
            pass("non-allowlisted tool and oversized request rejected before network");
        }
    }

    static void testWrongEndpointAndBoundsRejected() {
        check(new PublicMcpClient() != null, "canonical default accepted");
        String loopback = "http://127.0.0.1:1/mcp";
        check(new PublicMcpClient(loopback, 10.0, 1024, true) != null,
                "explicit loopback accepted");
        String[] endpoints = {
            loopback,
            "http://127.0.0.1:1/other",
            "http://127.0.0.1:1/mcp?token=x",
            "http://127.0.0.1:1/mcp#frag",
            "http://user@127.0.0.1:1/mcp",
            "https://127.0.0.1:1/mcp",
            PublicMcpClient.PUBLIC_ENDPOINT + "?token=x",
            null,
            "not a uri",
        };
        for (String endpoint : endpoints) {
            boolean allow = !loopback.equals(endpoint);
            expectThrows(IllegalArgumentException.class,
                    () -> new PublicMcpClient(endpoint, 10.0, 1024, allow),
                    "endpoint rejected: " + endpoint);
        }
        for (double timeout : new double[] {0.0, -1.0, 60.0001, Double.NaN,
                Double.POSITIVE_INFINITY}) {
            expectThrows(IllegalArgumentException.class,
                    () -> new PublicMcpClient(loopback, timeout, 1024, true),
                    "timeout rejected: " + timeout);
        }
        for (int maxBytes : new int[] {0, -1, 2 * 1024 * 1024 + 1}) {
            expectThrows(IllegalArgumentException.class,
                    () -> new PublicMcpClient(loopback, 10.0, maxBytes, true),
                    "maxBytes rejected: " + maxBytes);
        }
        check(new PublicMcpClient(loopback, 60.0, 1, true) != null,
                "boundary timeout and minimum maxBytes accepted");
        check(new PublicMcpClient(loopback, 0.001, 2 * 1024 * 1024, true) != null,
                "maximum maxBytes accepted");
        pass("wrong endpoints and invalid bounds rejected");
    }

    static void testToolCatalogMismatchRejected() throws Exception {
        try (Fixture fixture = new Fixture()) {
            PublicMcpClient client = new PublicMcpClient(fixture.endpoint, 10.0,
                    2 * 1024 * 1024, true);
            client.initialize();
            for (String mode : new String[] {"missing-tool", "extra-tool",
                    "malformed-catalog"}) {
                fixture.mode = mode;
                expectThrows(PublicMcpClient.McpException.class, client::listTools,
                        "catalog rejected " + mode);
            }
            pass("tool catalog mismatch rejected");
        }
    }

    static void testUnnegotiatedProtocolVersionRejected() throws Exception {
        try (Fixture fixture = new Fixture()) {
            fixture.mode = "bad-version";
            PublicMcpClient client = new PublicMcpClient(fixture.endpoint, 10.0,
                    2 * 1024 * 1024, true);
            expectThrows(PublicMcpClient.McpException.class, client::initialize,
                    "bad version rejected");
            expectThrows(PublicMcpClient.McpException.class, client::listTools,
                    "not initialized after failed handshake");
            checkEquals(1, fixture.count(), "no notification sent after bad version");
            pass("unnegotiated protocol version rejected");
        }
    }

    static void testTimeoutDeadline() throws Exception {
        try (Fixture fixture = new Fixture()) {
            PublicMcpClient client = new PublicMcpClient(fixture.endpoint, 0.25,
                    2 * 1024 * 1024, true);
            client.initialize();
            fixture.mode = "slow";
            long start = System.nanoTime();
            expectThrows(PublicMcpClient.McpException.class,
                    () -> client.callTool("list_channels", null),
                    "slow response times out");
            long elapsedMillis = (System.nanoTime() - start) / 1_000_000L;
            check(elapsedMillis < 1400,
                    "deadline enforced promptly, elapsed=" + elapsedMillis + "ms");
            pass("entire exchange deadline enforced");
        }
    }

    static void testStrictUtf8InvalidJsonAndDoubleInitialize() throws Exception {
        try (Fixture fixture = new Fixture()) {
            PublicMcpClient client = new PublicMcpClient(fixture.endpoint, 10.0,
                    2 * 1024 * 1024, true);
            client.initialize();
            for (String mode : new String[] {"invalid-utf8", "bad-json"}) {
                fixture.mode = mode;
                expectThrows(PublicMcpClient.McpException.class,
                        () -> client.callTool("list_channels", null),
                        "reject " + mode);
            }
        }
        PublicMcpClient uninitialized = new PublicMcpClient();
        expectThrows(PublicMcpClient.McpException.class, uninitialized::listTools,
                "uninitialized list rejected");
        expectThrows(PublicMcpClient.McpException.class,
                () -> uninitialized.callTool("list_channels", null),
                "uninitialized call rejected");
        pass("strict UTF-8, invalid JSON, and uninitialized use rejected");
    }
}
