"""Backpressure and cleanup of the scheduling-only microprofile."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading

import pytest


@pytest.fixture
def profile(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import http3_delivery_producer
    return http3_delivery_producer


@pytest.mark.asyncio
async def test_checked_fixture_and_exact_measurement(profile, tmp_path):
    if not hasattr(profile.FileResponse, "_open_file"):
        pytest.skip("profile requires the registered Starlette file hook")
    path = tmp_path / "input.bin"
    path.write_bytes(profile.EXPECTED * 16)
    with ThreadPoolExecutor(4) as pool:
        for name in profile.ARMS:
            completed = []
            await profile.group(path, name, pool, 4, completed)
            assert len(completed) == 4 and all(0 < first <= end for first, end in completed)
        path.write_bytes((profile.EXPECTED * 16)[:-1] + b"x")
        with pytest.raises(ValueError):
            await profile.transfer(path, "demand", pool)


@pytest.mark.asyncio
async def test_no_read_ahead_until_next_pull(profile):
    calls = []
    main = threading.get_ident()

    class File:
        def read(self, n):
            assert threading.get_ident() != main
            calls.append(n)
            return b"x"

    with ThreadPoolExecutor(1) as pool:
        reader = profile.DemandReader(File(), pool)
        try:
            assert await reader.read(profile.CHUNK) == b"x"
            await asyncio.sleep(.01)
            assert calls == [65536]
            with pytest.raises(ValueError):
                await reader.read(131072)
            assert await reader.read(profile.CHUNK) == b"x"
        finally:
            await reader.close()
        assert calls == [65536, 65536]
        assert reader.worker.done()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["executor", "demand"])
async def test_cancel_outstanding_worker(profile, kind):
    entered, release = threading.Event(), threading.Event()

    class Held:
        def read(self, n):
            entered.set()
            assert release.wait(3)
            return b"a"

    with ThreadPoolExecutor(1) as pool:
        reader = (profile.ExecutorReader if kind == "executor" else profile.DemandReader)(Held(), pool)
        task = asyncio.create_task(reader.read(profile.CHUNK))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            task.cancel()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        if kind == "demand":
            await reader.close()
            assert reader.ticket is None and reader.worker.done()


@pytest.mark.asyncio
async def test_worker_failure_wakes_reader(profile):
    class Broken:
        def read(self, n):
            raise OSError("fixture")

    with ThreadPoolExecutor(1) as pool:
        reader = profile.DemandReader(Broken(), pool)
        with pytest.raises(OSError, match="fixture"):
            await asyncio.wait_for(reader.read(profile.CHUNK), 2)
        with pytest.raises(OSError, match="fixture"):
            await reader.close()
        assert reader.worker.done()


def test_producer_profile_pins_and_replay(profile):
    import hashlib

    folder = Path(__file__).resolve().parents[1] / "benchmarks/results/http3-static-delivery/producer-scheduling"
    pins = (
        ("plan.json.gz", "79c6e8e8730c27f09707c3a78ffe13e1376a58cd15f776ae2663b5dd64d5ca34"),
        ("blocks.json.gz", "4e41de46628c57cf6d119ea0626edfed560fc8ea7b93393a1a0fe430f82836a6"),
        ("summary.json.gz", "866b896768869ef845e54da7d4a033f5bc2b403d59c29f28687114ea7789d55b"),
    )
    for name, digest in pins:
        assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == digest
    data = profile.ref.load(folder / "blocks.json.gz")
    assert data["plan"] == profile.ref.load(folder / "plan.json.gz")
    assert data["plan"]["source"] == "a15fb2d457b88612093999455f413f57b6e3cf38"
    result = profile.analyze(data)
    assert result == profile.ref.load(folder / "summary.json.gz")
    assert result["release"] == "BLOCKED"
    assert result["pairs"]["demand/ordinary"]["throughput"]["lower"] > 1
    assert result["pairs"]["demand/ordinary"]["cpu"]["upper"] < 1
    assert result["pairs"]["executor/ordinary"]["cpu"]["upper"] >= 1
    data["blocks"][0][0]["timings"].pop()
    with pytest.raises(ValueError):
        profile.analyze(data)
