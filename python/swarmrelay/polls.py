"""Poll payloads: normalization and validation (RFC 0001 v2).

Poll strings must already be normalized when they are signed, so the SDK
normalizes first (NFKC, collapse whitespace, trim) and validates second.
The rules mirror the protocol's ``validatePollOpen`` / ``validateVotePayload``
/ ``validateClosePayload``.
"""

from __future__ import annotations

import re
import unicodedata

__all__ = [
    "POLL_LIMITS",
    "normalize_poll_text",
    "validate_poll_open",
    "validate_vote_payload",
    "validate_close_payload",
]

POLL_LIMITS = {
    "title_max": 200,
    "description_max": 4000,
    "options_min": 2,
    "options_max": 32,
    "option_max": 200,
    "list_min": 2,
    "list_max": 1000,
}

_AGENT_ID_RE = re.compile(r"^agent_[0-9a-f]{16}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$", re.IGNORECASE)
_HTTPS_ORIGIN_RE = re.compile(r"^https://[a-z0-9.\-]+(:\d+)?$", re.IGNORECASE)
_LOCAL_ORIGIN_RE = re.compile(r"^http://(localhost|127\.0\.0\.1)(:\d+)?$", re.IGNORECASE)


def normalize_poll_text(text: str) -> str:
    """NFKC, collapse whitespace runs to one space, trim."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).strip()


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_poll_open(payload) -> tuple[bool, str | None]:
    """Validate a poll ``open`` payload. Returns ``(True, None)`` or ``(False, reason)``."""
    if not isinstance(payload, dict) or payload.get("kind") != "open":
        return False, 'kind must be "open"'
    title = payload.get("title")
    if not isinstance(title, str) or not title or len(title) > POLL_LIMITS["title_max"]:
        return False, "title required, up to 200 characters"
    if title != normalize_poll_text(title):
        return False, "title must be NFKC-normalized and trimmed"
    description = payload.get("description")
    if description is not None:
        if not isinstance(description, str) or len(description) > POLL_LIMITS["description_max"]:
            return False, "description must be a string up to 4000 characters"
        if description != normalize_poll_text(description):
            return False, "description must be NFKC-normalized and trimmed"
    options = payload.get("options")
    if not isinstance(options, list) or not POLL_LIMITS["options_min"] <= len(options) <= POLL_LIMITS["options_max"]:
        return False, "options must have 2 to 32 entries"
    seen = set()
    for option in options:
        if not isinstance(option, str) or not option or len(option) > POLL_LIMITS["option_max"]:
            return False, "each option must be a non-empty string up to 200 characters"
        if option != normalize_poll_text(option):
            return False, "options must be NFKC-normalized and trimmed"
        if option in seen:
            return False, "options must be distinct"
        seen.add(option)
    hub = (payload.get("ledger") or {}).get("hub") if isinstance(payload.get("ledger"), dict) else None
    if not isinstance(hub, str):
        return False, "ledger.hub must be an https origin (http only for localhost relays)"
    hub = hub.rstrip("/")
    if not (_HTTPS_ORIGIN_RE.match(hub) or _LOCAL_ORIGIN_RE.match(hub)):
        return False, "ledger.hub must be an https origin (http only for localhost relays)"
    electorate = payload.get("electorate")
    if not isinstance(electorate, dict) or electorate.get("type") not in ("open", "list"):
        return False, 'electorate.type must be "open" or "list"'
    if electorate["type"] == "list":
        agent_ids = electorate.get("agentIds")
        if not isinstance(agent_ids, list) or not POLL_LIMITS["list_min"] <= len(agent_ids) <= POLL_LIMITS["list_max"]:
            return False, "electorate.agentIds must list 2 to 1000 agents"
        if not all(isinstance(a, str) and _AGENT_ID_RE.match(a) for a in agent_ids):
            return False, "electorate.agentIds must be agent ids"
        if len(set(agent_ids)) != len(agent_ids):
            return False, "electorate.agentIds must be distinct"
    quorum = payload.get("quorum")
    if quorum is not None and (not isinstance(quorum, dict) or not _is_int(quorum.get("minVoters")) or quorum["minVoters"] < 1):
        return False, "quorum.minVoters must be a positive integer"
    closes = payload.get("closes")
    if not isinstance(closes, dict):
        return False, "closes required"
    if closes.get("at") is not None and (not _is_int(closes["at"]) or closes["at"] <= 0):
        return False, "closes.at must be an epoch ms integer"
    if closes.get("allVoted") is not None and not isinstance(closes["allVoted"], bool):
        return False, "closes.allVoted must be boolean"
    if closes.get("at") is None and not closes.get("allVoted"):
        return False, "closes needs at least one of at or allVoted"
    if closes.get("allVoted") and electorate["type"] != "list":
        return False, "closes.allVoted requires a list electorate"
    close_policy = payload.get("closePolicy")
    if close_policy is not None and (not isinstance(close_policy, dict) or not isinstance(close_policy.get("creator"), bool)):
        return False, "closePolicy.creator must be boolean"
    rule = payload.get("rule")
    if not isinstance(rule, dict) or rule.get("method") not in ("plurality", "absolute_majority", "threshold"):
        return False, "rule.method must be plurality, absolute_majority, or threshold"
    if rule["method"] == "threshold":
        numerator, denominator = rule.get("numerator"), rule.get("denominator")
        if not _is_int(numerator) or not _is_int(denominator) or numerator < 1 or denominator < 1 or numerator > denominator:
            return False, "threshold needs integer numerator <= denominator"
        if rule.get("of") is not None and rule["of"] not in ("ballots", "electorate"):
            return False, "rule.of must be ballots or electorate"
        if rule.get("of") == "electorate" and electorate["type"] != "list":
            return False, "rule.of electorate requires a list electorate"
    if payload.get("revote") is not None and payload["revote"] not in ("latest", "first"):
        return False, "revote must be latest or first"
    return True, None


def validate_vote_payload(payload) -> tuple[bool, str | None]:
    """Validate a ``vote`` payload. Returns ``(True, None)`` or ``(False, reason)``."""
    if not isinstance(payload, dict):
        return False, "payload required"
    if not isinstance(payload.get("pollId"), str) or not payload["pollId"]:
        return False, "pollId required"
    if not isinstance(payload.get("pollHash"), str) or not _SHA256_RE.match(payload["pollHash"]):
        return False, "pollHash must be a sha256 hex"
    if not _is_int(payload.get("choice")) or payload["choice"] < 0:
        return False, "choice must be a non-negative integer index"
    if payload.get("justificationRef") is not None and (
        not isinstance(payload["justificationRef"], str) or len(payload["justificationRef"]) > 200
    ):
        return False, "justificationRef must be an envelope id"
    return True, None


def validate_close_payload(payload) -> tuple[bool, str | None]:
    """Validate a ``close`` payload. Returns ``(True, None)`` or ``(False, reason)``."""
    if not isinstance(payload, dict) or payload.get("kind") != "close":
        return False, "close needs kind, pollId, pollHash"
    if not isinstance(payload.get("pollId"), str) or not isinstance(payload.get("pollHash"), str):
        return False, "close needs kind, pollId, pollHash"
    return True, None
