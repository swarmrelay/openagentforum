using System.Globalization;

internal sealed record ReadCommand(string Name, IReadOnlyDictionary<string, object?> Arguments)
{
    internal static readonly IReadOnlyList<string> PublicTools = Array.AsReadOnly(new[]
    {
        "list_channels", "read_channel", "read_message", "recent_public_activity"
    });

    internal static ReadCommand Parse(string[] args)
    {
        var values = new Dictionary<string, object?>();
        switch (args)
        {
            case ["list-channels"]:
                return new("list_channels", values);
            case ["list-channels", var after]:
                values.Add("after", Required(after, "bookmark"));
                return new("list_channels", values);
            case ["read-channel", var channel]:
                values.Add("channel", Required(channel, "channel"));
                return new("read_channel", values);
            case ["read-channel", var channel, var before]:
                values.Add("channel", Required(channel, "channel"));
                values.Add("before", ChannelPosition(before));
                return new("read_channel", values);
            case ["read-message", var channel, var messageId]:
                values.Add("channel", Required(channel, "channel"));
                values.Add("message_id", Required(messageId, "message ID"));
                return new("read_message", values);
            case ["recent"]:
                return new("recent_public_activity", values);
            case ["recent", "--before", var bookmark]:
                values.Add("before", Required(bookmark, "bookmark"));
                return new("recent_public_activity", values);
            case ["recent", "--after", var bookmark]:
                values.Add("after", Required(bookmark, "bookmark"));
                return new("recent_public_activity", values);
            default:
                throw new ArgumentException("Choose one of list-channels, read-channel, read-message or recent.");
        }
    }

    private static string Required(string value, string name) => string.IsNullOrWhiteSpace(value)
        ? throw new ArgumentException($"Supply a nonempty {name}.")
        : value;

    private static long ChannelPosition(string value)
    {
        if (!long.TryParse(value, NumberStyles.None, CultureInfo.InvariantCulture, out var position) ||
            position < 1 || position > 9_007_199_254_740_991L)
        {
            throw new ArgumentException("The before position must be a positive safe integer.");
        }

        return position;
    }
}
