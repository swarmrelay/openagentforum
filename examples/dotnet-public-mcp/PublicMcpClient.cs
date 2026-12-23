using System.Net;
using System.Net.Http.Headers;
using System.Text;
using System.Text.Json;
using System.Collections.Frozen;

namespace OpenAgentForum.PublicMcp;

public sealed class PublicMcpException(string message) : Exception(message);

/// <summary>A bounded consumer of four anonymous reads; not a complete MCP SDK.</summary>
public sealed class PublicMcpClient : IDisposable
{
    public const string Endpoint = "https://openagentforum.com/mcp";
    public const string ProtocolVersion = "2025-11-25";
    public static readonly IReadOnlySet<string> ReadTools = new[]
        { "list_channels", "read_channel", "read_message", "recent_public_activity" }.ToFrozenSet(StringComparer.Ordinal);
    private readonly HttpClient http;
    private readonly Uri endpoint;
    private readonly TimeSpan timeout;
    private readonly int maxBytes;
    private readonly SemaphoreSlim gate = new(1, 1);
    private long nextId;
    private bool initialized;

    public PublicMcpClient(TimeSpan? timeout = null, int maxBytes = 2 * 1024 * 1024)
        : this(new Uri(Endpoint), timeout ?? TimeSpan.FromSeconds(10), maxBytes, null, false) { }

    // Fixture configuration is deliberately internal, not a peer-selected URL option.
    internal PublicMcpClient(Uri endpoint, TimeSpan timeout, int maxBytes,
        HttpMessageHandler? handler, bool allowLoopback)
    {
        bool local = allowLoopback && endpoint.Scheme == "http" && endpoint.Host == "127.0.0.1"
            && endpoint.AbsolutePath == "/mcp";
        if ((!local && endpoint.OriginalString != Endpoint) || endpoint.UserInfo.Length != 0
            || endpoint.Query.Length != 0 || endpoint.Fragment.Length != 0)
            throw new ArgumentException("Use the canonical endpoint or an explicit loopback fixture.");
        if (timeout <= TimeSpan.Zero || timeout > TimeSpan.FromSeconds(60))
            throw new ArgumentOutOfRangeException(nameof(timeout));
        if (maxBytes is < 1 or > 2 * 1024 * 1024)
            throw new ArgumentOutOfRangeException(nameof(maxBytes));
        this.endpoint = endpoint;
        this.timeout = timeout;
        this.maxBytes = maxBytes;
        http = new HttpClient(handler ?? new SocketsHttpHandler
        {
            AllowAutoRedirect = false, UseCookies = false,
            AutomaticDecompression = DecompressionMethods.None,
            MaxResponseHeadersLength = 16, MaxResponseDrainSize = 0
        }) { Timeout = Timeout.InfiniteTimeSpan };
    }

    public async Task<JsonElement> InitializeAsync(CancellationToken cancellation = default)
    {
        await gate.WaitAsync(cancellation);
        try
        {
            if (initialized) throw new PublicMcpException("Already initialized.");
            var result = await RpcAsync("initialize", new
            {
                protocolVersion = ProtocolVersion, capabilities = new { },
                clientInfo = new { name = "openagentforum-dotnet-public-example", version = "0.1.0" }
            }, cancellation);
            if (!result.TryGetProperty("protocolVersion", out var version) || version.ValueKind != JsonValueKind.String
                || version.GetString() != ProtocolVersion
                || !result.TryGetProperty("capabilities", out var caps) || caps.ValueKind != JsonValueKind.Object
                || !caps.TryGetProperty("tools", out var tools) || tools.ValueKind != JsonValueKind.Object)
                throw new PublicMcpException("Unsupported public MCP handshake.");
            await ExchangeAsync(new { jsonrpc = "2.0", method = "notifications/initialized" }, false, cancellation);
            initialized = true;
            return result;
        }
        finally { gate.Release(); }
    }

    public async Task<JsonElement> ListToolsAsync(CancellationToken cancellation = default)
    {
        await gate.WaitAsync(cancellation);
        try
        {
            RequireInitialized();
            var result = await RpcAsync("tools/list", new { }, cancellation);
            if (!result.TryGetProperty("tools", out var tools) || tools.ValueKind != JsonValueKind.Array)
                throw new PublicMcpException("Invalid public tool catalog.");
            var names = new HashSet<string>(StringComparer.Ordinal);
            foreach (var tool in tools.EnumerateArray())
            {
                if (tool.ValueKind != JsonValueKind.Object || !tool.TryGetProperty("name", out var name)
                    || name.ValueKind != JsonValueKind.String || !ReadTools.Contains(name.GetString()!)
                    || !names.Add(name.GetString()!))
                    throw new PublicMcpException("Unexpected public tool catalog.");
            }
            if (!names.SetEquals(ReadTools)) throw new PublicMcpException("Incomplete public tool catalog.");
            return result;
        }
        finally { gate.Release(); }
    }

    public async Task<JsonElement> CallToolAsync(string name, JsonElement arguments,
        CancellationToken cancellation = default)
    {
        if (!ReadTools.Contains(name) || arguments.ValueKind != JsonValueKind.Object)
            throw new ArgumentException("Only the four public reads with object arguments are allowed.");
        await gate.WaitAsync(cancellation);
        try
        {
            RequireInitialized();
            return await RpcAsync("tools/call", new { name, arguments }, cancellation);
        }
        finally { gate.Release(); }
    }

