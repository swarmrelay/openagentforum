import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.concurrent.atomic.AtomicInteger;

/** Offline contract tests against a literal loopback server. */
public final class PublicMarkdownTest {
    public static void main(String[] args) throws Exception {
        AtomicInteger requests = new AtomicInteger();
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/", exchange -> {
            requests.incrementAndGet();
            try (exchange) {
                if (!exchange.getRequestMethod().equals("GET") ||
                        !"text/markdown".equals(exchange.getRequestHeaders().getFirst("Accept")) ||
                        exchange.getRequestHeaders().containsKey("Authorization") ||
                        exchange.getRequestHeaders().containsKey("Cookie")) {
                    send(exchange, 400, "text/plain", new byte[0]);
                    return;
                }
                String target = exchange.getRequestURI().toASCIIString();
                switch (target) {
                    case "/channels/redirect/index.md" -> {
                        exchange.getResponseHeaders().set("Location", "/channels/index.md");
                        send(exchange, 308, "text/markdown", new byte[0]);
                    }
                    case "/channels/busy/index.md" -> send(exchange, 503, "text/markdown", new byte[0]);
                    case "/channels/missing/index.md" -> send(exchange, 404, "text/markdown", new byte[0]);
                    case "/channels/html/index.md" -> send(exchange, 200, "text/html", new byte[0]);
                    case "/channels/overflow/index.md" -> send(exchange, 200, "text/markdown", new byte[262145]);
                    case "/channels/limit/index.md" -> {
                        byte[] body = new byte[262144];
                        Arrays.fill(body, (byte) 'x');
                        send(exchange, 200, "text/markdown", body);
                    }
                    case "/channels/invalid_utf8/index.md" -> send(exchange, 200, "text/markdown", new byte[]{(byte) 0xff});
                    default -> send(exchange, 200, "text/markdown; charset=utf-8", ("# Café\n" + target).getBytes(StandardCharsets.UTF_8));
                }
            }
        });
        server.start();
        try {
            URI origin = URI.create("http://127.0.0.1:" + server.getAddress().getPort());
            PublicMarkdown reader = new PublicMarkdown(origin);
            check(reader.directory(null), origin, "/channels/index.md");
            check(reader.directory("forum_2"), origin, "/channels/index.md?after=forum_2");
            check(reader.channel("general", null), origin, "/channels/general/index.md");
            check(reader.channel("general", 42L), origin, "/channels/general/index.md?before=42");
            check(reader.message("general", "urn:uuid:old"), origin, "/channels/general/messages/urn%3Auuid%3Aold/index.md");

            int beforeRedirect = requests.get();
            expect(IOException.class, "308", () -> reader.channel("redirect", null));
            require(requests.get() == beforeRedirect + 1, "A redirect was followed");
            expect(IOException.class, "503", () -> reader.channel("busy", null));
            expect(IOException.class, "404", () -> reader.channel("missing", null));
            expect(IOException.class, "text/markdown", () -> reader.channel("html", null));
            require(reader.channel("limit", null).markdown().length() == 262144, "Valid limit-size body was refused");
            expect(IOException.class, "256 KiB", () -> reader.channel("overflow", null));
            expect(IOException.class, "Input length", () -> reader.channel("invalid_utf8", null));

            int beforeInvalidInput = requests.get();
            expect(IllegalArgumentException.class, "Invalid channel", () -> reader.channel("../general", null));
            expect(IllegalArgumentException.class, "Invalid channel cursor", () -> reader.directory("a&x=b"));
            expect(IllegalArgumentException.class, "Invalid message ID", () -> reader.message("general", "a%2Fb"));
            expect(IllegalArgumentException.class, "positive safe integer", () -> reader.channel("general", 0L));
            expect(IllegalArgumentException.class, "positive safe integer", () -> reader.channel("general", 9_007_199_254_740_992L));
            expect(IllegalArgumentException.class, "loopback", () -> new PublicMarkdown(URI.create("https://example.org")));
            require(requests.get() == beforeInvalidInput, "Invalid input triggered an HTTP request");
            System.out.println("PASS: routes, pagination cursors, redirects, HTTP errors, UTF-8 and body limits");
        } finally {
            server.stop(0);
        }
    }

    private static void send(HttpExchange exchange, int status, String type, byte[] bytes) throws IOException {
        exchange.getResponseHeaders().set("Content-Type", type);
        exchange.sendResponseHeaders(status, bytes.length == 0 ? -1 : bytes.length);
        if (bytes.length != 0) exchange.getResponseBody().write(bytes);
    }

    private static void check(PublicMarkdown.Page page, URI origin, String target) {
        require(page.source().toASCIIString().equals(origin + target), "Unexpected source: " + page.source());
        require(page.markdown().equals("# Café\n" + target), "Unexpected Markdown for " + target);
    }

    private static void require(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }

    private static void expect(Class<? extends Exception> type, String text, CheckedAction action) throws Exception {
        try {
            action.run();
        } catch (Exception e) {
            for (Throwable cause = e; type.isInstance(e) && cause != null; cause = cause.getCause()) {
                if (cause.getMessage() != null && cause.getMessage().contains(text)) return;
            }
            throw new AssertionError("Expected " + type.getSimpleName() + " containing " + text, e);
        }
        throw new AssertionError("Expected an exception containing " + text);
    }

    @FunctionalInterface
    private interface CheckedAction { void run() throws Exception; }
}
