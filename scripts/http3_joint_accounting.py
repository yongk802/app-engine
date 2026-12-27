"""Analyze byte counters that bracket a Linux socket scan in the managed lab."""
import re
from itertools import pairwise
from statistics import median

from summarize_http3_live_buffers import ADAPTER_LIMIT, STREAM_LIMIT

KIB = 1024
FIELDS = {
    "tls": {"h2_data_handler", "h2_data_scheduled", "h2_receive_unread",
            "server_input_total", "client_input_total", "server_record_write", "client_record_write",
            "server_batched_output", "client_batched_output", "client_raw_input", "client_plain_input"},
    "quic": {"stream_send_total", "stream_write_pending", "stream_send_retained", "stream_next_frame",
             "stream_sent_awaiting_ack_or_loss", "stream_retransmit", "datagram_send_wire", "h3_small_response",
             "stream_receive_unread"},
    "engine": {"browser_selector_write_buffer", "browser_tls_total", "mcp_tls_total", "mcp_selector_write_buffer",
               "browser_plain_write_backlog", "browser_bio_output"},
}
NETWORK = {"OutSegs", "InSegs", "RetransSegs", "TCPRcvQDrop", "TCPBacklogDrop", "TCPZeroWindowDrop",
           "InDatagrams", "OutDatagrams", "InErrors", "RcvbufErrors", "SndbufErrors"}
PRIVATE = {"managed_app:engine", "managed_app:app", "browser_backhaul:edge", "browser_backhaul:engine"}
KERNEL = ("sockets", "tcp_receive_bytes", "tcp_send_bytes", "tcp_unsent_bytes", "largest_unsent_bytes",
          "allocated_receive_bytes", "allocated_transmit_bytes", "allocated_send_queue_bytes", "socket_drop_counters")


def coherent(row):
    left, right = row["first"], row["last"]
    return (all(left[k] == right[k] for k in FIELDS)
            and all(left["adapter"][k] == right["adapter"][k] for k in ("versions", "slots", "unmatched")))


def numbers(values, length):
    return len(values) == length and all(type(v) is int and v >= 0 for v in values)


def revisions(snapshot):
    return (*snapshot["adapter"]["versions"], *(snapshot[key]["version"] for key in FIELDS))


def check_levels(snapshot, *, lazy_ingress):
    if not numbers(revisions(snapshot), 5):
        raise ValueError("invalid measurement versions")
    for group, required in FIELDS.items():
        current = snapshot[group]["bytes"]
        missing = required - current.keys()
        if missing and not (lazy_ingress and missing == {"h2_receive_unread"}):
            raise ValueError(f"missing {group} measurements")
        if not all(numbers(v, 2) and v[0] >= v[1] for v in current.values()):
            raise ValueError("implausible provider reading")
    app = snapshot["adapter"]
    if (not numbers(app["unmatched"], 2) or not numbers(app["workers"], 3)
            or not all(numbers(s, 7) and s[0] in (0, 2, 3) for s in app["slots"])
            or sum(app["unmatched"]) > len(app["slots"])
            or sum(s[0] == 0 for s in app["slots"]) != app["unmatched"][1]):
        raise ValueError("invalid anonymous adapter counters")


def validate(rows, phase):
    if not rows:
        raise ValueError("expected live queue evidence")
    # Before its first request body the H2 pipe meter has not yet been created.
    lazy = phase == "pressure-h2"
    for row in rows:
        times = row["time_ns"]
        if not (numbers(times, 4) and all(a < b for a, b in pairwise(times)) and row["elapsed_s"] >= 0):
            raise ValueError("not a bracketed kernel observation")
        if (row["stack"].keys() != NETWORK or not numbers(row["stack"].values(), len(NETWORK))
                or "public_udp:edge" not in row["kernel"]
                or not all(numbers(data, len(KERNEL)) and data[0] > 0 for data in row["kernel"].values())):
            raise ValueError("missing kernel observations")
        for snapshot in (row["first"], row["last"]):
            check_levels(snapshot, lazy_ingress=lazy)
            lazy = lazy and "h2_receive_unread" not in snapshot["tls"]["bytes"]
        if not nondecreasing(row["first"], row["last"]) or coherent(row) is not row["stable"]:
            raise ValueError("false stability or a counter reset during a scan")
    if lazy or not all(successive(a, b) for a, b in pairwise(rows)):
        raise ValueError("counter reset, missing sample or out-of-order measurement")


