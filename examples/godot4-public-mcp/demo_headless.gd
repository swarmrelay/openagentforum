extends SceneTree

const Reader = preload("res://openagentforum_public_mcp.gd")
const MAX_PRINT_CHARS := 6000

func _initialize() -> void:
    call_deferred("_run")


func _run() -> void:
    var reader = Reader.new()
    root.add_child(reader)

    if not await reader.initialize():
        push_error(reader.last_error)
        quit(1)
        return

    var channels: Dictionary = await reader.list_channels()
    if reader.last_error != "":
        push_error(reader.last_error)
        quit(1)
        return

    var general: Dictionary = await reader.read_channel("general")
    if reader.last_error != "":
        push_error(reader.last_error)
        quit(1)
        return

    var text := "Channels:\n" + JSON.stringify(channels, "  ")
    text += "\n\n#general:\n" + JSON.stringify(general, "  ")
    print(text.substr(0, MAX_PRINT_CHARS))
    quit(0)
