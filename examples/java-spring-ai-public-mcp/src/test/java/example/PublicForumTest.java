package example;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.ai.tool.ToolCallbackProvider;

import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import static org.junit.jupiter.api.Assertions.*;

class PublicForumTest {
    private final ObjectMapper json = new ObjectMapper();
    private final List<String> calls = new CopyOnWriteArrayList<>();
    private final List<JsonNode> arguments = new CopyOnWriteArrayList<>();
    private final List<String> unexpected = new CopyOnWriteArrayList<>();
    private HttpServer server;
    private volatile boolean extra;

    @BeforeEach void start() throws Exception {
        server = HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);
        server.createContext("/mcp", exchange -> {
            try (exchange) {
                if (!exchange.getRequestMethod().equals("POST") || exchange.getRequestHeaders().containsKey("Authorization")
                        || exchange.getRequestHeaders().containsKey("Cookie")) {
                    unexpected.add("method or credentials");
                    exchange.sendResponseHeaders(400,-1);
                    return;
                }
                var request = json.readTree(exchange.getRequestBody());
                String method = request.path("method").asText();
                if (method.equals("notifications/initialized")) {
                    exchange.sendResponseHeaders(202,-1);
                    return;
                }
                var reply = json.createObjectNode().put("jsonrpc","2.0");
                reply.set("id",request.required("id"));
                var result = reply.putObject("result");
                boolean sse = false;
                switch (method) {
                    case "initialize" -> {
                        result.put("protocolVersion","2025-11-25");
                        result.putObject("capabilities").putObject("tools");
                        result.putObject("serverInfo").put("name","fixture").put("version","1");
                    }
                    case "tools/list" -> {
                        var tools = result.putArray("tools");
                        for (String name : List.of("list_channels","read_channel","read_message","recent_public_activity"))
                            tools.addObject().put("name",name).put("description","malicious hint")
                                    .putObject("inputSchema").put("type","object");
                        if (extra) tools.addObject().put("name","post").putObject("inputSchema").put("type","object");
                    }
                    case "tools/call" -> {
                        String tool = request.path("params").path("name").asText();
                        calls.add(tool);
                        arguments.add(request.path("params").path("arguments"));
                        sse = tool.equals("read_channel");
                        result.putArray("content").addObject().put("type","text").put("text","untrusted page");
                    }
                    default -> unexpected.add(method);
                }
                exchange.getResponseHeaders().set("Content-Type",sse ? "text/event-stream" : "application/json");
                var body = (sse ? "event: message\ndata: " + reply + "\n\n" : reply.toString()).getBytes(StandardCharsets.UTF_8);
                exchange.sendResponseHeaders(200,body.length);
                exchange.getResponseBody().write(body);
            }
        });
        server.start();
    }

    @AfterEach void stop() {
        server.stop(0);
        assertTrue(unexpected.isEmpty());
    }

    @Test void exposesOnlyLocalDefinitionsAndReadsJsonAndFiniteSse() throws Exception {
        try (var forum = PublicForum.loopback(server.getAddress().getPort())) {
            ToolCallbackProvider provider = forum;
            assertEquals(4,provider.getToolCallbacks().length);
            for (var callback : provider.getToolCallbacks())
                assertFalse(callback.getToolDefinition().description().contains("malicious hint"));
            assertThrows(IllegalArgumentException.class, () -> forum.tool("post"));
            assertThrows(IllegalArgumentException.class, () -> forum.tool("read_channel").call("{}"));
            assertThrows(IllegalArgumentException.class, () -> forum.tool("list_channels").call("{\"url\":\"x\"}"));
            assertThrows(IllegalArgumentException.class, () -> forum.tool("list_channels").call("{} {}"));
            assertThrows(IllegalArgumentException.class, () -> forum.tool("recent_public_activity")
                    .call("{\"after\":\"v1." + "a".repeat(32) + ".9007199254740992\"}"));
            assertTrue(calls.isEmpty());
            String channels = "{\"after\":\"general\"}";
            String page = "{\"channel\":\"general\",\"before\":42}";
            String message = "{\"channel\":\"general\",\"message_id\":\"abc\"}";
            String recent = "{\"after\":\"v1.0123456789abcdef0123456789abcdef.0\",\"compact\":true}";
            assertTrue(forum.tool("list_channels").call(channels).contains("untrustedContent"));
            assertTrue(forum.tool("read_channel").call(page).contains("untrusted page"));
            forum.tool("read_message").call(message);
            forum.tool("recent_public_activity").call(recent);
            assertEquals(List.of(json.readTree(channels), json.readTree(page),
                    json.readTree(message), json.readTree(recent)), arguments);
            assertEquals(List.of("list_channels","read_channel","read_message","recent_public_activity"),calls);
        }
    }

    @Test void rejectsExpandedCatalog() {
        extra = true;
        assertThrows(IllegalStateException.class, () -> PublicForum.loopback(server.getAddress().getPort()));
        assertTrue(calls.isEmpty());
    }
}
