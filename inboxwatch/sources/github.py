"""Read the owner's repositories and when each was last pushed to, from their GitHub repositories page."""
from __future__ import annotations

from datetime import datetime
from urllib.parse import quote

from ..browser import check_signed_in, open_page, wait_for
from ..models import Repo, SourceError
from .chats import _refuse_changes

HOST = "github.com"
START = "https://github.com/repos"      # needs a sign-in, so signed out it leads to the login page
_LOGIN = "() => document.querySelector('meta[name=user-login]')?.content"
_REPOS = """() => {
  const rows = [...document.querySelectorAll('#user-repositories-list li')];
  if (!rows.length && !document.querySelector('#user-repositories-list, .blankslate')) return null;
  return {repos: rows.map(row => ({
    name: row.querySelector('a[itemprop~=name]')?.textContent.trim() || '',
    pushed: row.querySelector('relative-time')?.getAttribute('datetime') || '',
    private: [...row.querySelectorAll('.Label')].some(e => /^Private/.test(e.textContent.trim()))}))};
}"""


def fetch(context, limit: int = 6) -> list[Repo]:
    """Return the most recently pushed repositories, newest first."""
    context.route("**/*", _refuse_changes)
    try:
        with open_page(context, START) as page:
            login = wait_for(page, _LOGIN, HOST)
            page.goto(f"https://{HOST}/{quote(login)}?tab=repositories", wait_until="domcontentloaded")
            found = wait_for(page, _REPOS, HOST)
            check_signed_in(page, HOST)
    finally:
        context.unroute("**/*", _refuse_changes)
    if not all(r["name"] for r in found["repos"]):
        raise SourceError(f"{HOST} loaded, but its repository list was not recognised.")
    repos = [Repo(r["name"], datetime.fromisoformat(r["pushed"]).astimezone().replace(tzinfo=None), r["private"],
                  f"https://{HOST}/{quote(login)}/{quote(r['name'])}")
             for r in found["repos"] if r["pushed"]]     # an empty repository has no push
    return sorted(repos, key=lambda r: r.pushed, reverse=True)[:limit]
