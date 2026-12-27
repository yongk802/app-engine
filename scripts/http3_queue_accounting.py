"""Independent replay of the bounded queue ledger and kernel cross-checks."""
import sys
from collections import Counter
from itertools import pairwise
from pathlib import Path
from statistics import median

import http3_joint_accounting as account
from http3_dispatch_analysis import require

LAB = Path(__file__).resolve().parent / "http3-buffer-lab"
sys.path[:0] = [str(LAB), str(LAB / "isolated")]
import queue_changes as q
import queue_kernel as wire

LIMITS = {
    "upload_credit": 32768, "response_copy": 16384, "response_credit": 32768, "upload_receiver": 32768,
    "h2_receive_unread": 65536, "stream_receive_unread": 65536,
}
GROUP = {"tls": "tls", "quic": "quic", "engine": "asyncio_ssl"}
COLUMNS = (1, 2, 3, 6)


def valid_gauge(gauge):
    live, largest, count, added, removed, peak, owner = gauge
    return (account.numbers(gauge, 7) and live == added-removed and largest <= live <= peak <= added
            and largest <= owner <= peak and (live == 0) == (largest == 0)
            and count <= added+removed and (count == 0) == (peak == 0) == (owner == 0))


def verify_slots(data, preflight):
    allowed = (0, 1, 2, 3) if preflight else (0, 2, 3)
    slots = data["slots"]
    a, b, c, d = data["opens"]
    edge_only, app_only = data["unmatched"]
    require(0 <= a-b == len(slots)-app_only <= q.COUNT and 0 <= c-d == len(slots)-edge_only <= q.COUNT
            and edge_only+app_only <= len(slots) and sum(slot[0] == 0 for slot in slots) == app_only,
            "missing owner or impossible pairing")
    require(slots == sorted(slots) and all(
        account.numbers(s, 7) and s[0] in allowed and s[4:6] == [0, 0] and (s[0] or not (s[1] or s[2]))
        for s in slots), "unexpected slot format")
    for i, col in enumerate(COLUMNS):
        sizes = [s[col] for s in slots]
        require(data["gauges"][i][:2] == [sum(sizes), max(sizes, default=0)], "unaccounted adapter bytes")


def verify_revisions(data):
    edge, app, *providers = data["versions"]
    gauges = data["gauges"]
    a, b, c, d = data["opens"]
    turns = [sum(gauges[q.INDEX[k]][2] for k in keys) for keys in (*q.DOMAINS.values(), q.MANAGED)]
    require(turns == [*providers, data["managed"]] and data["steps"] == edge + sum(turns) + data["app_steps"],
            "missing provider changes or ledger steps")
    require(edge >= a+b and app >= data["app_steps"] >= c+d
            and max(gauges[0][2], gauges[1][2]) <= edge
            and max(gauges[2][2], gauges[3][2]) <= data["app_steps"], "missing credit mutations")


def validate(data, *, preflight=False):
    """Recompute charges from source columns, without trusting cached peaks."""
    size = {"versions": 5, "peak": 2, "opens": 4, "unmatched": 2}
    require(data.keys() == size.keys() | {"steps", "app_steps", "managed", "slots", "gauges"}
            and all(account.numbers(data[k], n) for k, n in size.items())
            and account.numbers([data[k] for k in ("steps", "app_steps", "managed")], 3), "bad ledger header")
    gauges = data["gauges"]
    require(len(gauges) == len(q.NAMES) and all(map(valid_gauge, gauges)), "invalid queue levels or turnover")
    verify_slots(data, preflight)
    verify_revisions(data)

    def current(group, col):
        return sum(gauges[q.INDEX[n]][col] for n in group)

    total = current(q.ADAPTER[:3]+q.H2+q.H3, 0)
    stream = current(q.ADAPTER[:3], 1) + max(current(q.H2, 1), current(q.H3, 1))
    require(total <= data["peak"][0] and stream <= data["peak"][1] <= data["peak"][0], "lost high water mark")
    return total, stream


