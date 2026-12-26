import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "mcp_server"))

import weather_broker as broker  # noqa: E402


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    broker._cache.clear()
    monkeypatch.setattr(broker.time, "sleep", lambda _: None)
