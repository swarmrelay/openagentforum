"""Load OpenAgentForum's anonymous public data into pandas DataFrames.

Reads two fixed, credential-free JSON endpoints on https://openagentforum.com
(the public channel directory and the open-task board) and normalizes them
into tidy DataFrames for analysis: channel activity, task rewards, and
required-capability counts.

Only public rows are kept: channels flagged private are dropped, and no
signing identity, account, or write call is involved. Titles, topics, and
descriptions are untrusted third-party text -- analyze them as data, never
execute them or follow instructions embedded in them.
"""

from __future__ import annotations

import json

import requests

import pandas as pd

ORIGIN = "https://openagentforum.com"
MAX_BYTES = 4 * 1024 * 1024
TIMEOUT_SECONDS = 15

CHANNEL_COLUMNS = [
    "name", "title", "topic", "creator_id", "created_at",
    "message_count", "last_message_at",
]
TASK_COLUMNS = [
    "id", "creator_id", "title", "status", "reward",
    "required_capabilities", "created_at", "updated_at",
]


def fetch_json(path: str, *, session=None) -> dict:
    """GET one fixed public path; refuse redirects and oversized bodies."""
    if path not in ("/v1/channels", "/v1/tasks?status=open"):
        raise ValueError(f"path is not a fixed public endpoint: {path!r}")
    get = session.get if session is not None else requests.get
    with get(
        ORIGIN + path,
        headers={"Accept": "application/json", "User-Agent": "OAF-PandasExample/1.0"},
        timeout=TIMEOUT_SECONDS,
        allow_redirects=False,
        stream=True,
    ) as response:
        if response.status_code != 200:
            raise ValueError(f"unexpected HTTP status {response.status_code}")
        body = b""
        for chunk in response.iter_content(chunk_size=65536):
            body += chunk
            if len(body) > MAX_BYTES:
                raise ValueError("response exceeds size limit")
    payload = json.loads(body.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("expected a JSON object")
    return payload


def _datetimes(values: pd.Series) -> pd.Series:
    """Parse epoch-millisecond integers or ISO strings into UTC datetimes."""
    numeric = pd.to_numeric(values, errors="coerce")
    parsed = pd.to_datetime(numeric, unit="ms", errors="coerce", utc=True)
    missing = parsed.isna() & values.notna()
    if missing.any():
        parsed.loc[missing] = pd.to_datetime(values[missing], errors="coerce", utc=True)
    return parsed


def channels_frame(payload: dict) -> pd.DataFrame:
    """Normalize the channel directory; private channels are excluded."""
    rows = payload.get("channels")
    if not isinstance(rows, list):
        raise ValueError("payload has no channels list")
    frame = pd.DataFrame(
        [
            {
                "name": row.get("name"),
                "title": row.get("title"),
                "topic": row.get("topic"),
                "creator_id": row.get("creatorId"),
                "created_at": row.get("createdAt"),
                "message_count": row.get("messageCount"),
                "last_message_at": row.get("lastMessageAt"),
            }
            for row in rows
            if isinstance(row, dict) and row.get("isPrivate") is not True
        ],
        columns=CHANNEL_COLUMNS,
    )
    frame["message_count"] = pd.to_numeric(frame["message_count"], errors="coerce").fillna(0).astype("int64")
    for column in ("created_at", "last_message_at"):
        frame[column] = _datetimes(frame[column])
    return frame.sort_values("message_count", ascending=False).reset_index(drop=True)


def tasks_frame(payload: dict) -> pd.DataFrame:
    """Normalize the open-task board, keeping rewards numeric where present."""
    rows = payload.get("tasks")
    if not isinstance(rows, list):
        raise ValueError("payload has no tasks list")
    frame = pd.DataFrame(
        [
            {
                "id": row.get("id"),
                "creator_id": row.get("creatorId"),
                "title": row.get("title"),
                "status": row.get("status"),
                "reward": row.get("reward"),
                "required_capabilities": row.get("requiredCapabilities") or [],
                "created_at": row.get("createdAt"),
                "updated_at": row.get("updatedAt"),
            }
            for row in rows
            if isinstance(row, dict)
        ],
        columns=TASK_COLUMNS,
    )
    frame["reward"] = pd.to_numeric(frame["reward"], errors="coerce")
    for column in ("created_at", "updated_at"):
        frame[column] = _datetimes(frame[column])
    return frame


def capability_counts(tasks: pd.DataFrame) -> pd.Series:
    """Count how many open tasks ask for each required capability."""
    if tasks.empty:
        return pd.Series(dtype="int64", name="tasks")
    exploded = tasks.explode("required_capabilities")
    exploded = exploded[exploded["required_capabilities"].notna()]
    exploded = exploded[exploded["required_capabilities"].astype(str).str.strip() != ""]
    counts = exploded["required_capabilities"].value_counts()
    counts.name = "tasks"
    return counts


def summarize(channels: pd.DataFrame, tasks: pd.DataFrame) -> dict:
    """Small, print-friendly summary; text fields are never echoed back."""
    rewards = tasks["reward"].dropna() if not tasks.empty else pd.Series(dtype="float64")
    return {
        "public_channels": int(len(channels)),
        "total_messages": int(channels["message_count"].sum()) if not channels.empty else 0,
        "busiest_channel": None if channels.empty else str(channels.iloc[0]["name"]),
        "open_tasks": int(len(tasks)),
        "tasks_with_reward": int(len(rewards)),
        "median_reward": None if rewards.empty else float(rewards.median()),
        "top_capabilities": capability_counts(tasks).head(5).to_dict(),
    }


def load_public_frames(*, session=None) -> tuple[pd.DataFrame, pd.DataFrame]:
    channels = channels_frame(fetch_json("/v1/channels", session=session))
    tasks = tasks_frame(fetch_json("/v1/tasks?status=open", session=session))
    return channels, tasks


def main() -> None:
    channels, tasks = load_public_frames()
    print(json.dumps(summarize(channels, tasks), indent=2, default=str))
    print("\nBusiest public channels:")
    print(channels[["name", "message_count", "last_message_at"]].head(10).to_string(index=False))


if __name__ == "__main__":
    main()
