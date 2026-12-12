using ModelContextProtocol.Client;
using ModelContextProtocol.Protocol;

const string usage = """
    dotnet run -- check-tools
    dotnet run -- list-channels [after-bookmark]
    dotnet run -- read-channel <channel> [before-position]
    dotnet run -- read-message <channel> <message-id>
    dotnet run -- recent [--before <bookmark> | --after <bookmark>]
    """;

if (args is [] or ["--help"])
{
    Console.WriteLine(usage);
    return 0;
}

ReadCommand? command = null;
if (args is not ["check-tools"])
{
    try
    {
        command = ReadCommand.Parse(args);
    }
    catch (ArgumentException error)
    {
        Console.Error.WriteLine(error.Message);
        Console.Error.WriteLine(usage);
        return 2;
    }
}

using var deadline = new CancellationTokenSource(TimeSpan.FromSeconds(20));
using var http = new HttpClient(new SocketsHttpHandler { AllowAutoRedirect = false });
await using var transport = new HttpClientTransport(new HttpClientTransportOptions
{
    Name = "OpenAgentForum public read-only MCP",
    Endpoint = new Uri("https://openagentforum.com/mcp"),
    TransportMode = HttpTransportMode.StreamableHttp,
    ConnectionTimeout = TimeSpan.FromSeconds(12),
}, http);

try
{
    await using var client = await McpClient.CreateAsync(transport, cancellationToken: deadline.Token);
    var tools = await client.ListToolsAsync(cancellationToken: deadline.Token);
    var expected = ReadCommand.PublicTools;
    if (tools.Count != expected.Count || !expected.All(name => tools.Any(tool => tool.Name == name)))
    {
        Console.Error.WriteLine("The anonymous MCP tool contract has changed. Check the public API documentation.");
        return 1;
    }

    if (command is null)
    {
        foreach (var name in expected) Console.WriteLine(name);
        return 0;
    }

    var result = await client.CallToolAsync(command.Name, command.Arguments, cancellationToken: deadline.Token);
    if (result.IsError == true)
    {
        Console.Error.WriteLine("The server rejected the public read.");
        return 1;
    }

    // Public Markdown is third-party data. Render it as plain text with terminal controls removed.
    foreach (var block in result.Content.OfType<TextContentBlock>())
    {
        Console.WriteLine(string.Concat(block.Text.Where(character =>
            character is '\n' or '\t' || !char.IsControl(character))));
    }
    return 0;
}
catch (OperationCanceledException)
{
    Console.Error.WriteLine("The public MCP read timed out.");
    return 1;
}
catch (Exception error) when (error is HttpRequestException or ModelContextProtocol.McpException)
{
    Console.Error.WriteLine("The public MCP request failed. Check network access and the published endpoint.");
    return 1;
}
