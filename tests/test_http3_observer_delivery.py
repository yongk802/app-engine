"""Synthetic fixtures only. No guest, reference data or host tools."""
import json
from pathlib import Path

import pytest

EDGE, CLIENT = "e"*64, "a"*64


@pytest.fixture
def pilot(monkeypatch):
    # Another fixture may have imported the accounting module and then
    # restored sys.path. Resolve the lab modules independently of that cache.
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    lab = scripts / "http3-buffer-lab"
    for path in (scripts, lab, lab / "isolated"):
        monkeypatch.syspath_prepend(str(path))
    import http3_observer_delivery as pilot

    return pilot


def put(path, value):
    path.write_text(json.dumps(value))


@pytest.fixture
def guest(pilot, tmp_path, monkeypatch):
    base = {"vcpus": 4, "root": "c"*64, "profile": "private", **pilot.diag.PRIOR.PINNED}
    declared = {"LAB_REVISION": pilot.REVISION, "LAB_IMAGE": "pinned", "LAB_GO_VERSION": "go version go1.27.2 darwin/arm64"}
    env = {"declared_vm": declared, "logical_cpus_in_affinity": 4}
    trusted = {"workload": {"sample_s": 5, "warmup_s": 300, "measure_s": 1800, "sse_per_lane": 8},
               "environment": env, "isolation": base, "fixture_sha256": "fixture", "gateway": {}, "certificate": {}}
    monkeypatch.setattr(pilot.diag.POLICY, "reference", lambda _: trusted)
    monkeypatch.setattr(pilot.diag.qualification, "check_helpers", lambda _: None)
    selection = {"variant": "both", "reader": "fixed"}
    phases = {name: {"start_ns": 2*i+1, "end_ns": 2*i+2} for i, name in enumerate(sorted(pilot.PHASES))}
    put(tmp_path/"isolation.json", {**base, "vcpus": 5, "instrument_cost": selection})
    put(tmp_path/"guest.json", {"status": 0})
    put(tmp_path/"queue-build.json", {
        k: {**pilot.queue_build.expected(pilot.REVISION), "version": "go1.27.2", "sha256": digest}
        for k, digest in (("edge", EDGE), ("resource-client", CLIENT))})
    return {"instrument_cost": {**selection, "engine": {"version": 1, "variant": "both", "stream": True, "tls": True}},
            "environment": {**env, "logical_cpus_in_affinity": 5}, "status": "collected", "profile": "go-h3-h2-lab",
            "edge_sha256": EDGE, "client_sha256": CLIENT, "fixture_sha256": "fixture", "mcp_gateway_preflight": {},
            "certificate": {}, "workload": dict(trusted["workload"], measure_s=1200), "queue_changes": {"fast": True},
            "provider_phase_windows": phases,
            "queue_survey": {"profile": "periodic", "step_ns": pilot.diag.trace.PERIOD}}


def test_externally_pinned_selection_and_schedule(pilot, guest, tmp_path):
    def verify(data, variant="both", edge=EDGE):
        return pilot.identity(tmp_path, data, variant, edge, CLIENT)

    assert verify(guest) == "long"
    short = dict(guest["workload"], warmup_s=2, measure_s=20, sample_s=0.5)
    assert verify(dict(guest, workload=short)) == "short"
    with pytest.raises(ValueError):
        verify(guest, "control")
    with pytest.raises(ValueError):
        verify(guest, edge="f"*64)
    wrong = dict(guest["instrument_cost"], engine=dict(guest["instrument_cost"]["engine"], tls=1))
    malformed = dict(guest["provider_phase_windows"], sustained={"start_ns": 1, "end_ns": 3, "client_exit": 1})
    for extra in ({"instrument_cost": wrong}, {"upload_diagnostic": "fixed"}, {"edge_sha256": CLIENT},
                  {"provider_phase_windows": malformed}, {"provider_phase_windows": {"../outside": {}}},
                  {"workload": dict(short, sample_s=5)}, {"workload": dict(short, sse_per_lane=1)}):
        with pytest.raises(ValueError):
            verify(guest | extra)
    put(tmp_path/"isolation.json", {"instrument_cost": {"variant": "both", "reader": "fixed"}})
    with pytest.raises(ValueError):
        verify(guest)


