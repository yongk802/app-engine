"""Recount simultaneous samples from the archived MCP traces without the replayer."""
import gzip
import hashlib
import json
from collections import Counter
from itertools import pairwise
from pathlib import Path
from statistics import median

import pytest


ROOT = Path(__file__).resolve().parents[1]/"benchmarks/results/2026-12-29-http3-mcp-queues"
NS = 10**9
LARGE = 147456


def events(path, kind):
    with gzip.open(path/f"mcp-{kind}.jsonl.gz", "rb") as source:
        rows = list(map(json.loads, source))
    seal = rows.pop()
    assert seal == [0, len(rows), rows[-1][1] if kind == "nginx" else 0, 0]
    assert all(row[0] == i for i, row in enumerate(rows, 1))
    return rows


def slot(run, left, right):
    # The schedule is anchored independently of the managed survey. A valid
    # call must end before the following one-second slot and measurement fence.
    schedule = run["mcp_discovery"]
    i = (left - schedule["origin_ns"])//NS
    start = run["workload"]["warmup_s"]
    if not start <= i < len(schedule["rows"]):
        return None
    n, v, launch, done, state, _ = schedule["rows"][i]
    assert n == i and v == i % 3
    if state != "ok" or left < launch or right > done:
        return None
    opened = run["queue_survey"]["origin_ns"]+start*NS
    j = (i-start)//300
    assert opened+j*300*NS <= launch <= left < right <= done <= opened+(j+1)*300*NS
    return i, j


def checked(a, b):
    if a != b or a[0] != 1:
        return False
    assert a[5] == a[3] <= a[4]
    return True


def front_counts(run, rows):
    windows = (run["workload"]["measure_s"]+299)//300
    hits = [0]*windows
    unique = [set() for _ in hits]
    by_phase = Counter()
    peak = None
    incoming, outgoing, files, requests = Counter(), Counter(), Counter(), {}
    for seq, request, phase, status, size, left, right, (mem, disk, offset), public, private in rows:
        match = slot(run, left, right)
        if match is None or phase == 4:
            continue
        i, j = match
        assert requests.setdefault(i, request) == request
        if phase == 1:
            assert status == 0
            # Only earlier chunks may already appear in the body file.
            assert files[i] <= offset <= incoming[i]
            files[i] = offset
            incoming[i] += mem+disk
            assert incoming[i] + public[1][1] <= size
        elif phase == 2:
            assert status == 200 and private and incoming[i] == size
            assert offset == (size if size == LARGE else 0)
        else:
            assert status == 200 and phase == 3
            outgoing[i] += mem+disk
        before, (staged, plaintext, *_), after = private if phase == 2 else public
        if not (mem and (staged+plaintext) and checked(before, after) and sum(before[2:4])):
            continue
        hits[j] += 1
        unique[j].add(i)
        by_phase[phase] += 1
        if phase == 1 and plaintext and before[2]:
            total = mem+plaintext+before[2]
            if not peak or total > peak["bytes"]:
                peak = dict(bytes=total, nginx=mem, openssl_ready=plaintext, unread=before[2],
                            slot=i, sample=seq, duration_ns=right-left)
    assert len(set(requests.values())) == len(requests) == run["workload"]["measure_s"]
    for i in requests:
        padded = run["mcp_queue_profile"]["padded"] and i % 4 == 0
        assert incoming[i] == (LARGE if padded else 57+len(str(i+1)))
        assert outgoing[i] == run["mcp_discovery"]["rows"][i][5]
    return dict(events=len(rows), overlaps=hits, distinct_calls=list(map(len, unique)),
                max_simultaneous_ingress=peak, overlap_by_phase={
                    ("input", "upstream_header", "output")[i-1]: n for i, n in by_phase.items()})


def private_counts(run, rows):
    changes = run["queue_changes"]
    gauge = changes["final"]["gauges"][changes["gauges"].index("mcp_tls_total")]
    levels = [0] + [r[3][4] for r in rows]
    assert gauge[:3] == [0, 0, len(rows)] and levels[-1] == 0 and max(levels) == gauge[6]
    assert sum(abs(a-b) for a, b in pairwise(levels)) == 2*gauge[3] == 2*gauge[4]
    windows = (run["workload"]["measure_s"]+299)//300
    hits, pairs, reads = [0]*windows, [0]*windows, [0]*windows
    unique, positive = [set() for _ in hits], set()
    for _, left, right, values, first, sockets, last in rows:
        assert sum(values[:4]) == values[4]
        match = slot(run, left, right)
        if match is None or len(sockets) != 3:
            continue
        i, j = match
        a, diag, b = sockets
        if not checked(a, b) or not diag or diag[0] != 1:
            continue
        assert diag == b[:6]
        reads[j] += 1
        if not values[4]:
            continue
        positive.add(i)
        if first is None or last != first or not all(first[2:5]) or not sum(diag[2:4]):
            continue
        hits[j] += 1
        unique[j].add(i)
        pairs[j] += first[5] == 0
    assert len(positive) == run["workload"]["measure_s"]
    return dict(events=len(rows), overlaps=hits, paired=pairs, exact_reads=reads, distinct_calls=list(map(len, unique)))


