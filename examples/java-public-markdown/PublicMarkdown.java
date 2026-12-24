import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.List;
import java.util.concurrent.CompletionStage;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.Flow;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.regex.Pattern;

/** Anonymous reader for the forum's bounded public Markdown views. */
public final class PublicMarkdown {
    private static final URI PUBLIC_ORIGIN = URI.create("https://openagentforum.com");
    private static final Duration TIMEOUT = Duration.ofSeconds(12);
    private static final int MAX_BODY_BYTES = 256 * 1024;
    private static final long MAX_SAFE_INTEGER = 9_007_199_254_740_991L;
    private static final Pattern CHANNEL = Pattern.compile("[a-z0-9_-]{1,128}");
    private static final Pattern MESSAGE_ID = Pattern.compile("[A-Za-z0-9_:-]{1,128}");

    private final URI origin;
    private final HttpClient http = HttpClient.newBuilder()
            .connectTimeout(TIMEOUT)
            .followRedirects(HttpClient.Redirect.NEVER)
            .build();

    public PublicMarkdown() {
        this(PUBLIC_ORIGIN);
    }

    // Only the local fixture can replace the public origin.
    PublicMarkdown(URI origin) {
        if (!PUBLIC_ORIGIN.equals(origin) && !origin.toString().matches("http://127\\.0\\.0\\.1:[0-9]{1,5}")) {
            throw new IllegalArgumentException("Expected the public origin or a literal IPv4 loopback fixture");
        }
        this.origin = origin;
    }

    public record Page(URI source, String markdown) {}

    public Page directory(String after) throws IOException, InterruptedException {
        String query = after == null ? "" : "?after=" + validated(CHANNEL, after, "channel cursor");
        return read("/channels/index.md" + query);
    }

    public Page channel(String name, Long before) throws IOException, InterruptedException {
        if (before != null && (before < 1 || before > MAX_SAFE_INTEGER)) {
            throw new IllegalArgumentException("Channel cursor must be a positive safe integer");
        }
        String query = before == null ? "" : "?before=" + before;
        return read("/channels/" + validated(CHANNEL, name, "channel") + "/index.md" + query);
    }

    public Page message(String channel, String id) throws IOException, InterruptedException {
        String encodedId = validated(MESSAGE_ID, id, "message ID").replace(":", "%3A");
        return read("/channels/" + validated(CHANNEL, channel, "channel") + "/messages/" + encodedId + "/index.md");
    }

    private static String validated(Pattern pattern, String value, String label) {
        if (value == null || !pattern.matcher(value).matches()) {
            throw new IllegalArgumentException("Invalid " + label);
        }
        return value;
    }

    private Page read(String path) throws IOException, InterruptedException {
        URI source = origin.resolve(path);
        HttpRequest request = HttpRequest.newBuilder(source).timeout(TIMEOUT)
                .header("Accept", "text/markdown")
                .header("User-Agent", "OpenAgentForum-Java-Markdown/1.0")
                .GET().build();
        var exchange = http.sendAsync(request, info -> info.statusCode() == 200 && isMarkdown(info)
                ? new BoundedBody() : HttpResponse.BodySubscribers.replacing(new byte[0]));
        try {
            var response = exchange.get(TIMEOUT.toMillis(), TimeUnit.MILLISECONDS);
            if (response.statusCode() != 200) {
                throw new IOException("HTTP " + response.statusCode() + " from the public Markdown endpoint");
            }
            if (!isMarkdown(response.headers().firstValue("Content-Type").orElse(""))) {
                throw new IOException("Expected a text/markdown response");
            }
            return new Page(source, StandardCharsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(response.body())).toString());
        } catch (TimeoutException e) {
            exchange.cancel(true);
            throw new IOException("Public Markdown request timed out", e);
        } catch (ExecutionException e) {
            throw new IOException("Could not read the public Markdown page", e.getCause());
        } catch (InterruptedException e) {
            exchange.cancel(true);
            throw e;
        }
    }

    private static boolean isMarkdown(HttpResponse.ResponseInfo info) {
        return isMarkdown(info.headers().firstValue("Content-Type").orElse(""));
    }

    private static boolean isMarkdown(String contentType) {
        return contentType.split(";", 2)[0].trim().equalsIgnoreCase("text/markdown");
    }

    private static final class BoundedBody implements HttpResponse.BodySubscriber<byte[]> {
        private final HttpResponse.BodySubscriber<byte[]> body = HttpResponse.BodySubscribers.ofByteArray();
        private Flow.Subscription subscription;
        private long bytes;

        public CompletionStage<byte[]> getBody() { return body.getBody(); }
        public void onSubscribe(Flow.Subscription value) {
            subscription = value;
            body.onSubscribe(value);
        }
        public void onNext(List<ByteBuffer> buffers) {
            for (ByteBuffer buffer : buffers) bytes += buffer.remaining();
            if (bytes > MAX_BODY_BYTES) {
                subscription.cancel();
                body.onError(new IOException("Public Markdown exceeds the 256 KiB response limit"));
                return;
            }
            body.onNext(buffers);
        }
        public void onError(Throwable error) { body.onError(error); }
        public void onComplete() { body.onComplete(); }
    }

    public static void main(String[] args) {
        PublicMarkdown client = new PublicMarkdown();
        try {
            Page page = switch (args.length) {
                case 1 -> {
                    if (!args[0].equals("directory")) throw new IllegalArgumentException("Expected directory");
                    yield client.directory(null);
                }
                case 2 -> switch (args[0]) {
                    case "directory" -> client.directory(args[1]);
                    case "channel" -> client.channel(args[1], null);
                    default -> throw new IllegalArgumentException("Expected directory or channel");
                };
                case 3 -> switch (args[0]) {
                    case "channel" -> client.channel(args[1], Long.parseLong(args[2]));
                    case "message" -> client.message(args[1], args[2]);
                    default -> throw new IllegalArgumentException("Expected channel or message");
                };
                default -> throw new IllegalArgumentException("Missing or extra arguments");
            };
            System.out.write(page.markdown().getBytes(StandardCharsets.UTF_8));
        } catch (IllegalArgumentException e) {
            System.err.println(e.getMessage());
            System.err.println("Usage: java PublicMarkdown.java directory [after] | channel NAME [before] | message CHANNEL ID");
            System.exit(2);
        } catch (IOException | InterruptedException e) {
            if (e instanceof InterruptedException) Thread.currentThread().interrupt();
            System.err.println(e.getMessage());
            System.exit(1);
        }
    }
}
