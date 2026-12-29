"""Cross-check the archived P04 discovery runs without importing the replayer."""

import gzip
import hashlib
import json
import math
from collections import Counter
from itertools import pairwise
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]/"benchmarks/results/2026-12-29-http3-mcp-p04"
REVISION = "a6dccd0ffe125b98d955fb5dcb643a4584b2adea"
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
NS = 10**9
GATEWAY = {"public_mcp:nginx", "public_mcp:client", "mcp_backhaul:nginx", "mcp_backhaul:engine"}
MANAGED = {"managed_app:app", "managed_app:engine", "browser_backhaul:engine", "browser_backhaul:edge",
           "public_tcp:edge", "public_tcp:client", "public_udp:edge"}


def records(folder, prefix):
    with gzip.open(folder/(prefix+".jsonl.gz"), "rt") as stream:
        for line in stream:
            yield json.loads(line)


def overlap(folder, run):
    # Index by the scheduled second, independent of the replay's interval search.
    receipt = run["mcp_discovery"]
    start = run["workload"]["warmup_s"]
    duration = run["workload"]["measure_s"]
    origin = receipt["origin_ns"]
    base = run["queue_survey"]["origin_ns"] + start*NS
    calls = [set() for _ in range((duration+299)//300)]
    hits = [Counter() for _ in calls]
    changes = Counter()
    socket_counts = []
    tls = 2*run["queue_changes"]["gauges"].index("mcp_tls_total")
    for scan in records(folder, "queue-survey"):
        if "skip" in scan or scan["raced"] or not scan["last"]:
            continue
        a, _, _, b = scan["time_ns"]
        if not base <= a < b <= base+duration*NS:
            continue
        i = (a-origin)//NS
        if not start <= i < start+duration:
            continue
        j = (a-base)//(300*NS)
        _, _, launch, received, result, _ = receipt["rows"][i]
        if result != "ok" or not launch <= a < b <= min(received, base+(j+1)*300*NS):
            continue
        if not all(k in scan["kernel"] and scan["kernel"][k][0] for k in GATEWAY | MANAGED):
            continue
        if any(not {2, 3}.issubset(s[0] for s in scan[side]["slots"]) for side in ("first", "last")):
            continue
        calls[j].add(i)
        hits[j]["complete_in_call"] += 1
        unchanged = scan["first"] == scan["last"]
        assert scan["same"] is unchanged
        hits[j]["stable_in_call"] += unchanged
        queued = any(scan["kernel"][k][1] + scan["kernel"][k][3] for k in GATEWAY)
        hits[j]["backlogged_in_call"] += queued
        hits[j]["stable_backlog"] += unchanged and queued
        pending = scan["first"]["levels"][tls] and any(sum(s[1:5]) for s in scan["first"]["slots"])
        hits[j]["stable_adapter_mcp_tls_backlog"] += bool(unchanged and queued and pending)
        if queued:
            before, after = (scan[key]["levels"][tls] for key in ("first", "last"))
            changes[bool(before), bool(after)] += 1
            if before or after:
                assert scan["first"]["versions"][4] < scan["last"]["versions"][4]
                assert all(any(sum(s[1:5]) for s in scan[key]["slots"]) for key in ("first", "last"))
        for endpoint in GATEWAY:
            if value := scan["kernel"][endpoint][8]:
                socket_counts.append((i, endpoint, value))
    fields = ("complete_in_call", "stable_in_call", "backlogged_in_call", "stable_backlog",
              "stable_adapter_mcp_tls_backlog")
    return [len(group) for group in calls], {k: [c[k] for c in hits] for k in fields}, changes, socket_counts


def test_short_discovery_has_measured_gateway_traffic_separate_from_initialization():
    folder = ROOT/"concurrent/fixed-smoke"
    run = json.loads((folder/"run.json").read_bytes())
    probe = run["mcp_discovery"]
    assert len(probe["rows"]) == sum(probe["gateway"].values()) == 22
    assert Counter(row[4] for row in probe["rows"]) == {"ok": 22}
    observed, hits, _, _ = overlap(folder, run)
    assert observed == hits["complete_in_call"] == [5]
    assert hits["backlogged_in_call"] == [4] and hits["stable_in_call"] == [0]
    assert "mcp_discovery" not in json.loads((ROOT/"control/fixed-smoke/run.json").read_bytes())


def test_control_missed_one_shared_schedule_before_either_send():
    folder = ROOT/"control/fixed"
    failed = [r for r in records(folder, "sustained") if r["outcome"] != "ok"]
    assert len(failed) == 2 and {r["lane"] for r in failed} == {"h2", "h3"}
    assert all((r["op"], r["outcome"], r["start_s"]) == ("short", "schedule_miss", 1690.7) for r in failed)
    clocks = [r["dispatch_ns"] for r in failed]
    assert all(set(r) == {"due", "wake"} for r in clocks)
    due, = {r["due"] for r in clocks}
    assert sorted(r["wake"]-due for r in clocks) == [109518369, 109731452]

    # Bracket the host timer using both independent clock exchanges. Use
    # the outer range here, without fitting the two observed midpoints.
    exchanges = json.loads((folder/"run.json").read_bytes())["dispatch"]
    bounds = []
    for stage in ("clock_start", "clock_stop"):
        samples = exchanges[stage]
        bounds.extend([max(a-h for a, h, b in samples), min(b-h for a, h, b in samples)])
    for source in ("host", "vm", "loop"):
        lo, hi = (min(bounds), max(bounds)) if source == "host" else (0, 0)
        prior, wake = max(pairwise(records(folder, "dispatch-"+source)), key=lambda pair: pair[1][1])
        assert prior[0]+hi < wake[0]-wake[1]+hi < due
        assert 108_000_000 < wake[0]+lo-due <= wake[0]+hi-due < 111_000_000
        assert 120_000_000 < wake[1] < 124_000_000
        if source == "loop":
            assert wake[0]-prior[0] == 138813459
            assert wake[2]-prior[2] == 98667


@pytest.fixture(scope="module")
def report():
    return json.loads(ROOT.with_suffix(".json").read_bytes())


def test_preserved_comparison_includes_unsuccessful_short_attempt(report):
    assert report["measured_revision"] == REVISION
    assert report["preflight_only"] is False and all(report["matched"].values())
    assert report["release"] == "BLOCKED" and report["go_enabled_by_default"] is False
    assert report["other_checks"] == report["experiment"] == "FAIL"
    assert report["fixed_periodic"] == report["mcp_checks"] == "PASS"
    assert report["original_periodic"] == "FAIL"
    assert report["failed_checks_by_guest"]["control/fixed-smoke-2"] == ["event_coverage"]
    assert report["order"][:3] == ["control/fixed-smoke", "control/fixed-smoke-2", "concurrent/fixed-smoke"]
    assert {"control/fixed", "concurrent/fixed"} <= set(report["order"])
    assert report["order"][3:] == ["control/fixed", "control/fixed-2", "concurrent/fixed"]
    assert {str(p.relative_to(ROOT)) for p in ROOT.glob("*/*")} == set(report["order"])
    end = 0
    for name in report["order"]:
        trial = report["trials"][name]
        assert end < trial["interval"]["start_ns"] < trial["interval"]["end_ns"]
        end = trial["interval"]["end_ns"]
        folder = ROOT/name
        files = trial["raw_file_sha256"]
        assert len(files) == 45 and files.keys() == {p.name for p in folder.iterdir()}
        for filename, digest in files.items():
            p = folder/filename
            assert p.is_file() and not p.is_symlink() and hashlib.sha256(p.read_bytes()).hexdigest() == digest
        raw = json.loads((folder/"run.json").read_bytes())
        assert raw["environment"]["declared_vm"]["LAB_REVISION"] == REVISION
        assert set(raw["certificate"]) == {"leaf", "trust", "hostname_sha256"}
        assert raw["source_run_sha256"] == trial["source_run_sha256"]
        assert raw["processes_remaining_after_stop"] == trial["release"]["active_launches"] == 0
        assert trial["release"]["child_exited"] and trial["release"]["lease_after_release_status"] == [404, 404]
        gauges = raw["queue_changes"]["final"]["gauges"]
        assert len(gauges) == 44 and all(g[0] == g[1] == 0 and g[3] == g[4] for g in gauges)
        assert math.gcd(*(p["rss_bytes"] for s in records(folder, "sustained-resources")
                          for group in s["roles"].values() for p in group)) == 4096
        assert ("mcp_discovery" in raw) is name.startswith("concurrent/")
        accepts = 7 + len(raw.get("mcp_discovery", {}).get("rows", []))
        assert raw["tcp_nodelay"]["engine"]["mcp_server"] == [accepts, accepts]


def test_all_primary_discovery_slots_and_overlap_are_accounted_for(report):
    name = "concurrent/fixed"
    trial = report["trials"][name]
    run = json.loads((ROOT/name/"run.json").read_bytes())
    receipt = run["mcp_discovery"]
    assert set(receipt) == {"versions", "origin_ns", "rows", "closed", "gateway"}
    assert receipt["closed"] and tuple(receipt["versions"]) == VERSIONS
    assert len(receipt["rows"]) == 2100
    measured = trial["mcp"]["measured"]
    delays, successes = [], Counter()
    for i, (index, version, launch, received, outcome, size) in enumerate(receipt["rows"]):
        target = receipt["origin_ns"] + i*NS + NS//4
        assert i == index and i % 3 == version and launch >= target
        if outcome == "ok":
            assert launch <= received <= target+750_000_000 and 0 < size <= 256*1024
            if i >= 300:
                successes[VERSIONS[version]] += 1
                delays.append(received-launch)
    assert measured["successes"] == successes
    assert measured["latency_ms"]["p95"] == round(sorted(delays)[math.ceil(.95*len(delays))-1]/1e6, 3)
    assert successes == dict.fromkeys(VERSIONS, 600)
    assert receipt["gateway"] == {"TLSv1.3 TLS_AES_256_GCM_SHA384 0x11ec HTTP/1.1 200": 2100}
    calls, hits, changes, socket_counts = overlap(ROOT/name, run)
    assert all(trial["mcp"]["sockets"][k] == v for k, v in hits.items())
    assert bool(min(calls)) is trial["mcp"]["checks"]["overlap"]
    assert calls == [75, 65, 67, 61, 71, 63]
    assert changes == {(True, False): 27, (False, True): 22, (False, False): 110}
    assert sum(hits["stable_backlog"]) == 7 and not any(hits["stable_adapter_mcp_tls_backlog"])
    assert socket_counts == [(1124, "mcp_backhaul:engine", 1)]
    assert receipt["rows"][1124][4] == "ok"
    stack = trial["periodic"]["measurement"]["stack_delta"]
    assert all(stack[k] == 0 for k in ("TCPBacklogDrop", "TCPRcvQDrop", "TCPZeroWindowDrop",
                                      "InErrors", "RcvbufErrors", "SndbufErrors"))
