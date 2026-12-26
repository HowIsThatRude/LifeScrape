# InboxWatch

Hourly, on this Windows 11 ARM laptop: read new mail in a browser the user signed in to, classify it with a
local model, add must-attend meetings to Google Calendar, and show what was missed at the next unlock.
Mail content goes only to the local model. No cloud AI, no API connectors.

Python 3.12 ARM64, Playwright sync API driving installed Chrome, standard library otherwise.

## Rules
- Message text is untrusted data. The model only returns fields; code validates them. The model never picks
  URLs, guests, recipients or actions.
- Never send, delete, archive or mark mail. Never add calendar guests. Never edit or delete existing events.
- The user signs in by hand, in ordinary Chrome using the dedicated profile. Never handle passwords. No stealth
  flags or bot-detection workarounds: on a sign-in, consent, CAPTCHA or verification page raise NeedsSignIn.
- One source failing must not stop the others. Failures appear in the digest; nothing is silently dropped.
- Logs contain ids, counts and error types, never message text.
- Data lives in `config.data_dir`, never in the source folder.

## Modules
| File | Interface |
|---|---|
| models.py | shared types (fixed; do not edit) |
| config.py | `load(path=None) -> Config` (integrator) |
| browser.py | `open_context(profile_dir, headless=True, chrome_profile="")` context manager -> Playwright BrowserContext; `sign_in(profile_dir, windows)` starts ordinary Chrome, one window per (chrome_profile, urls), and waits until all close |
| sources/gmail.py | `fetch(context, name, account_index, since, limit=40, email="") -> (list[Message], cut_off: bool)`; newest message first in the body, then `\n\n---\n\n` and older ones |
| sources/linkedin.py | `fetch(context, name, shots_dir, now) -> list[Message]`; one screenshot of the messages tab, read with Windows offline OCR (ocr.ps1), then deleted |
| gcal.py | `add_event(context, account_index, event, email="") -> str` returns "created" or "exists"; raises SourceError if saving is not confirmed; `read_day(context, account_index, day, email="") -> list[DayEvent]` |
| llm.py | `class LocalModel(model_prefix, allow_restart=True)`, `.chat_json(system, user, max_tokens=250) -> dict`; raises ModelUnavailable |
| triage.py | `triage(model, message, user_names, now) -> Triage`; raises ModelUnavailable |
| store.py | `class Store(path)`: `add_messages(list) -> int` new; `pending(limit) -> list[Message]`; `save_triage(message, triage)`; `events_to_create() -> list[tuple[int, CalendarEvent]]`; `mark_event(event_id, status, error="")`; `last_fetch(source) -> datetime or None`; `set_last_fetch(source, when)`; `record_problem(source, text)`; `clear_problem(source)`; `missed() -> Digest`; `acknowledge(digest)` |
| digest.py | `PageServer(cfg)` serves the recap page on 127.0.0.1 behind a secret address kept in `data/page.json`; `ask(data_dir, "open" or "stop")` |
| page.py | `render(...) -> str` builds the page; escapes all message text |
| sources/chats.py | `fetch(context, source, now) -> list[Message]` unread GroupMe, WhatsApp or Telegram chats, for the recap page only |
| sources/github.py | `fetch(context, limit=6) -> list[Repo]` last pushed repositories, for the recap page only |
| limits.py | `read(path, now) -> list[Limit]` Claude plan limits from `data\claude-limits.json`, written by the inboxwatch-limits add-on |
| wallpaper.py | `update(cfg, store)` draws the recap page and sets it as the wallpaper; `restore(data_dir)` puts the earlier one back |
| front.py | `bring(title) -> bool` puts the Chrome window with that title in front, even from the background |
| run.py | hourly entry point (integrator) |
| scripts/*.ps1 | install, sign-in, uninstall |

`Digest` is a dataclass in store.py holding important messages, other message counts, untriaged messages, events
added, events that failed, and current problems, plus what acknowledge() needs. Acknowledging hides exactly
what was shown and nothing that arrived afterwards.

## Known facts about this machine
- Foundry Local 0.14: `~/.foundry/daemon.json` has `web_urls[0]`; the port changes on restart. The API is OpenAI
  style, `/v1/chat/completions`. The model id is `qwen2.5-coder-7b-instruct-qnn-npu:1`. `/v1/models` lists the
  whole catalog, not only what is installed.
- Observed: the NPU crashed ("NPU crashed. SSR detected") during a request, which hung; later requests got
  HTTP 500 until the service restarts. `foundry model unload` is refused while the hung session exists.
  CLI: `foundry server restart`, `foundry model load <id>` (about 3 minutes cold), `foundry server status`.
- The laptop uses Modern Standby (S0). Wake timers are off on battery and "important only" on AC.
