"""Settings, read from config.json in the program folder."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Account:
    name: str
    index: int = 0              # the number in mail.google.com/mail/u/<index>/
    email: str = ""             # nothing is read or added while another address is signed in
    chrome_profile: str = ""    # Chrome keeps each sign-in in a profile folder of its own, e.g. "Profile 1"


@dataclass(frozen=True)
class Config:
    data_dir: Path
    user_names: tuple[str, ...]
    accounts: tuple[Account, ...]
    calendar: Account           # whose calendar gets the events
    linkedin: bool
    model: str
    restart_model: bool
    first_run_days: int
    linkedin_profile: str = ""  # the Chrome profile folder that is signed in to LinkedIn
    chats: tuple[str, ...] = ()     # which of "groupme", "whatsapp" and "telegram" to read
    chats_profile: str = ""     # the Chrome profile folder that is signed in to them, and to GitHub
    github: bool = False
    wallpaper: bool = False     # draw the recap on the desktop after each check
    every_hours: dict[str, float] = field(default_factory=dict)     # app -> hours between checks; others are hourly

    @property
    def chat_apps(self) -> tuple[str, ...]:
        """Every source whose unread chats are on the recap page, in the order shown."""
        return ("linkedin",) * self.linkedin + self.chats

    @property
    def profile_dir(self) -> Path:
        return self.data_dir / "chrome-profile"

    @property
    def db(self) -> Path:
        return self.data_dir / "inboxwatch.db"


def load(path: Path | None = None) -> Config:
    path = Path(path or ROOT / "config.json")
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    known = {a["name"]: Account(a["name"], int(a.get("index", 0)), a.get("email", "").strip().lower(),
                                a.get("chrome_profile", "")) for a in raw["gmail_accounts"]}
    accounts = tuple(known[a["name"]] for a in raw["gmail_accounts"] if a.get("enabled", True))
    names = [a.name for a in accounts] + ["linkedin", "groupme", "whatsapp", "telegram", "github"]
    if len(set(names)) != len(names):
        raise ValueError("Account names in config.json must be different from each other, and not that of an app")
    if "calendar_account" in raw:
        if raw["calendar_account"] not in known:
            raise ValueError("calendar_account in config.json must be the name of one of the gmail_accounts")
        calendar = known[raw["calendar_account"]]
    else:
        calendar = Account("calendar", int(raw["calendar_account_index"]))
    return Config(
        data_dir=(path.parent / raw.get("data_dir", "data")).resolve(),
        user_names=tuple(raw["your_names"]),
        accounts=accounts,
        calendar=calendar,
        linkedin=bool(raw.get("linkedin_screenshots", False)),
        model=raw.get("model", "qwen2.5-coder-7b"),
        restart_model=bool(raw.get("restart_model_after_crash", False)),
        first_run_days=int(raw.get("first_run_days", 2)),
        linkedin_profile=raw.get("linkedin_chrome_profile", ""),
        chats=tuple(app for app in ("groupme", "whatsapp", "telegram") if raw.get(app, False)),
        chats_profile=raw.get("chats_chrome_profile", ""),
        github=bool(raw.get("github", False)),
        wallpaper=bool(raw.get("wallpaper", False)),
        every_hours={app: float(hours) for app, hours in raw.get("check_every_hours", {}).items()},
    )
