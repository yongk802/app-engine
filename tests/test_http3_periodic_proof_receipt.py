"""Independent arithmetic from the published numbers, without the replay modules."""
import gzip
import hashlib
import json
from bisect import bisect_left
from itertools import pairwise
from pathlib import Path
from statistics import median

import pytest

ROOT = Path(__file__).resolve().parents[1]/"benchmarks/results/2026-12-29-http3-periodic-proof"
PRIVATE = {"managed_app:engine", "managed_app:app", "browser_backhaul:edge", "browser_backhaul:engine"}
ENDPOINTS = PRIVATE | {"public_tcp:edge", "public_tcp:client", "public_udp:edge"}
PROVIDERS = ("h2_receive_unread", "h2_data_handler", "stream_receive_unread",
             "stream_send_total", "browser_tls_total", "browser_selector_write_buffer")
NS = 10**9


def series(folder, name):
    with gzip.open(folder/(name+".jsonl.gz")) as stream:
        yield from map(json.loads, stream)


def intervals(folder, name):
    starts, ends = [], []
    for row in series(folder, name):
        left, *_, right = row["time_ns"]
        assert left < right and (not ends or ends[-1] < left)
        starts.append(left)
        ends.append(right)
    assert ends

    def intersects(first, last):
        pos = bisect_left(ends, first)
        return pos < len(starts) and starts[pos] <= last

    return intersects


def active(kernel, slots, provider):
    queues = [v for k, v in kernel.items() if k in PRIVATE]
    return (any(any(s[1:5]) for s in slots) and any(provider)
            and any(v[1] or v[2] for v in queues) and any(v[1] or v[3] for v in queues))