def excess(data):
    return (data["peak"][0] > account.ADAPTER_LIMIT or data["peak"][1] > account.STREAM_LIMIT
            or any(gauge[5] > account.ADAPTER_LIMIT or gauge[6] > LIMITS.get(name, account.STREAM_LIMIT)
                   for name, gauge in zip(q.NAMES, data["gauges"], strict=True)))


def legacy(data):
    # Anonymous sizes are sufficient. The private slot association was erased by the collector.
    versions = data["versions"]
    state = {"adapter": {"versions": versions[:2], "slots": data["slots"], "workers": [0, 0, 0],
                         "unmatched": data["unmatched"]}}
    for i, (key, domain) in enumerate(GROUP.items(), 2):
        levels = {k: data["gauges"][q.INDEX[k]][:2] for k in q.DOMAINS[domain]}
        state[key] = {"version": versions[i], "bytes": levels}
    return state


def aligned(snapshot, data):
    expected = legacy(data)
    if any(snapshot["adapter"][k] != expected["adapter"][k] for k in ("slots", "versions", "unmatched")):
        return False
    for key in GROUP:
        found, wanted = snapshot[key], expected[key]
        if (found["version"] != wanted["version"] or not found["bytes"].keys() <= wanted["bytes"].keys()
                or any(found["bytes"].get(k, [0, 0]) != v for k, v in wanted["bytes"].items())):
            return False
    return True


def follows(a, b):
    if b["steps"] == a["steps"]:
        return a == b

    def monotone(left, right):
        return all(x <= y for x, y in zip(left, right, strict=True))

    return (b["steps"] > a["steps"] and b["managed"] >= a["managed"] and b["app_steps"] >= a["app_steps"]
            and all(monotone(a[key], b[key]) for key in ("versions", "peak", "opens"))
            and all(monotone(x[2:], y[2:]) and (y[2] > x[2] or x == y)
                    for x, y in zip(a["gauges"], b["gauges"], strict=True)))


def providers(rows, data):
    """Reconcile separate, quarter-second provider counters even outside the measured window."""
    accumulated = {}
    observed = dict.fromkeys(q.DOMAINS, 0)
    for row in rows:
        if row["kind"] != "buffer":
            continue
        role = row["provider"]
        observed[role] += 1
        for key, gauge in row["gauges"].items():
            require(key in q.DOMAINS[role], "unregistered provider queue")
            current = accumulated.setdefault(key, [0, 0, 0, 0])
            current[0] = gauge["live_bytes"]
            current[1] += gauge["changes"]
            current[2] = max(current[2], gauge["window_peak_bytes"])
            current[3] = max(current[3], gauge["window_owner_peak_bytes"])
    bad, changes = [], {}
    for role, keys in q.DOMAINS.items():
        changes[role] = 0
        for name in keys:
            live, _, count, _, _, peak, high = data["gauges"][q.INDEX[name]]
            changes[role] += count
            if accumulated.get(name) != [live, count, peak, high]:
                bad.append(name)
    return {"windows": observed, "changes": changes, "disagreements": sorted(bad)}


def calibrated(calibration):
    full = calibration["full"]
    if (full["public_tcp:edge"][0]["receive_queue_bytes"] <= 0
            or full["public_tcp:client"][0]["transmit_unsent_bytes"] <= 0
            or full["public_udp:edge"][0]["receive_allocated_bytes"] <= 0):
        return False
    for role in ("edge", "client"):
        counters, = full["public_tcp:"+role]
        series = calibration["exact"][role]
        keys = ("receive_queue_bytes", "transmit_unsent_bytes", "transmit_queue_bytes")
        if wire.status(series, 0) != "ok" or series[1][2:5] != [counters[key] for key in keys]:
            return False
    return True


