"""Replay direct readbacks and the independent cancellation timeline."""
from collections import Counter
from itertools import pairwise

from http3_dispatch_analysis import require, stats
from summarize_http3_backpressure import paused


def socket_policy(meter, *, enabled):
    expected = {
        "app": {"managed_listener", "managed_server"},
        "edge": {"probe", "browser_client"},
        "engine": {"browser_listener", "browser_server", "health_client", "managed_client",
                   "mcp_listener", "mcp_server"},
    }
    if meter.keys() != expected.keys() or any(meter[k].keys() != v for k, v in expected.items()):
        return False
    roles = {key: pair for row in meter.values() for key, pair in row.items()}
    for role, pair in roles.items():
        if not isinstance(pair, list) or len(pair) != 2 or not all(type(n) is int for n in pair):
            return False
        count, on = pair
        if count <= 0 or (count != 1 and (role.endswith("listener") or role == "probe")):
            return False
        if enabled and on != count:
            return False
        if not enabled and on != (0 if role.endswith(("server", "listener")) else count):
            return False
    return (roles["browser_server"][0] == roles["browser_client"][0] + roles["probe"][0]
            and roles["managed_server"][0] == roles["managed_client"][0] + roles["health_client"][0])


def cancellation(row, released, terminal):
    """Serial request only. Edge release and ASGI exit can race each other."""
    protocol, at_edge = released
    app_protocol, attempt, at_app, events, cancelled = terminal
    label = f"resource-pressure-h{protocol}" + (f"-{attempt}" if attempt else "")
    start, stop = row["client_cancel_ns"], row["poll_finished_ns"]
    after = row["producer_after_cancel"]
    require(row["probe"] == label and protocol == row["protocol"] == app_protocol
            and protocol in (2, 3) and 0 <= attempt <= 64, "cancellation correlation")
    require(row.get("cancel_stage") == "confirmed" and row["polls"] >= 1 and paused(row)
            and row["producer_check_interval_ms"] == 300 and row["verified_upload_bytes"] == 6 << 20
            and cancelled is True and events == after["event_count"]
            and at_app == after["observed_ns"], "producer and client disagree")
    require(0 < start <= at_edge <= stop and start <= at_app <= stop
            and stop - start <= 2_000_000_000, "cancellation timeline")
    return {"edge": at_edge-start, "producer": at_app-start, "poll": stop-at_app,
            "confirmed": stop-start, "polls": row["polls"], "start": start, "end": stop}


def totals(traces):
    require(traces and all(a["end"] <= b["start"] for a, b in pairwise(traces)), "overlapping serial probes")
    return describe(traces)


def describe(traces):
    """Only durations may be combined between independent monotonic clocks."""
    return {"count": len(traces), "poll_counts": dict(Counter(t["polls"] for t in traces)),
            **{key + "_ms": stats(t[key] for t in traces) for key in ("edge", "producer", "poll", "confirmed")}}


def historical(folder, read):
    """Reconstruct only what the incomplete H2 receipt can actually establish."""
    rows = read(folder, "pressure-h2-resources")
    fences = read(folder, "pressure-h2-joint")
    pressure, = read(folder, "pressure-h2")
    last = fences[-1]
    stalled = [r for r in rows if r["elapsed_s"] > last["elapsed_s"]]
    require(stalled and "cancel_observed_ms" not in pressure and "outcome" not in pressure,
            "original failure changed")
    counts = [sum(v["receive_queue_bytes"] for v in row["socket_memory"]["managed_app:app"])
              for row in stalled]
    require(len(set(counts)) == 1 and counts[0] > 0, "original pending bytes changed")
    return {
        "app_receive_bytes_in_each_remaining_scan": counts[0], "scans": len(stalled),
        "first_s": stalled[0]["elapsed_s"], "last_s": stalled[-1]["elapsed_s"],
        "duration_at_least_ms": round((stalled[-1]["elapsed_s"]-stalled[0]["elapsed_s"])*1000, 3),
        "last_joint_s": last["elapsed_s"], "last_slots": last["last"]["adapter"]["slots"],
        "app_ticks": [r["roles"]["app"][0]["cpu_ticks"] for r in (stalled[0], stalled[-1])],
        "cancelled_at_producer": None, "which_sampler_timed_out": None,
    }


def samples(path, repetitions):
    import json

    import summarize_http3_backpressure as base

    read = base.buffers.load_prefixed
    app, edge = (json.loads((path / (role+"-cancel.json")).read_text()) for role in ("app", "edge"))
    n = 2 * (repetitions + 1)
    require(len(app) == len(edge) == n, "missing independent pressure traces")
    sequence = []
    for index, (terminal, released) in enumerate(zip(app, edge, strict=True)):
        attempt, side = divmod(index, 2)
        lane = f"h{side + 2}"
        require(terminal[:2] == [side+2, attempt], "unexpected producer order")
        phase = ("pressure" if not attempt else f"repeat-{attempt:02}") + "-" + lane
        row, = read(path, phase)
        sequence.append(cancellation(row, released, terminal))
    return sequence


def serial(path, repetitions):
    sequence = samples(path, repetitions)
    return {"both": totals(sequence), "h2": describe(sequence[::2]), "h3": describe(sequence[1::2])}


def backlog_counts(rows):
    """Separate moving interval evidence from stable eligible observations."""
    from http3_joint_accounting import PRIVATE

    by_bin = {"moving": [0]*6, "stable": [0]*6}
    by_hop = {"moving_by_hop": Counter(), "stable_by_hop": Counter()}
    for row in rows:
        index = int(row["elapsed_s"]//300)-1
        if 0 <= index < 6:
            busy = [k for k, group in row["kernel"].items() if k in PRIVATE and (group[1] or group[3])]
            if busy:
                key = "stable" if row["stable"] else "moving"
                by_bin[key][index] += 1
                by_hop[key+"_by_hop"].update(busy)
    return {**by_bin, **by_hop}
