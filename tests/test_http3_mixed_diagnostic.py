"""Synthetic fixture records only. No listeners, network, or executable are required."""
import gzip
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
PIDS = {"engine": 501, "edge": 502}
LIBRARIES = "libcurl/8.23.0 GnuTLS/3.8.14 nghttp2/1.69.0 ngtcp2/1.22.1 nghttp3/1.15.0"


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import http3_mixed_diagnostic
    return http3_mixed_diagnostic


def test_corrected_library_is_required_in_both_consumers(lab):
    loaded = "PycURL/7.45.7 " + LIBRARIES
    cli = "curl 8.23.0 (aarch64-unknown-linux-musl) " + LIBRARIES
    assert lab.versions(loaded, cli)["nghttp3"] == "1.15.0"
    for old in ("1.13.1", "1.15.01", "1.15.0 nghttp3/1.13.1"):
        with pytest.raises(ValueError):
            lab.versions(loaded.replace("1.15.0", old), cli)
        with pytest.raises(ValueError):
            lab.versions(loaded, cli.replace("1.15.0", old))


@pytest.mark.parametrize("proto", ["h2", "h3"])
def test_verifies_observed_alpn_and_independent_strict_response(lab, monkeypatch, proto):
    negotiated = [b"Verification: OK", b"ALPN protocol: " + proto.encode(), b"synthetic-secret"]
    reply = [b"200 " + proto[-1:].encode() + b" 0 1"]
    calls = []

    def read(*args):
        calls.append(args)
        return b"\n".join(negotiated if args[0] == "openssl" else reply)

    monkeypatch.setattr(lab, "_output", read)
    result = lab.probe(proto, 4433, Path("ca"))
    assert result["alpn"] == proto and "synthetic-secret" not in json.dumps(result)
    assert "-verify_ip" in calls[0] and "-verify_return_error" in calls[0]
    assert ("-quic" if proto == "h3" else "-tls1_3") in calls[0]
    assert ("--http3-only" if proto == "h3" else "--http2") in calls[1]
    for broken in (b"200 1.1 0 1", b"200 3 42 1", b"200 2 0 0", b"401 3 0 1"):
        reply[0] = broken
        with pytest.raises(ValueError):
            lab.probe(proto, 4433, Path("ca"))
    reply[0] = b"200 " + proto[-1:].encode() + b" 0 1"
    negotiated.append(b"ALPN protocol: http/1.1")
    with pytest.raises(ValueError):
        lab.probe(proto, 4433, Path("ca"))


def epoch(lab, index, version):
    ok = {"error": None, "http_version": version, "status": 200}
    streams = [{**ok, "start_ms": 0, "session_index": i, "finish_ms": 1260,
                "payload_verified": True, "sha256": lab.STREAM_DIGEST, "event_count": 48,
                "event_arrival_ms": [50 + 25 * j for j in range(48)]} for i in range(4)]
    upload = {**ok, "session_index": index % 4, "start_ms": 51, "response_complete_ms": 711,
              "bytes": 1048576, "sha256": lab.mixed.UPLOAD_DIGEST, "digest_verified": True,
              "curl": {"new_connections": 0, "upload_ready_ms": [1 + 40 * i for i in range(16)],
                       "upload_drained_ms": [2 + 40 * i for i in range(16)]},
              "chunk_send_ms": [52 + 40 * i for i in range(16)]}
    rows = []
    for i in range(64):
        scheduled = 53 + i * 12.5
        rows.append({**ok, "request_index": i, "session_index": i % 4, "scheduled_ms": scheduled,
                     "enqueued_ms": scheduled + 2, "issued_ms": scheduled + 5, "queue_ms": 3,
                     "scheduler_delay_ms": 2, "complete_ms": scheduled + 60, "latency_ms": 60,
                     "curl": {"new_connections": 0}})
    return {"valid": True, "epoch_index": index, "streams": streams, "upload": upload, "short_requests": rows,
            "overlap": lab.mixed._overlap(streams, upload, rows)}