def legacy(folder):
    hits, pairs = [0]*6, [0]*6
    backlog = changed = 0
    for row in series(folder, "sustained-joint"):
        t = row["elapsed_s"]
        if not 300 <= t < 2100:
            continue
        a, b = row["first"], row["last"]
        stable = (all(a[k] == b[k] for k in ("tls", "quic", "engine"))
                  and all(a["adapter"][k] == b["adapter"][k] for k in ("versions", "slots", "unmatched")))
        assert stable == row["stable"]
        if any(v[1] or v[3] for k, v in row["kernel"].items() if k in PRIVATE):
            backlog += 1
            changed += int(not stable)
        gauges = a["tls"]["bytes"] | a["quic"]["bytes"] | a["engine"]["bytes"]
        levels = (gauges.get(name, [0])[0] for name in PROVIDERS)
        if stable and active(row["kernel"], a["adapter"]["slots"], levels):
            i = int(t//300)-1
            hits[i] += 1
            pairs[i] += int(not any(a["adapter"]["unmatched"]))
    return hits, pairs, backlog, changed


def fixed(folder, run):
    exact = intervals(folder, "queue-kernel")
    old = intervals(folder, "sustained-joint")
    offset = run["queue_survey"]["origin_ns"]
    warm, elapsed = (run["workload"][k] for k in ("warmup_s", "measure_s"))
    start = offset + warm*NS
    stop = start + elapsed*NS
    bins = (elapsed+299)//300
    hits = {k: {"witnesses": [0]*bins, "paired": [0]*bins} for k in ("raw", "outside_exact", "isolated")}
    active_bins, observed = [0]*bins, [0]*bins
    times = []
    columns = [2*run["queue_changes"]["gauges"].index(k) for k in PROVIDERS]
    for row in series(folder, "queue-survey"):
        if "skip" in row or row["last"] is None or row["raced"]:
            continue
        first, *_, last = row["time_ns"]
        if not start <= first < stop:
            continue
        times.append(first)
        i = (first-start)//(300*NS)
        observed[i] += 1
        left = row["first"]
        assert (left == row["last"]) == row["same"]
        if not row["same"] or not left["slots"]:
            continue
        active_bins[i] += 1
        network = row["kernel"]
        if not active(network, left["slots"], (left["levels"][j] for j in columns)):
            continue
        pair = int(left["unmatched"] == [0, 0])
        independent = (all(network.get(k, [0])[0] for k in ENDPOINTS) and not exact(first, last))
        isolated = independent and not old(first, last) and last < min(stop, start+(i+1)*300*NS)
        for key, eligible in (("raw", True), ("outside_exact", independent), ("isolated", isolated)):
            if eligible:
                hits[key]["witnesses"][i] += 1
                hits[key]["paired"][i] += pair
    covered = (times[0]-start <= NS and stop-times[-1] <= NS
               and 0 < max(b-a for a, b in pairwise(times)) <= 5*NS and min(active_bins) > 0)
    return dict(hits, observations=observed), active_bins, covered


@pytest.mark.parametrize("name,expected", [
    ("b1/fixed-smoke", (1, 0, 1, 0)),
    ("c/fixed-smoke", (4, 0, 4, 0)),
    ("c/fixed-smoke-2", (1, 1, 0, 0)),
    ("d/fixed-smoke", (1, 0, 1, 0)),
])
def test_preflight_recount(name, expected):
    folder = ROOT/name
    hits, _, _ = fixed(folder, json.loads((folder/"run.json").read_bytes()))
    assert tuple(hits[k][column][0] for k in ("raw", "isolated")
                 for column in ("witnesses", "paired")) == expected


def verify_memory(folder, report):
    groups = [[] for _ in range(6)]
    for row in series(folder, "sustained-resources"):
        i = int(row["elapsed_s"]//300)-1
        if 0 <= i < 6:
            roles = {k: sum(p["rss_bytes"] for p in entries) for k, entries in row["roles"].items()}
            assert set(roles) == {"app", "engine", "edge", "nginx"} and min(roles.values()) > 0
            groups[i].append(dict(roles, sum=sum(roles.values())))
    assert [len(g) for g in groups] == report["bin_samples"]
    assert sum(map(len, groups)) == report["observations"]
    for k in ("app", "engine", "edge", "nginx", "sum"):
        medians = [median(r[k] for r in group) for group in groups]
        stats = report["roles"][k]
        assert medians == stats["medians"]
        assert max(r[k] for group in groups for r in group) == stats["peak"]
        assert stats["limit"] == max(10*1024**2, medians[0]/20)
        assert medians[-1]-medians[0] == stats["growth"]
        assert (stats["growth"] <= stats["limit"]) == stats["passed"]


def verify_legacy(folder, trial):
    counts, pairs, backlog, changed = legacy(folder)
    diag = trial["legacy_diagnosis"]
    measured = trial["joint"]["sustained"]["measurement"]
    assert diag["private_backlog"] == backlog
    assert diag["stable_backlog"] == backlog - changed
    assert counts == measured["private_backlog_per_bin"]
    assert sum(pairs) == measured["fully_paired_samples"]
    assert (measured["valid"] and measured["covered"] and min(counts) > 0 and sum(pairs) > 0
            ) == trial["checks"]["joint_measurement"]


def verify_fixed(folder, trial, run):
    counts, active_bins, covered = fixed(folder, run)
    proof = trial["proof"]
    measured = trial["periodic"]["measurement"]
    assert all(counts[k] == proof["windows"][k] for k in counts)
    assert active_bins == measured["stable_active_per_bin"]
    assert measured["covered"] is covered
    assert measured["private_backlog_per_bin"] == counts["raw"]["witnesses"]
    assert measured["fully_paired_samples"] == sum(counts["raw"]["paired"])
    required = (measured["valid"] and covered and min(counts["raw"]["witnesses"]) > 0
                and sum(counts["raw"]["paired"]) > 0)
    assert required == proof["checks"]["original"]
    strict = counts["isolated"]
    assert (min(strict["witnesses"]) > 0 and sum(strict["paired"]) > 0) == proof["checks"]["isolated"]


def test_all_attempts_have_independent_receipts():
    report = json.loads(ROOT.with_suffix(".json").read_bytes())
    order = report["order"]
    assert len(set(order)) == len(order) == len(report["trials"])
    assert set(order) == {f.parent.relative_to(ROOT).as_posix() for f in ROOT.rglob("run.json")}
    assert all(report["matched"].values()) and report["release"] == "BLOCKED"
    assert not report["go_enabled_by_default"]
    assert report["original_periodic"] == report["all_preflight_attempts"] == "FAIL"
    assert report["fixed_original_criteria"] == report["fixed_independent"] == "PASS"
    assert report["sustained_common"] == report["fixed_with_workload"] == "PASS"
    sustained = [name for name in order if report["trials"][name]["role"] == "sustained"]
    assert sustained == ["a1/optimized", "b1/fixed", "b2/fixed", "a2/optimized", "c/fixed", "d/fixed"]
    failures = {k: v for k, v in report["failed_checks_by_guest"].items() if v}
    assert failures == {**{k: ["joint_measurement"] for k in sustained}, "c/fixed-smoke": ["event_coverage"]}
    hashes = {k: v["raw_file_sha256"] for k, v in report["trials"].items()}
    assert hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest() == report["archive_sha256"]
    assert sum(len(files) for files in hashes.values()) == 492
    for name in order:
        folder = ROOT/name
        trial = report["trials"][name]
        run = json.loads((folder/"run.json").read_bytes())
        digests = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir()}
        assert digests == trial["raw_file_sha256"]
        assert "hostname" not in run["certificate"]
        if trial["role"] != "sustained":
            continue
        verify_memory(folder, trial["memory"])
        verify_legacy(folder, trial)
        assert ("queue_survey" in run) == ("proof" in trial) == (name[0] != "a")
        if "proof" in trial:
            verify_fixed(folder, trial, run)
            assert all(trial["proof"]["checks"].values())
            assert not trial["periodic"]["failed_checks"] and not trial["periodic"]["whole_run"]["counterexamples"]
