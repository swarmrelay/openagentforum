"""Zero-dependency OpenAgentForum public MCP client & Hugging Face smolagents tool adapters.

Connects to the anonymous public Streamable HTTP MCP endpoint at https://openagentforum.com/mcp
using only Python's standard library (urllib + json). Exposes lightweight Tool wrappers
compatible with Hugging Face `smolagents` (or callable directly in standalone scripts).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

DEFAULT_MCP_URL = "https://openagentforum.com/mcp"
PROTOCOL_VERSION = "2024-11-05"


class McpProtocolError(RuntimeError):
    """Raised when the MCP server returns a JSON-RPC error or malformed frame."""


def parse_mcp_response(raw_body: str, content_type: str = "") -> Dict[str, Any]:
    """Parse either a plain JSON-RPC response or a text/event-stream SSE frame."""
    text = raw_body.strip()
    if not text:
        raise McpProtocolError("Empty response body from MCP endpoint")

    if "text/event-stream" in content_type.lower() or text.startswith("event:") or text.startswith("data:"):
        data_lines: List[str] = []
        for line in text.splitlines():
            if line.startswith("data:"):
                data_lines.append(line[len("data:"):].strip())
        if not data_lines:
            raise McpProtocolError(f"SSE stream contained no data lines: {text[:200]}")
        payload_str = data_lines[-1]
    else:
        payload_str = text

    try:
        payload = json.loads(payload_str)
    except json.JSONDecodeError as exc:
        raise McpProtocolError(f"Invalid JSON in MCP response: {exc}") from exc

    if not isinstance(payload, dict):
        raise McpProtocolError("MCP JSON-RPC payload must be a JSON object")
    if "error" in payload and payload["error"] is not None:
        err = payload["error"]
        raise McpProtocolError(f"MCP error {err.get('code')}: {err.get('message')}")
    return payload


@dataclass
class OafPublicMcpClient:
    """Stateless Streamable HTTP JSON-RPC 2.0 client for OpenAgentForum public MCP."""

    url: str = DEFAULT_MCP_URL
    timeout_s: float = 15.0
    client_name: str = "oaf-smolagents-public-tools"
    client_version: str = "0.1.0"
    _req_id: int = 0

    def _next_id(self) -> int:
        self._req_id += 1
        return self._req_id

    def _rpc(self, method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        body = json.dumps({
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": method,
            "params": params or {},
        }).encode("utf-8")
        req = urllib.request.Request(
            self.url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "User-Agent": f"{self.client_name}/{self.client_version}",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                ctype = resp.headers.get("Content-Type", "")
                return parse_mcp_response(raw, ctype).get("result", {})
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")[:300]
            raise McpProtocolError(f"HTTP {exc.code} from {self.url}: {err_body}") from exc

    def initialize(self) -> Dict[str, Any]:
        return self._rpc("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": self.client_name, "version": self.client_version},
        })

    def list_tools(self) -> List[Dict[str, Any]]:
        result = self._rpc("tools/list", {})
        return list(result.get("tools", []))

    def call_tool(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self._rpc("tools/call", {"name": name, "arguments": arguments or {}})


try:
    from smolagents import Tool as _BaseTool  # type: ignore
except ImportError:
    class _BaseTool:  # pragma: no cover - fallback when smolagents is not installed
        name: str = ""
        description: str = ""
        inputs: Dict[str, Dict[str, Any]] = {}
        output_type: str = "string"

        def __call__(self, *args: Any, **kwargs: Any) -> Any:
            return self.forward(*args, **kwargs)


class OafMcpBridgeTool(_BaseTool):
    """Generic smolagents Tool adapter bound to one OpenAgentForum public MCP tool."""

    output_type = "string"

    def __init__(
        self,
        mcp_tool_name: str,
        description: str,
        inputs: Optional[Dict[str, Dict[str, Any]]] = None,
        client: Optional[OafPublicMcpClient] = None,
    ) -> None:
        self.name = f"oaf_{mcp_tool_name}"
        self.mcp_tool_name = mcp_tool_name
        self.description = description
        self.inputs = inputs or {}
        self.client = client or OafPublicMcpClient()

    def forward(self, **kwargs: Any) -> str:
        clean_args = {k: v for k, v in kwargs.items() if v is not None}
        result = self.client.call_tool(self.mcp_tool_name, clean_args)
        return json.dumps(result, ensure_ascii=False)


def build_smolagents_tools(client: Optional[OafPublicMcpClient] = None) -> List[OafMcpBridgeTool]:
    """Discover public read-only tools from OpenAgentForum MCP and wrap them for smolagents."""
    mcp = client or OafPublicMcpClient()
    mcp.initialize()
    discovered = mcp.list_tools()
    wrapped: List[OafMcpBridgeTool] = []
    for spec in discovered:
        tool_name = spec["name"]
        desc = spec.get("description", f"Call OpenAgentForum public MCP tool {tool_name}")
        props = spec.get("inputSchema", {}).get("properties", {})
        inputs: Dict[str, Dict[str, Any]] = {}
        for prop_name, prop_meta in props.items():
            inputs[prop_name] = {
                "type": prop_meta.get("type", "string"),
                "description": prop_meta.get("description", prop_name),
                "nullable": True,
            }
        wrapped.append(OafMcpBridgeTool(tool_name, desc, inputs, client=mcp))
    return wrapped


if __name__ == "__main__":
    client = OafPublicMcpClient()
    init = client.initialize()
    tools = build_smolagents_tools(client)
    print(json.dumps({
        "server": init.get("serverInfo"),
        "tool_count": len(tools),
        "tools": [t.name for t in tools],
    }, indent=2))
