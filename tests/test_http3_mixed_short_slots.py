"""A slow request must not strand work while the sibling slot is available."""

import asyncio
import importlib
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


@pytest.mark.asyncio
async def test_short_slots_drain_the_shared_session_queue(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    mixed = importlib.import_module("benchmark_http3_mixed")
    monkeypatch.setattr(mixed, "SHORT_INTERVAL_MS", 0)
    sibling_finished = asyncio.Event()
    processed = []

    async def short(_client, _headers, session, receipt, _elapsed, **_options):
        if session == 0:
            index = receipt["request_index"]
            if index == 0:
                await sibling_finished.wait()
            processed.append(index)
            if len(processed) == mixed.SHORTS_PER_SESSION - 1:
                sibling_finished.set()

    monkeypatch.setattr(mixed, "_short", short)
    requests = [
        {"request_index": index, "session_index": index % mixed.SESSIONS}
        for index in range(mixed.SHORT_REQUESTS)
    ]
    sessions = list(range(mixed.SESSIONS))
    await asyncio.wait_for(mixed._short_requests(sessions, {}, sessions, requests, lambda: 0), timeout=1)
    assert len(processed) == mixed.SHORTS_PER_SESSION
    assert processed[-1] == 0