def test_actual_masks_include_warmup_and_startup(pilot):
    conf = {"placement": "private", "engine": [3], "edge": [1], "other": [0], "app": [2], "client": [4],
            "client_start_masks": dict.fromkeys(pilot.PHASES, [16])}
    run = {"dispatch": conf, "provider_phase_windows": dict.fromkeys(pilot.PHASES)}
    masks = {name: [val] for name, val in pilot.MASKS.items()}
    rows = [[i*pilot.NS, 0, 0, 0, 0, 0, masks.copy()] for i in range(10)]
    assert pilot.placement(run, rows, pilot.NS, 10*pilot.NS)["passed"]
    assert not pilot.placement(run, rows[:3]+rows[6:], pilot.NS, 10*pilot.NS)["passed"]
    rows[0][6]["client"] = [16, 1]
    assert not pilot.placement(run, rows, pilot.NS, 10*pilot.NS)["passed"]
    conf["client_start_masks"]["pressure-duplex"] = []
    assert not pilot.placement(run, rows[1:], pilot.NS, 10*pilot.NS)["passed"]


@pytest.mark.parametrize("count", [4, 199, 200, 240])
def test_delivery_uses_both_denominators_and_threshold(pilot, count):
    success = {"op": "upload", "lane": "h3", "protocol": 3, "alpn": "h3", "group": "X25519MLKEM768",
               "status": 200, "outcome": "ok", "start_s": 2.1, "end_s": 2.2}
    events = [success]*count
    groups = {"h3/upload": {"outcomes_by_due": {"ok": count}, "outcomes_by_start": {"ok": count}}}
    data = pilot.delivery(events, groups, 2, 22)["h3"]["upload"]
    assert data["verified_payload_bytes"] == count*1048576
    assert data["latency_ms"]["p95"] == (100 if count >= 200 else None)
    groups["h3/upload"]["outcomes_by_start"] = {"ok": count-1}
    with pytest.raises(ValueError):
        pilot.delivery(events, groups, 2, 22)


@pytest.mark.parametrize("start,duration,sample", [(2, 20, 0.5), (300, 1200, 5)])
def test_cost_denominators_and_counter_reset(pilot, start, duration, sample):
    ns = pilot.NS
    rows = [{"elapsed_s": start+i*sample, "roles": {role: [{"cpu_ticks": int(i*sample*20), "rss_bytes": 10}]
                                                    for role in pilot.p.joint.COMPONENTS}}
            for i in range(int(duration/sample))]
    pulses = [{"monotonic_s": i+100, "usage_us": i*10**6, "vm_total_ticks": i*100,
               "vm_idle_ticks": i*15, "oom_kills": 0} for i in range(start+1, start+duration, 2)]
    loops = [[(100+start+i)*ns, 20_000_000 if i in (-1, 0, 1, duration) else 0, (i+1)*100_000_000]
             for i in range(-1, duration+2)]
    work = {"warmup_s": start, "measure_s": duration, "sample_s": sample}

    def cost():
        return pilot.cost(rows, pulses, loops, [], 100*ns, 100*ns, work, 100)

    report = cost()
    assert report["engine_cpu_cores"] == 0.2 and report["server_cpu_cores"] == 0.8
    assert report["guest_window_s"] == duration-2 and report["server_window_s"] == duration-sample
    assert report["late_engine_callbacks"] == 2
    assert report["engine_thread_cores"] == 0.1
    rows[20]["roles"]["engine"][0]["cpu_ticks"] -= 40*sample  # reset hidden by the aggregate
    with pytest.raises(ValueError):
        cost()