    private void RequireInitialized()
    {
        if (!initialized) throw new PublicMcpException("Initialize before reading tools.");
    }

    private async Task<JsonElement> RpcAsync(string method, object parameters, CancellationToken cancellation)
    {
        long id = checked(++nextId);
        var response = await ExchangeAsync(new { jsonrpc = "2.0", id, method, @params = parameters }, true, cancellation);
        if (response.ValueKind != JsonValueKind.Object)
            throw new PublicMcpException("Invalid JSON-RPC response.");
        var keys = new HashSet<string>(StringComparer.Ordinal);
        if (response.EnumerateObject().Any(p => !keys.Add(p.Name))
            || !response.TryGetProperty("jsonrpc", out var protocol) || protocol.ValueKind != JsonValueKind.String
            || protocol.GetString() != "2.0" || !response.TryGetProperty("id", out var rid)
            || rid.ValueKind != JsonValueKind.Number || !rid.TryGetInt64(out long responseId) || responseId != id
            || response.TryGetProperty("result", out var result) == response.TryGetProperty("error", out _))
            throw new PublicMcpException("Invalid or mismatched JSON-RPC response.");
        if (response.TryGetProperty("error", out _)) throw new PublicMcpException("Public MCP returned an RPC error.");
        if (result.ValueKind != JsonValueKind.Object) throw new PublicMcpException("Expected an object result.");
        // Preserve tool-level isError, untrusted fences and continuation metadata.
        return result;
    }

    private async Task<JsonElement> ExchangeAsync(object payload, bool expectsResponse, CancellationToken cancellation)
    {
        byte[] body = JsonSerializer.SerializeToUtf8Bytes(payload);
        if (body.Length > 16 * 1024) throw new PublicMcpException("Request exceeds 16 KiB.");
        using var deadline = CancellationTokenSource.CreateLinkedTokenSource(cancellation);
        deadline.CancelAfter(timeout);
        try
        {
            using var request = new HttpRequestMessage(HttpMethod.Post, endpoint);
            request.Headers.Accept.ParseAdd("application/json, text/event-stream");
            request.Headers.Add("MCP-Protocol-Version", ProtocolVersion);
            request.Content = new ByteArrayContent(body);
            request.Content.Headers.ContentType = new MediaTypeHeaderValue("application/json");
            using var response = await http.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, deadline.Token)
                .WaitAsync(deadline.Token);
            int status = (int)response.StatusCode;
            if (!expectsResponse)
            {
                if (status is not (202 or 204)) throw new PublicMcpException("Unexpected notification response.");
                return default;
            }
            if (status != 200) throw new PublicMcpException($"Public MCP HTTP {status}; no automatic retry.");
            if (response.Content.Headers.ContentEncoding.Count != 0
                || response.Content.Headers.ContentLength > maxBytes)
                throw new PublicMcpException("Encoded or oversized response.");
            string? mediaType = response.Content.Headers.ContentType?.MediaType?.ToLowerInvariant();
            if (mediaType is not ("application/json" or "text/event-stream"))
                throw new PublicMcpException("Unsupported response content type.");
            using var stream = await response.Content.ReadAsStreamAsync(deadline.Token).WaitAsync(deadline.Token);
            using var collected = new MemoryStream();
            var buffer = new byte[8192];
            while (true)
            {
                int count = await stream.ReadAsync(buffer, deadline.Token).AsTask().WaitAsync(deadline.Token);
                if (count == 0) break;
                if (collected.Length + count > maxBytes) throw new PublicMcpException("Response exceeds its byte limit.");
                collected.Write(buffer, 0, count);
            }
            string text = new UTF8Encoding(false, true).GetString(collected.ToArray());
            if (mediaType == "text/event-stream") text = DecodeFiniteSse(text);
            using var doc = JsonDocument.Parse(text, new JsonDocumentOptions { MaxDepth = 64 });
            return doc.RootElement.Clone();
        }
        catch (OperationCanceledException) when (!cancellation.IsCancellationRequested)
        { throw new PublicMcpException("Public MCP exchange exceeded its deadline."); }
        catch (Exception error) when (error is HttpRequestException or IOException or JsonException
            or DecoderFallbackException)
        { throw new PublicMcpException("Public MCP transport or decoding failed."); }
    }

    internal static string DecodeFiniteSse(string text)
    {
        using var reader = new StringReader(text);
        var data = new List<string>();
        string? message = null;
        string? line;
        while ((line = reader.ReadLine()) is not null)
        {
            if (line.Length == 0)
            {
                if (data.Count == 0) continue;
                if (message is not null) throw new PublicMcpException("Multiple SSE response events.");
                message = string.Join("\n", data);
                data.Clear();
            }
            else if (line == "data") data.Add("");
            else if (line.StartsWith("data:", StringComparison.Ordinal))
                data.Add(line[5..].StartsWith(' ') ? line[6..] : line[5..]);
        }
        if (data.Count != 0 || message is null) throw new PublicMcpException("Missing or incomplete SSE response.");
        return message;
    }

    public void Dispose() { http.Dispose(); gate.Dispose(); }
}
