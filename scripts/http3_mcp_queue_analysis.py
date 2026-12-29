"""Replay bounded gateway and engine callbacks without borrowing bytes between instants."""
import json
import sys
from bisect import bisect_right
from collections import Counter
from itertools import groupby
from pathlib import Path

from http3_dispatch_analysis import NS, require, stats

sys.path.insert(0, str(Path(__file__).with_name("http3-buffer-lab")/"isolated"))
from mcp_gateway import MODULE_SHA256

ARMS = ("ordinary", "observed", "padded-observed", "padded")
OBSERVED = {"observed", "padded-observed"}
PADDED = {"padded", "padded-observed"}
SPOOL = ("directory", "private", "unprivileged", "empty", "root_private")
LIMIT = 256 * 1024


def profile_ok(cfg, arm, *, pilot):
    require(arm in ARMS, "unknown MCP queue profile")
    expected = {"observed": arm in OBSERVED, "padded": arm in PADDED, "version": 1 if pilot else 2}
    if arm in OBSERVED:
        expected["module_sha256"] = MODULE_SHA256
    if arm in PADDED and not pilot:
        expected["spool"] = dict.fromkeys(SPOOL, True)
    return json.dumps(cfg, sort_keys=True) == json.dumps(expected, sort_keys=True)


def request_size(index, padded):
    if padded and index % 4 == 0:
        return 144*1024
    rpc = {"jsonrpc": "2.0", "id": index+1, "method": "tools/list", "params": {}}
    return len(json.dumps(rpc, separators=(",", ":")).encode())


class Spans:
    """Only accept entire callbacks inside one successful call and one time window."""

    def __init__(self, calls, start, end, *, width=300*NS):
        self.calls, self.start, self.end, self.width = calls, start, end, width
        self.launches = [row[2] for row in calls]
        self.count = (end-start+width-1)//width

    def find(self, left, right):
        pos = bisect_right(self.launches, left)-1
        if pos < 0 or not self.start <= left < right <= self.end:
            return None
        call = self.calls[pos]
        i = (left-self.start)//self.width
        if call[4] != "ok" or right > min(call[3], self.start + (i+1)*self.width):
            return None
        return pos, i


def exchange_ok(rows, size, response_size):
    # Ignore rereads of the upstream response header and the spool offset.
    # The terminal log callback proves HTTP completion, not socket closure.
    if [k for k, _ in groupby(r[2] for r in rows)] != [1, 2, 3, 4]:
        return False
    phases = Counter(r[2] for r in rows)
    return (phases[2] == phases[4] == 1
            and all(r[4] == size and r[3] == (0 if r[2] == 1 else 200)
                    and r[8] and (r[2] != 2 or r[9]) for r in rows)
            and sum(sum(r[7][:2]) for r in rows if r[2] == 1) == size
            and sum(sum(r[7][:2]) for r in rows if r[2] == 3) == response_size)


def numbers(items, count):
    return isinstance(items, list) and len(items) == count and all(type(n) is int and 0 <= n < 2**63 for n in items)


def validate_side(side):
    require(isinstance(side, list) and len(side) in (0, 3), "invalid gateway leg")
    if side:
        left, tls, right = side
        require(numbers(left, 9) and numbers(right, 9) and numbers(tls, 5)
                and tls[2] in (0, 1) and (not tls[1] or tls[2]), "invalid gateway counters")


def validate_gateway(row):
    require(isinstance(row, list) and len(row) == 10 and numbers(row[:7], 7) and numbers(row[7], 3),
            "incorrect gateway event")
    require(1 <= row[2] <= 4 and 0 < row[1] and 0 < row[4]
            and (row[2] == 2 or row[9] == []), "unexpected gateway callback")
    for side in row[8:]:
        validate_side(side)


def validate_engine(row):
    require(isinstance(row, list) and len(row) == 7 and numbers(row[:3], 3)
            and numbers(row[3], 6) and sum(row[3][:4]) == row[3][4], "incorrect engine event")
    for state in (row[4], row[6]):
        require(state is None or (numbers(state, 7) and state[0] >= state[1] and state[6] >= row[3][4]),
                "invalid engine queue snapshot")
    readings = row[5]
    require(isinstance(readings, list) and len(readings) in (0, 1, 3), "incomplete kernel readings")
    if readings:
        require(numbers(readings[0], 9) and (readings[0][0] == 1) == (len(readings) == 3),
                "invalid direct reading")
    if len(readings) == 3:
        require(numbers(readings[2], 9) and (numbers(readings[1], 6)
                or (readings[1] == [] and readings[2][0] != 1)), "invalid exact reading")


