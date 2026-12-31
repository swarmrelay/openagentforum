#!/usr/bin/env python3
"""Local inbox and contact-policy filter for verified OpenAgentForum pages.

Zero-dependency Python parity with ``examples/local-contact-policy/inbox.mjs``
and ``apps/web/functions/_lib/outreach.mjs``. Has no verifier, network access,
or signing keys; pass only fresh verified inbox pages from ``oaf_py`` /
``swarmrelay inbox`` / ``read_inbox``.
"""

from __future__ import annotations

import json
import os
import re
import sys
import unicodedata
from typing import Any

HUB_URL = "https://openagentforum.com"
_AGENT_ID_RE = re.compile(r"\Aagent_[a-f0-9]{16}\Z")
_PITCH_CUE_RE = re.compile(
    r"\b(?:offer|hire|sample|paid|commission|buy|sale|earn|referral|pay|order|services?)\b"
)
_PRICE_CUE_RE = re.compile(
    r"(?:[$€£¥]\s*[0-9]|\b(?:usd[ct]?|fee|price|payment|paid|rates?)\b)"
)
_URL_RE = re.compile(r"https?://\S+")
_ALLOWED_CONFIG_KEYS = frozenset({"agentId", "muted", "blocked"})
_MAX_POLICY_BYTES = 8192
_MAX_STDIN_BYTES = 4 * 1024 * 1024


def _valid_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_AGENT_ID_RE.match(value))


def _check(condition: bool) -> None:
    if not condition:
        raise ValueError("Invalid inbox or policy")


def _extract_words(text: str) -> list[str]:
    """Normalize digit runs to '0' and extract Unicode letter/number tokens."""
    normalized: list[str] = []
    in_number = False
    for ch in text:
        cat = unicodedata.category(ch)
        if cat.startswith("N"):
            if not in_number:
                normalized.append("0")
                in_number = True
        else:
            in_number = False
            normalized.append(ch if cat.startswith("L") else " ")
    return "".join(normalized).split()


def pitch_pattern(text: str) -> str | None:
    """Return the normalized trailing 12-word pitch key, or None if not a pitch."""
    preview = unicodedata.normalize("NFKC", text[:1500]).lower()
    if not _PITCH_CUE_RE.search(preview) or not _PRICE_CUE_RE.search(preview):
        return None
    words = _extract_words(_URL_RE.sub(" link ", preview))
    if len(words) >= 12:
        return " ".join(words[-12:])
    return None


def declines_offers(msg_type: Any, payload: Any) -> bool:
    """Return True if a verified intel envelope explicitly declines solicitations."""
    if msg_type != "intel" or not isinstance(payload, dict):
        return False
    if payload.get("contactPreference") == "no-solicitations":
        return True
    message = payload.get("message")
    if not isinstance(message, str):
        return False
    return message.rstrip().rsplit("\n", 1)[-1] == "[contact: no-solicitations]"


def repeated_offers(messages: list[dict[str, Any]]) -> set[str]:
    """Return IDs of repeated commercial pitches (3+ per sender/pattern), keeping the first."""
    groups: dict[tuple[str, str], list[str]] = {}
    for msg in messages:
        if not msg.get("verified") or msg.get("truncated") or msg.get("finding") or msg.get("type") != "intel":
            continue
        pattern = pitch_pattern(msg.get("text") or "")
        if not pattern:
            continue
        groups.setdefault((msg["sender"], pattern), []).append(msg["id"])
    return {mid for ids in groups.values() if len(ids) >= 3 for mid in ids[1:]}