def test_only_observed_local_short_losses_are_separate(pilot):
    row = {"op": "short", "outcome": "schedule_miss"}
    checks = {"completed_with_verified_tls": False, "queue_drained": True}
    assert pilot.status(checks, [row]) == "SHORT_MISSES"
    for event in (dict(row, op="upload"), dict(row, outcome="short_integrity")):
        assert pilot.status(checks, [event]) == "FAIL"
    assert pilot.status(dict(checks, queue_drained=False), [row]) == "FAIL"
    assert pilot.status(dict(checks, completed_with_verified_tls=True), [{"outcome": "ok"}]) == "OBSERVED"


def test_cli_redacts_malformed_input(pilot, tmp_path, capsys):
    (tmp_path/"run.json").write_text("invalid-private-hostname")
    assert pilot.main([str(tmp_path), "--variant", "tls", "--edge-sha256", EDGE, "--client-sha256", CLIENT]) != 0
    captured = capsys.readouterr()
    assert "invalid-private-hostname" not in captured.out+captured.err and str(tmp_path) not in captured.out+captured.err
    result = json.loads(captured.out)
    assert result["status"] == "FAIL" and result["release"] == "BLOCKED" and result["managed_p04"] == "INELIGIBLE"


def test_frozen_helpers_and_schedule_survive_arbitrary_guest_name(pilot, tmp_path):
    assert pilot.diag.POLICY.locked_inputs() == pilot.diag.POLICY.FROZEN
    path = tmp_path/"control"
    guest = pilot.diag.qualification._Capture(path, fixed=True, full=False)
    assert guest.name == "fixed-smoke" and guest/"run.json" == path/"run.json"
    events = []
    for lane in ("h2", "h3"):
        for op, step in pilot.STEP.items():
            for d in range(step, 22*pilot.NS+1, step):
                events.append({"lane": lane, "op": op, "outcome": "schedule_miss",
                               "start_s": d/pilot.NS, "end_s": (d+step)/pilot.NS,
                               "dispatch_ns": {"due": pilot.NS+d, "wake": pilot.NS+d+step}})
    assert pilot.schedule_origin(events, 22) == pilot.NS
    with pytest.raises(ValueError):
        pilot.schedule_origin(events[:-1], 22)


def test_negotiation_and_stream_integrity_are_independent_of_counts(pilot):
    counts = {op: {"completed_ok": 1} for op in ("sse", "short", "upload")}
    counts["sse"]["observed_sse"] = {"peak": 8}
    lanes = dict.fromkeys(("h2", "h3"), counts)
    ok = {"op": "sse", "outcome": "ok", "status": 200, "protocol": 3, "alpn": "h3", "group": "X25519MLKEM768",
          "lane": "h3", "start_s": 2, "first_event_s": 2.1, "end_s": 3.1}
    assert pilot.integrity([ok], lanes)
    for bad in ({"alpn": "h2"}, {"first_event_s": 4}, {"group": "X25519"}, {"status": 503}):
        assert not pilot.integrity([ok | bad], lanes)


@pytest.mark.parametrize("long", [False, True])
def test_legacy_mismatches_remain_visible_and_cleanup_blocks_results(pilot, long):
    expected = pilot.LAYOUT | ({"duration", pilot.diag.DURATION_GATE} if long else set())
    replay = {"checks": {**dict.fromkeys(expected, False), "service_and_lease_cleanup": False},
              "failed_checks": [*expected, "service_and_lease_cleanup"]}
    checks = pilot.diagnostic_checks(replay, "long" if long else "short")
    assert checks == {"service_and_lease_cleanup": False}
    assert expected <= replay["checks"].keys()
    assert pilot.status(checks, [{"outcome": "ok"}]) == "FAIL"
    replay["failed_checks"].remove("private_guest")
    with pytest.raises(ValueError):
        pilot.diagnostic_checks(replay, "long" if long else "short")