def nondecreasing(left, right):
    return all(a <= b for a, b in zip(revisions(left), revisions(right), strict=True))


def successive(a, b, *, new_phase=False):
    # Elapsed seconds restart for each client process. Sequence numbers,
    # monotonic time and observer revisions span the whole trial.
    return (
        b["sequence"] == a["sequence"] + 1 and a["time_ns"][-1] < b["time_ns"][0]
        and (new_phase or a["elapsed_s"] < b["elapsed_s"]) and nondecreasing(a["last"], b["first"])
        and all(a["stack"][k] <= b["stack"][k] for k in NETWORK)
    )


def adapter(state):
    """Count live charges. A private credit and copy can cover overlapping data."""
    a = state["adapter"]
    slots = a["slots"]
    names = ["upload_credit", "response_copy", "response_credit", "pipe", "app_argument", "upload_receiver"]
    counters = {name + "_bytes": sum(s[i] for s in slots) for i, name in enumerate(names, 1)}
    return {
        **counters, "entries": len(slots), "unmatched_edge_app": a["unmatched"],
        "charged_bytes": sum(sum(s[1:5]) for s in slots),
        "largest_exchange_bytes": max((sum(s[1:5]) for s in slots), default=0),
        "active_workers": a["workers"][0], "summed_worker_rss_bytes": a["workers"][1],
    }


def providers(state):
    return {name + "_bytes": state[provider]["bytes"].get(gauge, [0])[0]
            for name, provider, gauge in (
                ("h2_unread", "tls", "h2_receive_unread"), ("quic_unread", "quic", "stream_receive_unread"),
                ("h2_handler", "tls", "h2_data_handler"), ("h2_scheduled", "tls", "h2_data_scheduled"),
                ("stream_pending", "quic", "stream_write_pending"), ("stream_retained", "quic", "stream_send_retained"),
                ("stream_total", "quic", "stream_send_total"), ("udp_wire", "quic", "datagram_send_wire"),
                ("h3_small", "quic", "h3_small_response"), ("backhaul_tls_input", "tls", "client_input_total"),
                ("backhaul_tls_write", "tls", "client_record_write"), ("public_tls_input", "tls", "server_input_total"),
                ("public_tls_write", "tls", "server_record_write"), ("engine_tls", "engine", "browser_tls_total"),
                ("engine_selector", "engine", "browser_selector_write_buffer"),
            )}


def kernel(row):
    return {k: dict(zip(KERNEL, values, strict=True)) for k, values in row["kernel"].items()}


def screen(state):
    # One conservative screen of the current charges. H2 and QUIC sender
    # views may already borrow the response copy. Charge both here. For the
    # stream screen use the largest live owner per gauge, never divide a
    # shared connection or add measurements from different times.
    def costs(lane, column):
        fields = (("tls", "h2_receive_unread"), ("tls", "h2_data_handler"),
                  ("tls", "h2_data_scheduled")) if lane == 2 else (
            ("quic", "stream_receive_unread"), ("quic", "stream_send_total"), ("quic", "h3_small_response")
        )
        return sum(state[group]["bytes"].get(key, [0, 0])[column] for group, key in fields)

    a = adapter(state)
    return {
        "current_aggregate_charge_bytes": a["charged_bytes"] + costs(2, 0) + costs(3, 0),
        "current_stream_upper_bytes": a["largest_exchange_bytes"] + max(costs(2, 1), costs(3, 1)),
    }


def outside_limits(state):
    slots = state["adapter"]["slots"]
    amount = screen(state)
    return (
        amount["current_aggregate_charge_bytes"] > ADAPTER_LIMIT
        or amount["current_stream_upper_bytes"] > STREAM_LIMIT
        or any(u > 32768 or c > 16384 or d > 32768 or p > 16384 or rx > 32768
               for _, u, c, d, p, _, rx in slots)
        or any(value[1] > 65536 for value in (
            state["tls"]["bytes"].get("h2_receive_unread", [0, 0]),
            state["quic"]["bytes"]["stream_receive_unread"],
        ))
    )