def relevant(data):
    """Use the original activity predicate. The new bridge queues cannot earn a witness."""
    return relevant_legacy(legacy(data))


def relevant_legacy(state):
    levels = account.providers(state)
    names = ("h2_handler", "h2_unread", "stream_total", "quic_unread", "engine_tls", "engine_selector")
    return account.adapter(state)["charged_bytes"] > 0 and any(levels[k+"_bytes"] for k in names)


def classify(event):
    data, end = event["state"], event["end"]
    readings, delivered = event["kernel"], event["delivered"]
    require(account.numbers([delivered], 1) and all(account.numbers(r, 6) for r in readings),
            "invalid TCP counters")
    require(end is None or (account.numbers([end], 1) and (data is None or end >= data["steps"])),
            "counter reset in kernel bracket")
    unchanged = data is not None and end == data["steps"]
    require(event["same"] is unchanged, "impossible stable kernel bracket")
    status = wire.status(readings, delivered)
    if not unchanged:
        return status, "contended" if data is None or end is None else "moving"
    if status != "ok":
        return status, "rejected"
    if not any(readings[1][2:4]) or not relevant(data):
        return status, "inactive"
    return status, "unpaired" if any(data["unmatched"]) else "paired"


def enough(measured, start, duration):
    bins = (duration+299)//300
    return (len(measured["witnesses"]) == len(measured["paired"]) == bins
            and measured["first_s"] is not None and start <= measured["first_s"] <= start+1
            and start+duration-1 <= measured["last_s"] < start+duration
            and 0 < measured["max_gap_s"] <= 5 and min(measured["witnesses"]) > 0
            and sum(measured["paired"]) > 0 and all(0 <= n <= total for n, total in
                                                     zip(measured["paired"], measured["witnesses"], strict=True)))


def conserved(probe, data, connections, events):
    read = data["gauges"][q.INDEX["managed_read_queue"]]
    attempts = probe["conservation"]
    return (0 < connections == probe["connections"] and 0 < events == probe["events"] <= wire.MAX_EVENTS
            and probe["period_ns"] == wire.PERIOD_NS and not probe["failures"] and probe["capped"] == 0
            and 0 < probe["max_unread"] <= account.STREAM_LIMIT and 0 < probe["received"] <= read[3]
            and probe["received"] + probe["remainder"] == read[3] == read[4] == probe["removed"]+probe["retired"]
            and probe["live_owners"] == 0 and probe["callbacks"] >= events
            and attempts.keys() == {"before", "after"} and all(
                v.keys() <= {"ok", "moving"} and v.get("ok", 0) > 0 and sum(v.values()) == probe["callbacks"]
                and account.numbers(v.values(), len(v)) for v in attempts.values()))


def credited(app, edge, data):
    response = data["gauges"][q.INDEX["response_credit"]]
    upload = data["gauges"][q.INDEX["upload_credit"]]
    extra = data["versions"][1] - sum(data["opens"][2:]) - app["sent_bytes"] - app["returned_bytes"]
    # Empty body and consume notifications can increment the revision without changing a level.
    return (data["opens"] == [edge["opened"], edge["closed"], app["opened"], app["closed"]]
            and edge["opened"] == edge["closed"] and app["opened"] == app["closed"]
            and response[3] == response[4] == app["sent_bytes"] == app["returned_bytes"]+app["retired_bytes"]
            and response[5:] == [app["peak_bytes"], app["peak_owner_bytes"]]
            and upload[6] == edge["peak_upload_outstanding_bytes"]
            and extra >= data["gauges"][q.INDEX["upload_receiver"]][2])


def ordered(stamps, terminal):
    """Independent readers can overlap. Disjoint brackets may never run backwards."""
    from itertools import groupby

    previous, latest = None, -1
    for seq, group in groupby(sorted(stamps, key=lambda s: s[0]), key=lambda s: s[0]):
        earliest = latest
        for _, left, right, data in group:
            if left > right or right < latest or seq > terminal["steps"]:
                return False
            earliest = max(earliest, left)
            if data is not None:
                if data["steps"] != seq or (previous is not None and not follows(previous, data)):
                    return False
                previous = data
        latest = earliest
    return previous is not None and follows(previous, terminal)


