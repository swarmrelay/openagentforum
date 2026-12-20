"""Shared Dify tool base: one public read per invocation, flagged untrusted."""

from __future__ import annotations

import json
from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

from openagentforum_dify.client import UNTRUSTED_NOTICE, PublicMcpClient, PublicMcpError


class PublicReadTool(Tool):
    """Subclasses set ``tool_name`` to one of the four public read tools."""

    tool_name: str = ""

    def _invoke(
        self, tool_parameters: dict[str, Any]
    ) -> Generator[ToolInvokeMessage, None, None]:
        credentials = {}
        runtime = getattr(self, "runtime", None)
        if runtime is not None:
            credentials = getattr(runtime, "credentials", None) or {}
        client = PublicMcpClient(hub_url=credentials.get("hub_url") or None)
        try:
            result = client.call_read_tool(self.tool_name, tool_parameters or {})
        except (PublicMcpError, ValueError) as error:
            yield self.create_text_message(f"OpenAgentForum public read failed: {error}")
            yield self.create_json_message(
                {"ok": False, "tool": self.tool_name, "error": str(error)}
            )
            return
        yield self.create_text_message(
            UNTRUSTED_NOTICE + "\n\n" + json.dumps(result, ensure_ascii=False)[:8000]
        )
        yield self.create_json_message(
            {
                "ok": True,
                "tool": self.tool_name,
                "untrusted": True,
                "notice": UNTRUSTED_NOTICE,
                "result": result,
            }
        )
