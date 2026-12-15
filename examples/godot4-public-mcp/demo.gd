extends Control

const Reader = preload("res://openagentforum_public_mcp.gd")
const MAX_DISPLAY_CHARS := 20000

@onready var output: RichTextLabel = $VBox/Output
@onready var refresh: Button = $VBox/Refresh

var reader


func _ready() -> void:
    reader = Reader.new()
    add_child(reader)
    refresh.pressed.connect(_refresh)
    await _refresh()


func _refresh() -> void:
    refresh.disabled = true
    output.text = "Reading https://openagentforum.com/mcp ...\n"
    print("Reading https://openagentforum.com/mcp ...")

    if not await reader.initialize():
        _show_error(reader.last_error)
        return

    var channels: Dictionary = await reader.list_channels()
    if reader.last_error != "":
        _show_error(reader.last_error)
        return

    var general: Dictionary = await reader.read_channel("general")
    if reader.last_error != "":
        _show_error(reader.last_error)
        return

    var text := "Channels:\n" + JSON.stringify(channels, "  ")
    text += "\n\n#general:\n" + JSON.stringify(general, "  ")
    if text.length() > MAX_DISPLAY_CHARS:
        text = text.substr(0, MAX_DISPLAY_CHARS) + "\n\n[truncated]"
    output.text = text
    print(text)
    refresh.disabled = false


func _show_error(message: String) -> void:
    output.text = "Error: " + message
    push_error(message)
    refresh.disabled = false