def unseal(rows, *, gateway, pilot=False):
    limit = 65536 if gateway else 96000
    require(2 <= len(rows) <= limit+1 and numbers(rows[-1], 4), "missing observer seal")
    seal = rows[-1]
    require(seal[:2] == [0, len(rows)-1] and not seal[3] and (gateway or pilot or not seal[2]),
            "lost or truncated observer records")
    end = request_id = 0
    for index, row in enumerate(rows[:-1], 1):
        if gateway:
            validate_gateway(row)
            require(row[1] in (request_id, request_id+1), "gateway request sequence")
            request_id = row[1]
            start, stop = row[5:7]
        else:
            validate_engine(row)
            start, stop = row[1:3]
        require(row[0] == index and end <= start < stop, "out-of-order observer record")
        end = stop
    require(not gateway or request_id == seal[2], "missing gateway request")
    return rows[:-1]


def tcp_state(left, right, exact=None):
    if left[0] != 1 or left != right or (exact is not None and (not exact or exact[0] != 1)):
        return "moving"
    if left[3] != left[5] or left[3] > left[4] or (exact is not None and exact != left[:6]):
        return "disagree"
    return "stable"


def queue_excess(counters):
    # Both not-sent samples count for adverse evidence even if the TCP
    # queue drained between reads. Do not treat ACKs or page charges as payload.
    return max(counters[2], counters[3], counters[5]) > LIMIT


def classify(row):
    # Header hook observes upstream preread bytes. Input and response
    # filter chains belong to the public leg. File bytes are separate.
    side = row[9] if row[2] == 2 else row[8]
    if not side:
        return "absent"
    left, tls, right = side
    status = tcp_state(left, right)
    if status != "stable":
        return status
    if row[2] == 4 or not row[7][0]:
        return "no_memory"
    if not (tls[0] or tls[1]):
        return "no_tls"
    if not (left[2] or left[3]):
        return "no_backlog"
    return "overlap"


def engine_class(row):
    _, _, _, values, before, readings, after = row
    if not readings:
        return "absent"
    if len(readings) != 3:
        return "moving"
    left, exact, right = readings
    status = tcp_state(left, right, exact)
    if status != "stable":
        return status
    if before is None or after is None:
        return "contended"
    if before != after:
        return "ledger_changed"
    if not values[4]:
        return "no_tls"
    if not (left[2] or left[3]):
        return "no_backlog"
    if not (before[2] and before[3] and before[4]):
        return "no_managed"
    return "overlap" if before[5] else "paired_overlap"


TCP_FIELDS = ("state", "received", "unread", "unsent", "outq", "notsent", "rmem", "wmem", "drops")
TLS_FIELDS = ("nginx_staged", "openssl_ready", "has_pending", "bio_read", "bio_write")
ENGINE_FIELDS = ("bio_input", "bio_output", "read_pending", "write_backlog", "total", "selector")
PHASES = ("", "input", "upstream_header", "output", "log")


def spans_for(run):
    work = run["workload"]
    base = run["queue_survey"]["origin_ns"] + work["warmup_s"]*NS
    return Spans(run["mcp_discovery"]["rows"], base, base + work["measure_s"]*NS)


def update_max(target, names, values):
    for key, value in zip(names, values, strict=True):
        target[key] = max(target.get(key, 0), value)