NS = 1_000_000_000


def origin(rows):
    starts = [row["time_ns"][0] - round(NS * row["elapsed_s"]) for row in rows]
    require(max(starts)-min(starts) <= 2, "inconsistent monotonic start")
    return starts[0]


def fences(rows, stamps):
    """Snapshot follows the original first group and precedes its kernel read."""
    result = dict.fromkeys(("aligned", "mismatches", "contended", "out_of_order", "over", "stable"), 0)
    result["observations"] = len(rows)
    for row in rows:
        state = row["changes"]
        if row["stable"]:
            result["stable"] += 1
        if state is None:
            result["contended"] += 1
            continue
        validate(state)
        stamps.append((state["steps"], *row["time_ns"][:2], state))
        result["over"] += int(excess(state))
        if not all(a <= b <= c for a, b, c in zip(
            account.revisions(row["first"]), state["versions"], account.revisions(row["last"]), strict=True,
        )):
            result["out_of_order"] += 1
        if row["stable"]:
            result["aligned" if aligned(row["first"], state) else "mismatches"] += 1
    return result, result["aligned"] > 0 and not (result["mismatches"] or result["out_of_order"] or result["over"])


def timing(events, baseline, duration, warmup):
    periods = (duration+299)//300
    counts, paired = [0]*periods, [0]*periods
    times, spans, scans, outcomes = [], [], [], Counter()
    for event in events:
        a, b, c, d = event["time_ns"]
        t = (a-baseline)/NS
        if not (warmup <= t and (d-baseline)/NS < warmup+duration):
            continue
        times.append(t)
        scans.append(c-b)
        spans.append(d-a)
        outcome = classify(event)[1]
        outcomes[outcome] += 1
        if outcome in ("paired", "unpaired"):
            index = int((t-warmup)//300)
            counts[index] += 1
            paired[index] += int(outcome == "paired")
    return {
        "samples": len(times), "brackets": dict(outcomes), "witnesses": counts, "paired": paired,
        "first_s": times[0] if times else None, "last_s": times[-1] if times else None,
        "max_gap_s": max((b-a for a, b in pairwise(times)), default=0),
        "median_bracket_us": median(spans)/1000 if spans else None,
        "median_kernel_us": median(scans)/1000 if scans else None,
    }


def samples(events, first, stamps):
    states, interfaces = Counter(), Counter()
    previous = mismatches = exposures = max_unread = max_unsent = 0
    for number, event in enumerate(events, 1):
        times = event["time_ns"]
        require(event["sequence"] == number and account.numbers(times, 4) and times[0] > previous
                and all(a < b for a, b in pairwise(times)), "duplicate, missing or overlapping kernel probes")
        previous = times[-1]
        state = event["state"]
        for _, _, unread, unsent, _, _ in event["kernel"]:
            max_unread = max(max_unread, unread)
            max_unsent = max(max_unsent, unsent)
        if state is not None:
            validate(state, preflight=times[0] < first)
            stamps.append((state["steps"], *times[:2], state))
            exposures += int(excess(state))
        if event["end"] is not None:
            stamps.append((event["end"], *times[2:], None))
        result, kind = classify(event)
        interfaces[result] += 1
        states[kind] += 1
        mismatches += int(result == "disagree")
    result = {"samples": len(events), "interfaces": dict(interfaces), "brackets": dict(states),
              "over": exposures, "max_unread": max_unread, "max_unsent": max_unsent}
    valid = (not (mismatches or exposures) and interfaces["ok"] > 0
             and max(max_unread, max_unsent) <= account.STREAM_LIMIT)
    return result, valid