def recount(folder):
    run = json.loads((folder/"run.json").read_bytes())
    return {"nginx": front_counts(run, events(folder, "nginx")),
            "engine": private_counts(run, events(folder, "engine"))}


@pytest.mark.parametrize("arm", ("observed", "padded-observed"))
def test_recount_short_profiles(arm):
    observed = recount(ROOT/arm/"fixed-smoke")
    assert observed["nginx"]["overlaps"] == ([64] if arm == "padded-observed" else [0])
    assert observed["engine"]["paired"] == ([29] if arm == "padded-observed" else [0])


def verify_memory(folder, report):
    # Add roles at each instant before taking the median of the total.
    bins = [[] for _ in range(6)]
    with gzip.open(folder/"sustained-resources.jsonl.gz") as stream:
        for record in map(json.loads, stream):
            i = int(record["elapsed_s"]//300)-1
            if 0 <= i < 6:
                one = {k: sum(p["rss_bytes"] for p in v) for k, v in record["roles"].items()}
                assert one.keys() == {"engine", "app", "nginx", "edge"} and min(one.values()) > 0
                bins[i].append(one | {"sum": sum(one.values())})
    assert [len(b) for b in bins] == report["bin_samples"]
    assert report["observations"] == sum(map(len, bins))
    for role in ("edge", "engine", "app", "nginx", "sum"):
        values = [median(p[role] for p in group) for group in bins]
        measured = report["roles"][role]
        assert values == measured["medians"]
        assert max(p[role] for group in bins for p in group) == measured["peak"]
        assert values[-1]-values[0] == measured["growth"]
        assert measured["limit"] == max(10*1024**2, values[0]*0.05)
        assert measured["passed"] == (measured["growth"] <= measured["limit"])


def verify_legacy(folder, calls, report):
    private = {"managed_app:engine", "managed_app:app", "browser_backhaul:edge", "browser_backhaul:engine"}
    active = [(r[2], r[3]) for r in calls if r[4] != "missed"]
    current = hits = stable = changes = touching = 0
    with gzip.open(folder/"sustained-joint.jsonl.gz") as stream:
        for row in map(json.loads, stream):
            if not 300 <= row["elapsed_s"] < 2100:
                continue
            if not any(data[1]+data[3] for k, data in row["kernel"].items() if k in private):
                continue
            hits += 1
            left, right = row["first"], row["last"]
            stable += row["stable"]
            changes += left["engine"]["version"] != right["engine"]["version"]
            start, *_, finish = row["time_ns"]
            while current < len(active) and active[current][1] < start:
                current += 1
            touching += current < len(active) and active[current][0] <= finish
    evidence = report["diagnosis"]
    assert (hits, stable) == (evidence["private_backlog"], evidence["stable_backlog"])
    assert changes == evidence["changed_by_role"]["engine"]
    assert touching == report["concurrence"]["touching"]["discovery"]
    assert hits-touching == report["concurrence"]["outside_discovery"]["private_backlog"]


def verify_guest(folder, trial):
    files = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir()}
    assert files == trial["raw_file_sha256"]
    run = json.loads((folder/"run.json").read_bytes())
    profile = run["mcp_queue_profile"]
    assert len(files) == 45+2*profile["observed"]
    if trial["role"] == "sustained":
        verify_memory(folder, trial["memory"])
        verify_legacy(folder, run["mcp_discovery"]["rows"], trial["cadence"]["legacy"])
    if profile["observed"] and profile["version"] == 2:
        for kind, counts in recount(folder).items():
            recorded = trial["gateway_queue"][kind]
            assert counts == {k: recorded[k] for k in counts}


def engine_positive_reads(folder):
    run = json.loads((folder/"run.json").read_bytes())
    start = run["mcp_discovery"]["origin_ns"]
    calls = run["mcp_discovery"]["rows"]
    counter = Counter()
    for row in events(folder, "engine"):
        for tcp in row[5]:
            if len(tcp) == 9 and tcp[-1]:
                assert tcp[-1] == 1
                index = (row[1]-start)//NS
                assert 0 <= index < len(calls) and calls[index][4] == "ok"
                counter[index] += 1
    return counter


def test_accumulated_socket_counter_is_observed_repeatedly():
    # Includes teardown within the same scheduled second. A repeated one
    # is not evidence for a fresh packet loss at each direct socket read.
    positive = engine_positive_reads(ROOT/"observed/fixed")
    assert positive == {1136: 26, 1219: 26, 1266: 26, 1505: 26, 1509: 26}
    padded = engine_positive_reads(ROOT/"padded-observed/fixed")
    assert len(padded) == 11 and sum(padded.values()) == 307
    assert sum(i >= 300 for i in padded) == 8
    assert {i for i in padded if i % 4 == 0} == {452}