def test_proof_checks_raw_times_order_and_cohort_even_with_a_good_summary(lab):
    version = "HTTP/3"
    lab.validate_epoch(epoch(lab, 7, version), 7, version)
    for break_it in (
        lambda e: e["streams"][0].update(sha256="wrong"),
        lambda e: e["streams"][0].update(event_count=47),
        lambda e: e["streams"][0].update(http_version="HTTP/2"),
        lambda e: e["upload"].update(session_index=2),
        lambda e: e["upload"].update(response_complete_ms=70),
        lambda e: e["upload"].update(sha256="wrong"),
        lambda e: e["upload"].update(start_ms=49),
        lambda e: e["upload"]["curl"]["upload_drained_ms"].pop(),
        lambda e: e["upload"]["curl"].update(new_connections=1),
        lambda e: e["short_requests"][0].update(complete_ms=253, latency_ms=200),
        lambda e: e["short_requests"][0].update(latency_ms=55),
        lambda e: e["short_requests"][0].update(session_index=2),
        lambda e: e["short_requests"][0].update(issued_ms=45),
        lambda e: e["short_requests"][8].update(scheduled_ms=100),
        lambda e: e["short_requests"][-1].update(error="timeout"),
        lambda e: e["short_requests"].pop(),
    ):
        result = epoch(lab, 7, version)
        break_it(result)
        with pytest.raises(ValueError):
            lab.validate_epoch(result, 7, version)


@pytest.mark.parametrize("arm", ["go_h3", "caddy_h3"])
def test_corrected_historical_driver_records_still_validate(lab, arm):
    directory = SCRIPTS.parent / "benchmarks/results/2026-12-23-http3-mixed-upload-retry/matched-retry"
    with gzip.open(directory / f"primary-{arm}-20261222-incremental.json.gz", "rt") as stream:
        frozen = json.load(stream)["lab"]["workload"]["client_receipt"]["primary"]
    assert len(frozen["epochs"]) == 8
    for index, record in enumerate(frozen["epochs"]):
        lab.validate_epoch(record, index, "HTTP/3")


def test_clocks_require_owned_unique_live_processes(lab, monkeypatch):
    monkeypatch.setattr(lab.os, "getpid", lambda: 4)
    parents = {501: (2, 1), 502: (501, 2), 503: (501, 3)}
    monkeypatch.setattr(lab, "_owner", parents.__getitem__)
    pids = {**PIDS, "app": 503}
    assert lab.owners("go_h3", pids) == parents
    for broken in ({**pids, "app": 502}, {**pids, "engine": 1}, {**pids, "client": 504}):
        with pytest.raises(ValueError):
            lab.owners("go_h3", broken)
    parents[502] = (2, 2)
    assert lab.owners("caddy_h3", pids) == parents
    with pytest.raises(ValueError):
        lab.owners("go_h3", pids)
    parents[503] = (2, 3)
    with pytest.raises(ValueError):
        lab.owners("nginx_h2", pids)


def test_libc_clock_requires_success_and_fine_process_resolution(lab, monkeypatch):
    def getclock(pid, output):
        assert pid == 501
        output._obj.value = -4014
        return 0

    libc = SimpleNamespace(clock_getcpuclockid=getclock)
    monkeypatch.setattr(lab.ctypes, "CDLL", lambda _: libc)
    monkeypatch.setattr(lab.time, "clock_getres", lambda key: 1e-9, raising=False)
    assert lab._clock(501) == (-4014, 1)
    libc.clock_getcpuclockid = lambda *_: 3
    with pytest.raises(ValueError):
        lab._clock(501)
    libc.clock_getcpuclockid = getclock
    monkeypatch.setattr(lab.time, "clock_getres", lambda key: 0.01)
    with pytest.raises(ValueError):
        lab._clock(501)