def counterexample(row):
    return (any(outside_limits(row[key]) for key in ("first", "last"))
            or any(q[4] > STREAM_LIMIT or q[3] > ADAPTER_LIMIT for k, q in row["kernel"].items() if k in PRIVATE))


def witness(row):
    state = row["first"]
    return {
        "sequence": row["sequence"], "elapsed_s": row["elapsed_s"],
        "bracket_ns": row["time_ns"][-1] - row["time_ns"][0],
        "adapter": adapter(state), "providers": providers(state), "kernel": kernel(row), **screen(state),
    }


def simultaneous(row):
    # Demand an actual nonempty queue at each layer in this same bracket.
    state = row["first"]
    p = providers(state)
    return (coherent(row) and adapter(state)["charged_bytes"] > 0
            and (p["h2_handler_bytes"] + p["h2_unread_bytes"] + p["stream_total_bytes"]
                 + p["quic_unread_bytes"] + p["engine_tls_bytes"] + p["engine_selector_bytes"]) > 0
            and any(sum(v[1:3]) > 0 for k, v in row["kernel"].items() if k in PRIVATE))


def private_backlog(row):
    """Exclude transmit bytes that have already left the sender, pending an ACK."""
    return (simultaneous(row) and any(v[1] or v[3] for k, v in row["kernel"].items() if k in PRIVATE))


def mixed(row):
    p = providers(row["first"])
    return simultaneous(row) and p["h2_handler_bytes"] > 0 and p["stream_total_bytes"] > 0


def useful(row, phase):
    if not private_backlog(row):
        return False
    state = row["first"]
    if phase in ("sustained", "pressure-h2", "pressure-h3") or re.fullmatch(
        r"repeat-(0[1-9]|[1-5][0-9]|6[0-4])-h[23]", phase
    ):
        return True
    if not mixed(row):
        return False
    slots = state["adapter"]["slots"]
    if phase == "pressure-duplex":
        p = providers(state)
        return p["h2_unread_bytes"] > 0 and p["quic_unread_bytes"] > 0 and sum(s[1] for s in slots) > 0
    if phase in ("pressure-inline", "pressure-pipe"):
        index, expected = (5, 3 << 20) if phase == "pressure-inline" else (4, 16384)
        return (state["adapter"]["unmatched"] == [0, 0] and [s[0] for s in slots] == [2] * 4 + [3] * 4
                and all(s[index] == expected for s in slots))
    return True


def network_delta(rows):
    return {k: rows[-1]["stack"][k] - rows[0]["stack"][k] for k in sorted(NETWORK)}


def maxima(records):
    return {k: max(r[k] for r in records) for k in records[0]} if records else {}


def occupancy(rows):
    """Summaries over *individual* stable rows with live exchanges, one column at a time."""
    series = []
    for row in rows:
        state = row["first"]
        a = adapter(state)
        p = providers(state)
        tcp = [v for k, v in row["kernel"].items() if k in PRIVATE]
        series.append({
            "entries": a["entries"],
            "adapter_bytes": a["charged_bytes"],
            "h2_handler_bytes": p["h2_handler_bytes"],
            "quic_stream_bytes": p["stream_total_bytes"],
            "private_tcp_unread_bytes": sum(v[1] for v in tcp),
            "private_tcp_unsent_bytes": sum(v[3] for v in tcp),
            "private_tcp_receive_allocated_bytes": sum(v[5] for v in tcp),
            "private_tcp_send_queue_allocated_bytes": sum(v[7] for v in tcp),
            "udp_receive_allocated_bytes": row["kernel"]["public_udp:edge"][5],
            "udp_transmit_allocated_bytes": row["kernel"]["public_udp:edge"][6],
        })
    if not series:
        return {}
    return {k: {"nonempty": sum(v[k] > 0 for v in series), "median": median(v[k] for v in series),
                "maximum": max(v[k] for v in series)} for k in series[0]}