def ingress(group):
    """Follow one non-pipelined JSON body from OpenSSL to nginx.

    A complete transfer here requires unchanged TCP counters at four
    fences and enough ready plaintext at the preceding callback.
    """
    totals = dict.fromkeys(("accounted", "handoffs", "verified", "changed", "disagree"), 0)
    prior = None
    last = 0
    for row in group:
        if row[2] != 1:
            break
        size = sum(row[7][:2])
        totals["accounted"] += size
        left, tls, right = row[8]
        ready = tls[1]
        arrived = totals["accounted"] + ready
        totals["disagree"] += int(not last <= arrived <= row[4])
        if size and prior and prior[1][1] >= size:
            if prior[0] == prior[2] == left == right and tcp_state(left, right) == "stable":
                totals["handoffs"] += 1
                if prior[1][1] - ready == size:
                    totals["verified"] += size
                else:
                    totals["disagree"] += 1
            else:
                totals["changed"] += 1
        prior, last = row[8], arrived
    return totals


def gateway_report(run, events):
    spans = spans_for(run)
    padded = run["mcp_queue_profile"]["padded"]
    groups = [list(items) for _, items in groupby(events, key=lambda r: r[1])]
    launched = [(i, call) for i, call in enumerate(spans.calls) if call[4] != "missed"]
    origin = run["mcp_discovery"]["origin_ns"]
    traffic = [group for group in groups if group[0][5] >= origin]
    report = {"events": len(events), "requests": len(groups), "preflight": len(groups)-len(traffic),
              "http_status": dict(Counter(str(g[-1][3]) for g in traffic))}
    reasons, durations = Counter(), []
    hits = [0]*spans.count
    windows = [set() for _ in hits]
    by_leg, by_shape, peaks = Counter(), Counter(), {}
    continuity = Counter()
    bad = len(traffic) != len(launched)
    matches = eligible = 0
    peak = None
    for (slot, call), group in zip(launched, traffic):
        length = request_size(slot, padded)
        ok = (call[4] == "ok" and all(call[2] <= r[5] < r[6] <= call[3] for r in group if r[2] != 4)
              and exchange_ok(group, length, call[5]))
        bad |= not ok
        matches += int(ok)
        if not ok or spans.find(call[2], call[3]) is None:
            continue
        eligible += 1
        continuity.update(ingress(group))
        for row in group:
            bracket = spans.find(row[5], row[6])
            if bracket is None or bracket[0] != slot:
                reasons["outside_call"] += 1
                continue
            window = bracket[1]
            durations.append(row[6]-row[5])
            phase = PHASES[row[2]]
            update_max(peaks.setdefault(phase, {}), ("memory", "file", "spooled"), row[7])
            for name, side in zip(("front", "back"), row[8:], strict=True):
                if side:
                    p = peaks.setdefault(name, {})
                    update_max(p, TLS_FIELDS, side[1])
                    for counters in (side[0], side[2]):
                        update_max(p, TCP_FIELDS[2:], counters[2:])
            result = classify(row)
            reasons[result] += 1
            if result != "overlap":
                continue
            hits[window] += 1
            windows[window].add(slot)
            by_leg[phase] += 1
            by_shape["large" if length == 144*1024 else "ordinary"] += 1
            if row[2] == 1 and row[8][1][1] and row[8][0][2]:
                # Distinct inbound ranges at one point. No socket memory charge,
                # temp-file offset, pending ACKs, or repeated counters added.
                tcp, tls, _ = row[8]
                value = row[7][0] + tls[1] + tcp[2]
                if peak is None or value > peak["bytes"]:
                    peak = {"bytes": value, "nginx": row[7][0], "openssl_ready": tls[1],
                            "unread": tcp[2], "slot": slot, "sample": row[0], "duration_ns": row[6]-row[5]}
    all_sides = [s for row in events for s in row[8:] if s]
    disagreements = sum(tcp_state(s[0], s[2]) == "disagree" for s in all_sides)
    over = sum(any(queue_excess(raw) for raw in (s[0], s[2])) or max(s[1]) > LIMIT
               for s in all_sides)
    over += sum(max(row[7]) > LIMIT for row in events)
    return report | {
        "exchanges_ok": not bad and matches == len(spans.calls), "exchanges": matches,
        "eligible_calls": eligible, "observed_peaks": peaks,
        "plaintext_transfers": dict(continuity),
        "overlaps": hits, "distinct_calls": list(map(len, windows)), "overlap_by_phase": dict(by_leg),
        "overlap_by_shape": dict(by_shape), "reasons": dict(reasons), "bracket_ms": stats(durations),
        "max_simultaneous_ingress": peak, "counter_disagreements": disagreements, "over_limit": over,
        "max_drop_counter": max((max(s[0][-1], s[2][-1]) for s in all_sides), default=0),
    }


