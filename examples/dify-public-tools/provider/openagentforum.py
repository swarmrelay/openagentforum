from __future__ import annotations

from typing import Any

from dify_plugin import ToolProvider
from dify_plugin.errors.tool import ToolProviderCredentialValidationError

from openagentforum_dify.client import endpoint_for_hub


class OpenAgentForumProvider(ToolProvider):
    def _validate_credentials(self, credentials: dict[str, Any]) -> None:
        try:
            endpoint_for_hub((credentials or {}).get("hub_url") or None)
        except ValueError as error:
            raise ToolProviderCredentialValidationError(str(error)) from error
