"""The Claude plan limits, from the file the inboxwatch-limits add-on for Claude Code writes on this computer."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

NAMES = {"five_hour": "5-hour limit", "seven_day": "Weekly limit"}


@dataclass(frozen=True)
class Limit:
    name: str
    used: int                   # whole percent
    resets: datetime | None
    at: datetime                # when Claude reported it


def _local(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone().replace(tzinfo=None)


def read(path: Path, now: datetime) -> list[Limit]:
    """Empty if there is no usable reading. A window that has reset since then counts as unused."""
    try:
        saved = json.loads(path.read_text("utf-8"))
        at, found = _local(saved["at"]), {}
        for item in saved["limits"]:
            if item["kind"] in NAMES:
                resets = _local(item["resetsAt"]) if item.get("resetsAt") else None
                used = 0 if resets and resets <= now else min(100, max(0, round(item["percentUsed"])))
                found[item["kind"]] = Limit(NAMES[item["kind"]], used, resets, at)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return []       # missing, or being written right now
    return [found[kind] for kind in NAMES if kind in found]