@pytest.fixture
def synthetic(lab, monkeypatch):
    from contextlib import asynccontextmanager

    state = SimpleNamespace(pools=[], releases=[], epochs=[], corrupt=False, duplicate=False, reconnect=False,
                            invalid_pid=False, cleanup_failed=False, reset=False, stopped=False)

    @asynccontextmanager
    async def client(proto, port, ca):
        transport = SimpleNamespace(new_connections=1, cancelled=0)
        state.pools.append(transport)
        yield SimpleNamespace(_transport=transport)

    class Suite:
        def __init__(self, client, port, args, version):
            self.version, self.app_headers = version, {}
            self.count = 0

        async def setup_approval(self):
            return {"unapproved_status": 409, "approved_status": 204}

        async def open_session(self):
            self.count += 1
            identity = 1 if state.duplicate else self.count
            return {"session_id": f"private-session-{identity}", "launch_id": "private-launch"}, 3

        async def child_pid(self, session):
            return 502 if state.invalid_pid else 503

        async def release_sessions(self, sessions, pid):
            state.releases.append((len(sessions), pid))
            if state.cleanup_failed:
                raise RuntimeError("private-token")
            return {"closed_sessions": len(sessions), "launch_state": "stopped", "active_launches": 0,
                    "child_exited": True, "idle_cleanup_ms": 500}

    async def generate(pools, headers, sessions, index, elapsed, upload_client, trace):
        assert upload_client is None and len(pools) == len(sessions) == 4 and trace
        if state.stopped and index == 2:
            raise TimeoutError("private-token")
        record = epoch(lab, index, state.version)
        state.epochs.append(index)
        if state.corrupt and index == 1:
            record["short_requests"][-1].update(error="timeout")
            record["valid"] = False
        if state.reconnect and index == 3:
            pools[0]._transport.new_connections += 1
        return record

    monkeypatch.setattr(lab, "_client", client)
    monkeypatch.setattr(lab.os, "getpid", lambda: 4)
    monkeypatch.setattr(lab, "runtime", lambda: {"nghttp3": "1.15.0"})
    monkeypatch.setattr(lab, "probe", lambda proto, *_: {"alpn": proto})
    monkeypatch.setattr(lab.managed, "ManagedBenchmark", Suite)
    monkeypatch.setattr(lab.mixed, "_epoch", generate)
    monkeypatch.setattr(lab, "_owner", lambda pid: (2 if pid == 501 else 501, pid + int(state.reset and bool(state.epochs))))
    monkeypatch.setattr(lab, "_clock", lambda pid: (pid, 1))
    monkeypatch.setattr(lab.time, "clock_gettime_ns", lambda pid: pid * (1 + len(state.epochs)), raising=False)
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["nginx_h2", "go_h3", "caddy_h3"])
async def test_complete_diagnostic_has_all_samples_and_no_private_values(lab, synthetic, arm):
    synthetic.version = "HTTP/2" if arm == "nginx_h2" else "HTTP/3"
    report = await lab.measure(arm, 4433, Path("ca"), PIDS)
    assert report["status"] == "PASS" and report["release"] == "BLOCKED" and report["go_default"] is False
    assert report["primary"]["successful_short_requests"] == 512 and report["p95_ms"] == 60
    assert report["primary_connections"]["before"] == report["primary_connections"]["after"] == [1] * 4
    assert report["cpu"]["total_ns"] == 8 * (501 + 502 + 503)
    assert report["cpu"]["delta_ns"] == {"engine": 501 * 8, "edge": 502 * 8, "app": 503 * 8}
    assert synthetic.epochs == list(range(8)) and len(synthetic.pools) == 5
    assert synthetic.releases == [(4, 503)]
    assert "private-" not in json.dumps(report, allow_nan=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["corrupt", "duplicate", "reconnect", "invalid_pid", "cleanup_failed", "reset", "stopped"])
async def test_measurement_failures_remain_visible_and_release_sessions(lab, synthetic, fault):
    synthetic.version = "HTTP/3"
    setattr(synthetic, fault, True)
    report = await lab.measure("go_h3", 4433, Path("ca"), PIDS)
    assert report["status"] != "PASS" and len(synthetic.releases) == 1
    assert "private-" not in json.dumps(report, allow_nan=False)
    if fault in {"corrupt", "cleanup_failed", "reset"}:
        assert len(report["primary"]["epochs"]) == 8
    if fault == "corrupt":
        assert report["primary"]["epochs"][1]["short_requests"][-1]["error"] == "timeout"
    if fault == "stopped":
        assert len(report["primary"]["epochs"]) == 2
    if fault == "cleanup_failed":
        assert report["stage"] == "cleanup" and report["cleanup"]["verified"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("counter", ["backwards", "zero", "not_available"])
async def test_cpu_failure_does_not_certify_the_batch(lab, synthetic, monkeypatch, counter):
    synthetic.version = "HTTP/3"

    def read(pid):
        if counter == "not_available":
            raise OSError("private-token")
        if counter == "zero" and pid == 502:
            return 100
        return 1 if len(synthetic.epochs) == 4 else pid * (1 + len(synthetic.epochs))

    monkeypatch.setattr(lab.time, "clock_gettime_ns", read)
    receipt = await lab.measure("caddy_h3", 4433, Path("ca"), PIDS)
    assert receipt["status"] == "BLOCKED"
    assert receipt["cleanup"]["verified"] and receipt["p95_ms"] is None
    assert "private-" not in json.dumps(receipt)


@pytest.mark.asyncio
async def test_no_other_treatments_or_hosts(lab, synthetic):
    for arm, port, percent in (("nginx_h1", 4433, .5), ("go_h3", 80, .5), ("go_h3", 4433, .1)):
        observation = await lab.measure(arm, port, Path("ca"), PIDS, loss_percent=percent)
        assert observation["status"] == "BLOCKED"
    observation = await lab.measure("go_h3", 4433, Path("ca"), {"engine": 501, "edge": 501})
    assert observation["status"] == "BLOCKED"
    assert not synthetic.pools