def test_large_call_hands_off_plaintext_without_mixing_connections_or_times():
    root = ROOT/"padded-observed/fixed"
    run = json.loads((root/"run.json").read_bytes())
    front = events(root, "nginx")
    first, second = front[4263:4265]
    left, tls, right = first[8]
    assert first[0] == 4264 and first[2] == second[2] == 1
    assert first[1] == second[1] and first[4] == LARGE
    assert left == right == second[8][0] == second[8][2] and checked(left, right)
    assert first[7] == [674, 0, 0] and tls[1] == 15710 and left[2] == 131248
    assert first[7][0]+tls[1]+left[2] == 147632
    assert tls[1]-second[8][1][1] == second[7][0] == 8192
    assert front[4299][1] == first[1] and front[4299][7][2] == LARGE
    counts, peaks = Counter(), Counter()
    for row in front:
        if row[2] != 1 or not row[7][0] or slot(run, *row[5:7]) is None:
            continue
        a, ready, b = row[8]
        if a[2] and ready[1] and checked(a, b):
            assert row[4] == LARGE
            counts[row[1]] += 1
            peaks[row[1]] = max(peaks[row[1]], row[7][0]+ready[1]+a[2])
    assert Counter(counts.values()) == {8: 90, 16: 360}
    assert Counter(peaks.values()) == {147632: 358, 147325: 90, 93162: 2}

    private = events(root, "engine")[6332]
    _, _, start, done, status, _ = run["mcp_discovery"]["rows"][300]
    assert status == "ok" and start < first[5] < second[6] < private[1] < private[2] < front[4299][5] < done
    assert private[1]-first[6] == 2810041
    assert private[4] == private[6] and private[4][2:] == [300280, 8, 8, 0, 32812]
    assert private[3][4] == 32812
    before, exact, after = private[5]
    assert checked(before, after) and before[:6] == exact and exact[2:4] == [115348, 0]


def test_gateway_counter_returns_the_same_value_across_many_scans():
    folder = ROOT/"padded/fixed"
    run = json.loads((folder/"run.json").read_bytes())
    changes = []
    total = 0
    with gzip.open(folder/"queue-survey.jsonl.gz") as stream:
        for line in stream:
            row = json.loads(line)
            gauge = row.get("kernel", {}).get("public_mcp:nginx")
            if gauge is None:
                continue
            assert gauge[0] == 1
            if not changes or changes[-1][1] != gauge[8]:
                changes.append((row["tick"], gauge[8]))
            total += int(gauge[8] != 0)
            if row["tick"] == 50822:
                span = row["time_ns"]
                assert slot(run, span[0], span[-1]) == (1031, 2)
                assert gauge[1] == gauge[3] == 0
    assert changes == [(13, 0), (50822, 1), (98575, 0)]
    assert total == 46314

    for arm in ("observed", "padded-observed"):
        guest = ROOT/arm/"fixed"
        start = json.loads((guest/"run.json").read_bytes())["mcp_discovery"]["origin_ns"]
        readings = {}
        for row in events(guest, "nginx"):
            if row[5] >= start and row[2] == 1:
                readings.setdefault((row[5]-start)//NS, row[8][0][1])
        assert len(readings) == 2100
        assert [i for i in range(1, 2100) if readings[i] < readings[i-1]] == [1000, 2000]


def test_all_archives_match_the_saved_decision():
    result = json.loads(ROOT.with_suffix(".json").read_bytes())
    order = result["order"]
    assert len(set(order)) == len(order) == len(result["trials"])
    assert set(order) == {p.parent.relative_to(ROOT).as_posix() for p in ROOT.rglob("run.json")}
    assert all(result["matched"].values()) and result["release"] == "BLOCKED"
    assert result["go_enabled_by_default"] is False and not result["preflight_only"]
    assert result["experiment"] == result["pilot"] == result["original_periodic"] == "FAIL"
    assert result["fixed_periodic"] == result["sustained_gateway"] == "PASS"
    sustained = [k for k in order if result["trials"][k]["role"] == "sustained"]
    assert sustained == ["ordinary/fixed", "observed/fixed", "padded-observed/fixed", "padded/fixed"]
    assert all(result["failed_checks_by_guest"][k] == ["joint_measurement"] for k in sustained)
    for key in order:
        trial = result["trials"][key]
        original = trial["role"] == "sustained" and not trial["checks"]["joint_measurement"]
        assert ("joint_measurement" in result["failed_checks_by_guest"][key]) is original
        verify_guest(ROOT/key, trial)