def analyze(rows, phase):
    validate(rows, phase)
    intervals = [(r["time_ns"][3] - r["time_ns"][0]) / 1e6 for r in rows]
    scans = [(r["time_ns"][2] - r["time_ns"][1]) / 1e6 for r in rows]
    exact = [r for r in rows if r["stable"] and r["first"]["adapter"]["slots"]]
    matches = [r for r in exact if useful(r, phase)]
    backlogged = [r for r in exact if private_backlog(r)]
    paired = [r for r in backlogged if not any(r["first"]["adapter"]["unmatched"])]
    anchor = max(matches, key=lambda r: screen(r["first"])["current_aggregate_charge_bytes"], default=None)
    complete = max(paired, key=lambda r: screen(r["first"])["current_aggregate_charge_bytes"], default=None)
    failures = [r["sequence"] for r in rows if counterexample(r)]
    stack = network_delta(rows)
    return {
        "observations": len(rows), "stable": sum(r["stable"] for r in rows),
        "stable_active": len(exact), "moving": sum(not r["stable"] for r in rows),
        "coincident_samples": sum(simultaneous(r) for r in exact),
        "private_backlog_samples": len(backlogged), "fully_paired_samples": len(paired),
        "fully_paired_witness": witness(complete) if complete else None,
        "both_protocols": sum(mixed(r) for r in exact), "specific_witnesses": len(matches),
        "first_s": rows[0]["elapsed_s"], "last_s": rows[-1]["elapsed_s"],
        "max_gap_s": max((b["elapsed_s"]-a["elapsed_s"] for a,b in pairwise(rows)), default=None),
        "median_bracket_ms": median(intervals), "max_bracket_ms": max(intervals),
        "median_kernel_scan_ms": median(scans), "max_kernel_scan_ms": max(scans),
        "witness": witness(anchor) if anchor else None, "stable_occupancy": occupancy(exact),
        "all_endpoints_screen": maxima([screen(r[k]) for r in rows for k in ("first", "last")]),
        "all_stable_screen": maxima([screen(r["first"]) for r in exact]),
        "max_live_adapter_bytes": max(adapter(r["first"])["charged_bytes"] for r in exact) if exact else None,
        "largest_exchange_bytes": max(adapter(r["first"])["largest_exchange_bytes"] for r in exact) if exact else None,
        "counterexamples": failures, "stack_delta": stack,
        "valid": bool(exact) and (bool(matches) or phase == "sustained") and not failures,
    }


def private_response(row):
    """Reconcile the response-only stall in the fixed inline/pipe controls."""
    if not coherent(row):
        raise ValueError("cannot reconcile moving queues")
    state = row["first"]
    app = adapter(state)
    if app["upload_credit_bytes"] or app["unmatched_edge_app"] != [0, 0]:
        raise ValueError("expected paired downloads only")
    engine = state["engine"]["bytes"]
    tls = state["tls"]["bytes"]
    queues = row["kernel"]
    # TX includes sent bytes waiting for ACK. Only its unsent subset
    # is disjoint from the downstream unread range. Socket allocation is
    # another view of those bytes. Do not add it to occupancy.
    components = {
        "app_tcp_unsent": queues["managed_app:app"][3],
        "engine_tcp_unread": queues["managed_app:engine"][1],
        "engine_plain_pending": engine["browser_plain_write_backlog"][0],
        "engine_tls_bio": engine["browser_bio_output"][0],
        "engine_selector": engine["browser_selector_write_buffer"][0],
        "engine_tcp_unsent": queues["browser_backhaul:engine"][3],
        "edge_tcp_unread": queues["browser_backhaul:edge"][1],
        "edge_tls_raw": tls["client_raw_input"][0],
        "edge_tls_plain": tls["client_plain_input"][0],
    }
    visible = sum(components.values())
    return {"ranges": components, "visible_bytes": visible, "credit_payload_bytes": app["response_credit_bytes"],
            "residual_bytes": visible - app["response_credit_bytes"]}
