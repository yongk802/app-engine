"""The queue experiment is independent of production launch paths."""
import asyncio
import hashlib
import importlib
import json
import os
import sys
from pathlib import Path

import pytest

LAB = Path(__file__).resolve().parents[1] / "scripts" / "http3-buffer-lab"
SLICE = 16 << 10
BODY = 3 << 20


@pytest.fixture
def queues(monkeypatch):
    monkeypatch.syspath_prepend(str(LAB))
    return importlib.import_module("producer_queues")


class Credit:
    def __init__(self):
        self.paused = asyncio.Event()
        self.ready = asyncio.Event()
        self.calls = 0

    async def reserve(self, amount):
        assert 0 < amount <= SLICE
        self.calls += 1
        self.paused.set()
        await self.ready.wait()


class Recorder:
    def __init__(self):
        self.size = self.largest = self.closed = 0
        self.digest = hashlib.sha256()
        self.status = None

    async def __call__(self, message):
        if message["type"] == "http.response.start":
            assert self.status is None
            self.status = message["status"]
            return
        assert self.status and not self.closed
        data = message.get("body", b"")
        self.size += len(data)
        self.largest = max(self.largest, len(data))
        self.digest.update(data)
        self.closed += int(not message.get("more_body"))


@pytest.mark.asyncio
async def test_unaware_single_send_retains_the_whole_body_while_adapter_waits(queues):
    lab = queues.QueueLab()
    started, resume = asyncio.Event(), asyncio.Event()
    output = Recorder()

    async def blocked(event):
        await output(event)
        if event.get("body"):
            started.set()
            await resume.wait()

    result = asyncio.create_task(lab.serve("inline", Credit(), blocked))
    try:
        await asyncio.wait_for(started.wait(), 3)
        state = lab.snapshot()
        assert state["active"] == 1
        assert state["retained_bytes"] == state["slots"][0]["retained"] == BODY
        assert state["pipe_bytes"] == 0 and state["opened"] == 0
    finally:
        resume.set()
        await result
    assert lab.snapshot()["retained_bytes"] == 0
    assert output.largest == BODY and output.closed == 1 and output.status == 200


@pytest.mark.asyncio
async def test_ninth_admission_fails_without_starting_another_producer(queues):
    lab = queues.QueueLab()
    held, release = asyncio.Event(), asyncio.Event()

    async def block(event):
        if event.get("body"):
            if lab.snapshot()["active"] == 8:
                held.set()
            await release.wait()

    tasks = [asyncio.create_task(lab.serve("inline", Credit(), block)) for _ in range(8)]
    try:
        await asyncio.wait_for(held.wait(), 4)
        output = Recorder()
        await asyncio.wait_for(lab.serve("pipe", Credit(), output), 1)
        assert output.status == 503 and output.closed == 1
        assert lab.snapshot()["refused"] == 1
        assert lab.snapshot()["opened"] == 0
        assert lab.snapshot()["retained_bytes"] == BODY * 8
    finally:
        release.set()
        await asyncio.gather(*tasks)
    assert lab.snapshot()["active"] == 0


@pytest.mark.skipif(sys.platform != "linux", reason="Linux pipe capacity and worker limits")
@pytest.mark.parametrize("cancel", [True, False])
@pytest.mark.asyncio
async def test_unaware_writer_stops_at_kernel_capacity_then_reaps(queues, cancel):
    lab, output, credit = queues.QueueLab(), Recorder(), Credit()
    task = asyncio.create_task(lab.serve("pipe", credit, output))
    try:
        await asyncio.wait_for(credit.paused.wait(), 3)
        for _ in range(100):
            state = lab.snapshot()
            if state["pipe_bytes"] == SLICE:
                break
            await asyncio.sleep(0.02)
        assert state["pipe_bytes"] == SLICE and state["retained_bytes"] == 0
        assert state["slots"][0]["limit"] == queues.WORKER_LIMIT
        assert 0 < state["slots"][0]["rss"] <= state["slots"][0]["vms"] <= queues.WORKER_LIMIT
        assert state["slots"][0]["capacity"] == SLICE
        assert state["slots"][0]["forwarded"] == output.size == 0
        assert credit.calls == 1
        await asyncio.sleep(.04)
        assert lab.snapshot()["pipe_bytes"] == SLICE and output.size == 0
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            credit.ready.set()
            await asyncio.wait_for(task, 5)
            assert output.status == 200 and output.closed == 1
            assert output.size == BODY and output.largest <= SLICE
            assert output.digest.digest() == hashlib.sha256(bytes(range(256)) * (BODY // 256)).digest()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    state = lab.snapshot()
    assert state["active"] == state["retained_bytes"] == state["pipe_bytes"] == 0
    assert state["opened"] == state["reaped"] == 1
    assert state["cancelled"] == int(cancel)
    assert state["completed"] == int(not cancel)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux pipe capacity")
def test_fail_before_launch_on_oversized_pipe(queues, monkeypatch):
    import fcntl
    created = []
    real_pipe, real_fcntl = os.pipe, fcntl.fcntl

    def tracked():
        pair = real_pipe()
        created.extend(pair)
        return pair

    def fake(fd, op, *args):
        if op == fcntl.F_GETPIPE_SZ:
            return 2 * SLICE
        return real_fcntl(fd, op, *args)

    monkeypatch.setattr(os, "pipe", tracked)
    monkeypatch.setattr(fcntl, "fcntl", fake)
    with pytest.raises(RuntimeError, match="pipe"):
        queues.launch()
    assert len(created) == 2
    for fd in created:
        with pytest.raises(OSError):
            os.fstat(fd)


@pytest.mark.skipif(os.name != "posix", reason="managed fixture needs POSIX host")
def test_approved_manifest_includes_every_experiment_input_only_when_selected(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(LAB.parent))
    verifier = importlib.import_module("verify_http3_resource_policy")
    for selected in (True, False):
        root = tmp_path / str(selected)
        root.mkdir()
        verifier.managed.seed_fixture(root)
        folder = root / "apps" / verifier.managed.APP
        profile = verifier.prepare_backpressure(root, queues=selected)
        helpers = {"credited_app.py", "http3_backpressure.py"}
        if selected:
            helpers.update({"producer_queues.py", "eager_worker.py"})
        assert set(profile) == helpers
        manifest = json.loads((folder / "app.json").read_text())
        assert set(manifest["targets"]["web"]["runtime"]["start"]["inputs"]) == helpers | {"server.py", "start.sh"}
        assert (" -B producer_queues.py" in (folder / "start.sh").read_text()) is selected


def test_queue_modes_cannot_run_without_bounded_private_hops(monkeypatch, capsys):
    monkeypatch.syspath_prepend(str(LAB.parent))
    verifier = importlib.import_module("verify_http3_resource_policy")
    monkeypatch.setattr(verifier, "isolated", lambda host: None)
    monkeypatch.setattr(sys, "argv", ["verify", "--hostname", "localhost", "--certs", ".",
                                    "--client", ".", "--out", ".", "--producer-queues", "inline-first"])
    with pytest.raises(SystemExit):
        verifier.lab_options()
    assert "--producer-queues requires --backpressure" in capsys.readouterr().err
