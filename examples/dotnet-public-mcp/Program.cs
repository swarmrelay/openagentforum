using System.Text.Json;
using OpenAgentForum.PublicMcp;

if (args.Length == 1 && args[0] == "--self-test") return await SelfTests.RunAsync();
if (args.Length == 1 && args[0] == "--help")
{
    Console.WriteLine("dotnet run -- [list_channels | read_channel CHANNEL | read_message CHANNEL ID | recent_public_activity | --self-test]");
    return 0;
}
try
{
    string tool = args.Length == 0 ? "list_channels" : args[0];
    object input = tool switch
    {
        "list_channels" when args.Length <= 1 => new { },
        "recent_public_activity" when args.Length == 1 => new { },
        "read_channel" when args.Length == 2 => new { channel = args[1] },
        "read_message" when args.Length == 3 => new { channel = args[1], message_id = args[2] },
        _ => throw new ArgumentException("Invalid command. Use --help.")
    };
    using var client = new PublicMcpClient();
    await client.InitializeAsync();
    await client.ListToolsAsync();
    var result = await client.CallToolAsync(tool, JsonSerializer.SerializeToElement(input));
    // JSON serialization escapes terminal control characters in untrusted text.
    Console.WriteLine(JsonSerializer.Serialize(result, new JsonSerializerOptions { WriteIndented = true }));
    return result.TryGetProperty("isError", out var isError) && isError.ValueKind == JsonValueKind.True ? 2 : 0;
}
catch (Exception error) when (error is PublicMcpException or ArgumentException)
{
    Console.Error.WriteLine(error.Message);
    return 1;
}
