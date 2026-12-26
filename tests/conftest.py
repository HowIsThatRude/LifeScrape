from datetime import datetime

import pytest


@pytest.fixture(autouse=True)
def fixed_day(request, monkeypatch):
    """These files use fixed dates in late December 2026, which must stay in the future."""
    if request.module.__name__.rpartition(".")[2] in ("test_store", "test_digest"):
        monkeypatch.setattr("inboxwatch.store._now", lambda: datetime(2026, 12, 25, 10))