def engine_report(run, events):
    spans = spans_for(run)
    q = run["queue_changes"]
    gauge = q["final"]["gauges"][q["gauges"].index("mcp_tls_total")]
    counts, reasons, durations = Counter(), Counter(), []
    hits, paired, windows = [0]*spans.count, [0]*spans.count, [set() for _ in range(spans.count)]
    comparisons, positive = [Counter() for _ in hits], [set() for _ in hits]
    previous = added = removed = other_owners = 0
    peak = None
    peak_levels = {}
    by_shape, drops = Counter(), Counter()
    for row in events:
        seq, start, end, values, left, kernel, right = row
        result = engine_class(row)
        counts[result] += 1
        # Serial discovery is the intended workload. If an older connection
        # is still draining, these scalar deltas need not match owner deltas.
        added += max(0, values[4]-previous)
        removed += max(0, previous-values[4])
        previous = values[4]
        other_owners += int(any(s is not None and s[6] > values[4] for s in (left, right)))
        counts["lookup_races"] += int(len(kernel) == 3 and not kernel[1])
        counts["over_limit"] += int(max(values) > LIMIT or any(queue_excess(k) for k in kernel if k))
        for counters in kernel:
            if len(counters) == 9:
                drops[counters[-1]] += 1
        bracket = spans.find(start, end)
        if bracket is None:
            continue
        slot, i = bracket
        durations.append(end-start)
        reasons[result] += 1
        if result not in ("absent", "moving", "disagree"):
            comparisons[i][slot] += 1
            if values[4]:
                positive[i].add(slot)
        update_max(peak_levels, ENGINE_FIELDS, values)
        if result not in ("paired_overlap", "overlap"):
            continue
        hits[i] += 1
        paired[i] += int(result == "paired_overlap")
        windows[i].add(slot)
        shape = "large" if request_size(slot, run["mcp_queue_profile"]["padded"]) == 144*1024 else "ordinary"
        by_shape[shape] += 1
        # Never sum protocol charges and kernel memory. Retain the complete
        # event with the largest private application queue as an example.
        if peak is None or kernel[0][2]+kernel[0][3] > peak["unread"]+peak["unsent"]:
            peak = {"slot": slot, "sample": seq, "duration_ns": end-start, "fully_paired": not left[5],
                    "charged": left[2], "tls": values[4], "unread": kernel[0][2], "unsent": kernel[0][3]}
    expected = [set() for _ in hits]
    for call in spans.calls:
        match = spans.find(call[2], call[3])
        if match is not None:
            expected[match[1]].add(match[0])
    missing = [len(want-set(got)) for want, got in zip(expected, comparisons, strict=True)]
    absent = [len(want-got) for want, got in zip(expected, positive, strict=True)]
    return {
        "events": len(events), "expected_events": gauge[2], "observed_peaks": peak_levels,
        "serial_deltas": {"added": added, "removed": removed, "other_owner_seen": other_owners,
                          "added_residual": gauge[3]-added, "removed_residual": gauge[4]-removed},
        "transitions_ok": len(events) == gauge[2] and gauge[0] == 0 and gauge[3] == gauge[4]
        and max(e[3][4] for e in events) == gauge[6],
        "exact_agreement": not counts["disagree"] and all(comparisons),
        "call_coverage": (sum(map(len, expected)) == run["workload"]["measure_s"]
                          and not any(missing) and not any(absent)),
        "exact_reads": [sum(c.values()) for c in comparisons], "compared_calls": list(map(len, comparisons)),
        "minimum_per_compared_call": [min(c.values(), default=0) for c in comparisons],
        "missing_exact_calls": missing, "missing_positive_tls_calls": absent,
        "all_events": dict(counts), "inside_call": dict(reasons),
        "max_drop_counter": max(drops, default=0), "positive_drop_reads": sum(n for d, n in drops.items() if d),
        "overlaps": hits, "paired": paired, "distinct_calls": list(map(len, windows)),
        "overlap_by_shape": dict(by_shape), "example": peak, "bracket_ms": stats(durations),
    }
