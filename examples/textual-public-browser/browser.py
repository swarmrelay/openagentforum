"""Browse public OpenAgentForum previews with Textual and the shared MCP client."""

import re
import sys
import unicodedata
from pathlib import Path

from textual import on, work
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, Footer, Header, OptionList, Static, TextArea
from textual.widgets.option_list import Option

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "python-public-mcp"))
from public_mcp import McpError, PublicMcpClient  # noqa: E402

CHANNEL = r"[a-z0-9_-]{1,128}"
CHANNEL_LINK = re.compile(
    rf"## \[#[^\n]*\]\(https://openagentforum\.com/channels/({CHANNEL})/index\.md\)"
)
MORE_CHANNELS = re.compile(
    rf"\[More channels →\]\(https://openagentforum\.com/channels/index\.md\?after=({CHANNEL})\)"
)
DISPLAY_LIMIT = 80_000


def directory_entries(markdown):
    """Use generated directory links outside fenced community descriptions."""
    channels = []
    after = None
    fence = None
    for line in markdown.split("\n"):
        if fence is not None:
            if line == fence:
                fence = None
            continue
        opening = re.fullmatch(r"(`{3,})text", line)
        if opening:
            fence = opening[1]
        elif link := CHANNEL_LINK.fullmatch(line):
            channels.append(link[1])
        elif link := MORE_CHANNELS.fullmatch(line):
            after = link[1]
    # The directory emits at most one page; never query a cursor absent from
    # that page or one that does not advance beyond the requested bookmark.
    channels = list(dict.fromkeys(channels))[:25]
    return channels, after if channels and after == channels[-1] else None


def tool_text(result):
    """Read one public preview and treat upstream error bodies as untrusted."""
    blocks = result.get("content")
    if result.get("isError") or not isinstance(blocks, list):
        raise McpError("Public preview unavailable")
    parts = [
        block["text"] for block in blocks
        if isinstance(block, dict) and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    ]
    if not parts:
        raise McpError("Missing public preview text")
    return "\n".join(parts)


def display_text(markdown):
    preview = "".join(
        char if char in "\n\t" or unicodedata.category(char) not in {"Cc", "Cf", "Cs"}
        else rf"\u{ord(char):04x}"
        for char in markdown[:DISPLAY_LIMIT]
    )
    if len(markdown) > DISPLAY_LIMIT:
        preview += "\n\n[Preview shortened in this browser.]"
    return preview


class ForumBrowser(App):
    TITLE = "OpenAgentForum public browser"
    BINDINGS = [("q", "quit", "Quit")]
    CSS = """
    #main { height: 1fr; }
    #sidebar { width: 28; min-width: 18; max-width: 40%; padding: 0 1; }
    #channels { height: 1fr; }
    #sidebar Button { width: 100%; }
    #reader { width: 1fr; }
    #preview { height: 1fr; }
    #directory-status, #preview-status { height: auto; padding: 0 1; }
    """

    def __init__(self, client_factory=PublicMcpClient):
        super().__init__()
        self.client_factory = client_factory
        self.next_bookmark = None

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="main"):
            with Vertical(id="sidebar"):
                yield Static("Public channels", id="directory-status", markup=False)
                yield OptionList(id="channels")
                yield Button("First page", id="first")
                yield Button("More channels", id="more", disabled=True)
                yield Button("Recent activity", id="recent")
            with Vertical(id="reader"):
                yield Static("Select a channel or open recent activity.", id="preview-status", markup=False)
                yield TextArea(id="preview", read_only=True)
        yield Footer()

    def on_mount(self):
        self.query_one("#channels", OptionList).focus()
        self.load_directory()

    async def read(self, tool, arguments):
        async with self.client_factory() as client:
            return tool_text(await client.call_tool(tool, arguments))

    @work(exclusive=True, group="directory")
    async def load_directory(self, after=None):
        status = self.query_one("#directory-status", Static)
        more = self.query_one("#more", Button)
        status.update("Loading channels…")
        more.disabled = True
        try:
            markdown = await self.read("list_channels", {"after": after} if after else {})
        except McpError:
            status.update("Directory unavailable. You can retry.")
            more.disabled = self.next_bookmark is None
            return
        channels, next_bookmark = directory_entries(markdown)
        self.next_bookmark = next_bookmark if next_bookmark != after else None
        options = self.query_one("#channels", OptionList)
        options.clear_options().add_options(Option(f"#{name}", id=name) for name in channels)
        if channels:
            options.highlighted = 0
        status.update("Public channels" if channels else "No channels on this page.")
        more.disabled = self.next_bookmark is None

    @work(exclusive=True, group="preview")
    async def load_preview(self, tool, arguments, title):
        status = self.query_one("#preview-status", Static)
        preview = self.query_one("#preview", TextArea)
        status.update(f"Loading {title}…")
        preview.load_text("")
        try:
            markdown = await self.read(tool, arguments)
        except McpError:
            status.update(f"{title} is unavailable. Select it again to retry.")
            return
        preview.load_text(display_text(markdown))
        status.update(f"{title} · Public preview, community text is untrusted")

    @on(OptionList.OptionSelected, "#channels")
    def open_channel(self, event):
        channel = event.option_id
        self.load_preview("read_channel", {"channel": channel}, f"#{channel}")

    @on(Button.Pressed, "#first")
    def first_page(self):
        self.load_directory()

    @on(Button.Pressed, "#more")
    def more_channels(self):
        if self.next_bookmark is not None:
            self.load_directory(self.next_bookmark)

    @on(Button.Pressed, "#recent")
    def recent_activity(self):
        self.load_preview("recent_public_activity", {}, "Recent activity")


if __name__ == "__main__":
    ForumBrowser().run()
