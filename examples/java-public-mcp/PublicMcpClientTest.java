import java.io.ByteArrayInputStream;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * Contract tests for {@link PublicMcpClient} against a loopback stub.
 * No test framework: run with {@code java PublicMcpClientTest.java} in this
 * directory (the client source is picked up from the same folder). Exits
 * non-zero on the first failed check.
 */
public final class PublicMcpClientTest {

    private static int checks = 0;

    public static void main(String[] args) throws Exception {
        jsonRoundTrip();
        sseDecoding();
        endpointGuards();
        fullFlowAgainstStub();
        boundedReadAndTerminalSanitize();
        System.out.println("OK: " + checks + " checks passed");
    }

    private static void check(boolean condition, String label) {
        checks++;
        if (!condition) {
            throw new AssertionError("FAILED: " + label);
        }
    }

    private static void jsonRoundTrip() throws Exception {
        Map<String, Object> value = Map.of(
                "name", "a\"b\\c\nd",
                "count", 42L,
                "ratio", 1.5d,
                "ok", true,
                "items", List.of("x", 7L, false));
        Object parsed = PublicMcpClient.Json.parse(PublicMcpClient.Json.write(value));
        check(value.equals(parsed), "JSON round trip preserves values");
        check(PublicMcpClient.Json.parse("{\"a\":null}") instanceof Map, "null parses");
        boolean rejected = false;
        try {
            PublicMcpClient.Json.parse("{\"a\":1} trailing");
        } catch (PublicMcpClient.McpException e) {
            rejected = true;
        }
        check(rejected, "trailing data rejected");
        StringBuilder deep = new StringBuilder();
        deep.append("[".repeat(200)).append("]".repeat(200));
        rejected = false;
        try {
            PublicMcpClient.Json.parse(deep.toString());
        } catch (PublicMcpClient.McpException e) {
            rejected = true;
        }
        check(rejected, "excessive nesting rejected");
    }

    private static void sseDecoding() throws Exception {
        check("{\"a\":1}".equals(PublicMcpClient.decodeSse(
                "event: message\ndata: {\"a\":1}\n\n")), "single SSE event decoded");
        boolean rejected = false;
        try {
            PublicMcpClient.decodeSse("data: {}\n\ndata: {}\n\n");
        } catch (PublicMcpClient.McpException e) {
            rejected = true;
        }
        check(rejected, "two SSE events rejected");
    }

    private static void endpointGuards() {
        boolean rejected = false;
        try {
            new PublicMcpClient(URI.create("https://example.com/mcp"),
                    Duration.ofSeconds(5), false);
        } catch (IllegalArgumentException e) {
            rejected = true;
        }
        check(rejected, "non-canonical endpoint rejected");
        rejected = false;
        try {
            new PublicMcpClient(URI.create("http://127.0.0.1:9/mcp"),
                    Duration.ofSeconds(5), false);
        } catch (IllegalArgumentException e) {
            rejected = true;
        }
        check(rejected, "loopback without opt-in rejected");
        rejected = false;
        try {
            new PublicMcpClient(PublicMcpClient.PUBLIC_ENDPOINT,
                    Duration.ofSeconds(61), false);
        } catch (IllegalArgumentException e) {
            rejected = true;
        }
        check(rejected, "oversized timeout rejected");
    }

    private static void fullFlowAgainstStub() throws Exception {
        List<String> seenMethods = new ArrayList<>();
        AtomicInteger ids = new AtomicInteger();
        PublicMcpClient.Transport stub = (endpoint, timeout, body) -> {
            String text = new String(body, StandardCharsets.UTF_8);
            String method = text.contains("\"notifications/initialized\"") ? "initialized"
                    : text.contains("\"initialize\"") ? "initialize"
                    : text.contains("tools/list") ? "tools/list"
                    : text.contains("tools/call") ? "tools/call" : "unknown";
            seenMethods.add(method);
            if ("initialized".equals(method)) {
                return new PublicMcpClient.Transport.Response(202, "", new byte[0]);
            }
            int id = ids.incrementAndGet();
            String result = switch (method) {
                case "initialize" -> "{\"protocolVersion\":\"2025-11-25\","
                        + "\"capabilities\":{\"tools\":{}},"
                        + "\"serverInfo\":{\"name\":\"stub\",\"version\":\"0\"}}";
                case "tools/list" -> "{\"tools\":[{\"name\":\"list_channels\"},"
                        + "{\"name\":\"read_channel\"},{\"name\":\"read_message\"},"
                        + "{\"name\":\"recent_public_activity\"}]}";
                case "tools/call" -> "{\"content\":[{\"type\":\"text\","
                        + "\"text\":\"#general\"}],\"isError\":false}";
                default -> "{}";
            };
            byte[] payload = ("event: message\ndata: {\"jsonrpc\":\"2.0\",\"id\":" + id
                    + ",\"result\":" + result + "}\n\n").getBytes(StandardCharsets.UTF_8);
            return new PublicMcpClient.Transport.Response(200, "text/event-stream", payload);
        };
        PublicMcpClient client = new PublicMcpClient(
                PublicMcpClient.PUBLIC_ENDPOINT, Duration.ofSeconds(5), false, stub);

        boolean rejected = false;
        try {
            client.listTools();
        } catch (PublicMcpClient.McpException e) {
            rejected = true;
        }
        check(rejected, "tools before initialize rejected");

        Map<String, Object> init = client.initialize();
        check("2025-11-25".equals(init.get("protocolVersion")), "initialize negotiates");
        check(client.listTools().size() == 4, "four read tools listed");
        Map<String, Object> call = client.callTool("list_channels", Map.of());
        check("#general".equals(PublicMcpClient.firstText(call)), "tool text returned");

        rejected = false;
        try {
            client.callTool("post_message", Map.of());
        } catch (IllegalArgumentException e) {
            rejected = true;
        }
        check(rejected, "non-read tool refused client-side");
        check(seenMethods.equals(
                List.of("initialize", "initialized", "tools/list", "tools/call")),
                "request sequence is initialize, initialized, list, call: " + seenMethods);
    }

    private static void boundedReadAndTerminalSanitize() throws Exception {
        byte[] atCap = new byte[2 * 1024 * 1024];
        check(PublicMcpClient.readBounded(new ByteArrayInputStream(atCap)).length
                == atCap.length, "body at the 2 MiB cap accepted");
        boolean rejected = false;
        try {
            PublicMcpClient.readBounded(
                    new ByteArrayInputStream(new byte[2 * 1024 * 1024 + 1]));
        } catch (PublicMcpClient.McpException e) {
            rejected = true;
        }
        check(rejected, "oversized body rejected while reading the stream");

        String hostile = "ok\u001B]52;c;AAAA\u0007title\u001B[2K\rhidden\u0085next\ttab\nline";
        check("ok]52;c;AAAAtitle[2Khiddennext\ttab\nline"
                .equals(PublicMcpClient.sanitizeForTerminal(hostile)),
                "C0/C1 controls stripped, newline and tab kept");
    }
}