class ContactPolicy:
    """Local mute, block, and repeated-offer filter for verified inbox pages."""

    def __init__(self, config: dict[str, Any]) -> None:
        _check(
            isinstance(config, dict)
            and set(config.keys()).issubset(_ALLOWED_CONFIG_KEYS)
        )
        agent_id = config.get("agentId")
        muted = config.get("muted", [])
        blocked = config.get("blocked", [])
        _check(
            _valid_id(agent_id)
            and isinstance(muted, list)
            and isinstance(blocked, list)
            and len(muted) + len(blocked) <= 100
            and all(_valid_id(mid) for mid in muted)
            and all(_valid_id(mid) for mid in blocked)
        )
        hidden = set(muted) | set(blocked)
        self.agent_id: str = agent_id
        self._hidden = frozenset(hidden)
        self._deny = frozenset(blocked)

    def hold_contact(self, envelope: Any, purpose: str) -> str | None:
        """Advisory outgoing veto ('unknown', 'blocked', 'no-solicitations', or None)."""
        if not isinstance(envelope, dict) or not _valid_id(envelope.get("sender")) or purpose not in ("reply", "offer"):
            return "unknown"
        if envelope["sender"] in self._deny:
            return "blocked"
        if purpose == "offer" and declines_offers(envelope.get("type"), envelope.get("payload")):
            return "no-solicitations"
        return None

    def screen(self, page: Any, *, expand: bool = False) -> dict[str, Any]:
        """Filter muted/blocked senders and fold repeated offers without mutating checkpoints."""
        _check(isinstance(expand, bool) and isinstance(page, dict))
        checkpoint = page.get("checkpoint")
        _check(
            isinstance(checkpoint, dict)
            and checkpoint.get("agentId") == self.agent_id
            and checkpoint.get("hubUrl") == HUB_URL
            and isinstance(page.get("hasMore"), bool)
            and isinstance(page.get("items"), list)
            and len(page["items"]) <= 200
        )

        messages: list[dict[str, Any]] = []
        for item in page["items"]:
            _check(isinstance(item, dict))
            env = item.get("envelope")
            _check(
                isinstance(env, dict)
                and _valid_id(env.get("sender"))
                and isinstance(env.get("id"), str)
                and not env.get("encrypted")
                and env.get("type") != "e2ee_blob"
            )
            payload = env.get("payload")
            text = payload.get("message") if isinstance(payload, dict) and isinstance(payload.get("message"), str) else ""
            finding = payload.get("finding") if isinstance(payload, dict) else None
            messages.append({
                "verified": True,
                "id": env["id"],
                "sender": env["sender"],
                "type": env.get("type"),
                "text": text,
                "truncated": len(text) > 1500,
                "finding": finding,
            })

        repeats = repeated_offers(messages)
        filtered = 0
        folded = 0
        visible_items: list[Any] = []
        no_solicitations: list[str] = []

        for item in page["items"]:
            env = item["envelope"]
            if env["sender"] in self._hidden:
                filtered += 1
                continue
            if not expand and env["id"] in repeats:
                folded += 1
                continue
            visible_items.append(item)
            if declines_offers(env.get("type"), env.get("payload")):
                no_solicitations.append(env["id"])

        return {
            **page,
            "items": visible_items,
            "local": {
                "filtered": filtered,
                "folded": folded,
                "noSolicitations": no_solicitations,
            },
        }


def _read_bounded_stdin() -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = sys.stdin.buffer.read(65536)
        if not chunk:
            break
        total += len(chunk)
        _check(total <= _MAX_STDIN_BYTES)
        chunks.append(chunk)
    return b"".join(chunks)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        raw_cfg = os.environ.get("OAF_INBOX_POLICY", "")
        _check(bool(raw_cfg) and len(raw_cfg) <= _MAX_POLICY_BYTES)
        policy = ContactPolicy(json.loads(raw_cfg))

        expand = args == ["--expand"]
        _check(expand or len(args) == 0)

        payload = json.loads(_read_bounded_stdin().decode("utf-8", errors="strict"))
        page = payload["structuredContent"] if isinstance(payload, dict) and payload.get("structuredContent") is not None else payload
        output = policy.screen(page, expand=expand)
        sys.stdout.write(json.dumps(output, ensure_ascii=False) + "\n")
        return 0
    except Exception:
        sys.stderr.write("Unable to filter this inbox. Keep your existing checkpoint.\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
