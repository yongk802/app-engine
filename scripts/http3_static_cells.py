"""Protocol, workload and measurement invariants for conventional request cells."""
from __future__ import annotations

import hashlib
import itertools
import json
import random

WORKLOADS = ("small_json", "large_json", "file_download")
WIRE = {"plain": ("HTTP/1.1", ""), "h1": ("HTTP/1.1", "http/1.1"), "h2": ("HTTP/2.0", "h2")}
DELIVERY_WIRE = {**WIRE, "h3": ("HTTP/3.0", "h3")}
REASONS = frozenset(("deadline", "timeout", "request", "transport", "tls", "protocol", "status",
                     "encoding", "body", "close", "connection"))
SIZE = 1 << 20
VERSION = "0.3.6"


def _expected(data):
    return len(data), hashlib.sha256(data).hexdigest()


PAYLOADS = {
    "small_json": _expected(b'{"name":"app-engine","version":"' + VERSION.encode() + b'"}'),
    "large_json": _expected(b'{"data":"' + b"x" * (SIZE - 11) + b'"}'),
    "file_download": _expected(b"\xa5" * SIZE),
}


def require(ok):
    if not ok:
        raise ValueError("unverified conventional reference observation")


def integer(n, minimum=0):
    return type(n) is int and minimum <= n < 1 << 63


def schedule(number, control):
    require(integer(number, 1) and number <= 24 and type(control) is bool)
    rng = random.Random(20261222 + number)
    cells = {}
    for protocol in WIRE:
        rows = [dict(protocol=protocol, workers=w, mode=m, workload=task)
                for w, m, task in itertools.product((1, 4, 16), ("warm", "fresh"), WORKLOADS)]
        rng.shuffle(rows)
        cells[protocol] = rows
    arms = (("direct_a", "nginx_a", "direct_b", "nginx_b") if control else
            ("direct_a", "nginx_a", "default", "tcp_only", "hidden_h3"))
    if not number % 2:
        arms = tuple(reversed(arms))
    return [dict(arm=arm, cells=[dict(c) for c in (
        cells["plain"] if arm.startswith("direct_") or arm == "default" else cells["h1"] + cells["h2"]
    )]) for arm in arms]


def _unique(pairs):
    obj = dict(pairs)
    require(len(pairs) == len(obj))
    return obj


def _reject(_):
    raise ValueError("invalid number")


def decode(data, limit):
    require(len(data) <= limit and data.endswith(b"\n") and data.count(b"\n") == 1)
    obj = json.loads(data.decode("ascii"), object_pairs_hook=_unique,
                     parse_float=_reject, parse_constant=_reject)
    require(type(obj) is dict)
    return obj


_TIMES = ("latency_ns", "ttfb_ns", "connect_ns", "handshake_ns")
_NUMBERS = ("worker", "dials", "handshakes", "bytes", "status", *_TIMES)
_FIELDS = {*_NUMBERS, "http", "alpn", "tls", "group", "cipher", "resumed", "reused", "error"}
_PROFILE = {"protocol", "mode", "workload", "workers"}
_RESULT = {*_PROFILE, "event", "requests", "expected_bytes", "expected_sha256", "elapsed_ns",
           "successes", "errors", "samples", "warmups"}


def check_profile(spec, n, *, allow_h3=False):
    wire = DELIVERY_WIRE if allow_h3 else WIRE
    require(spec.keys() == _PROFILE and spec["protocol"] in wire and spec["workload"] in WORKLOADS)
    require(spec["mode"] in ("fresh", "warm") and integer(spec["workers"]) and spec["workers"] in (1, 4, 16))
    require(integer(n, spec["workers"]) and n <= 10000)


def _check_row(row, index, spec, reuse, size):
    require(type(row) is dict and row.keys() == _FIELDS and all(integer(row[k]) for k in _NUMBERS))
    require(row["worker"] == index % spec["workers"] and 0 <= row["status"] <= 999)
    require(type(row["resumed"]) is bool and type(row["reused"]) is bool and type(row["error"]) is str)
    if row["error"]:
        require(row["error"] in REASONS)
        return
    protocol = spec["protocol"]
    tls = protocol != "plain"
    require(row["status"] == 200 and row["bytes"] == size and not row["resumed"])
    require((row["http"], row["alpn"]) == DELIVERY_WIRE[protocol])
    require((row["tls"], row["group"], row["cipher"]) == (
        ("TLS1.3", "X25519MLKEM768", "TLS_AES_128_GCM_SHA256") if tls else ("", "", "")))
    require(row["reused"] == reuse and row["dials"] == int(not reuse))
    require(row["handshakes"] == int(tls and not reuse))
    require((row["connect_ns"] > 0) == (not reuse) and (row["handshake_ns"] > 0) == (tls and not reuse))
    require(row["connect_ns"] + row["handshake_ns"] < row["ttfb_ns"] <= row["latency_ns"])


def _stats(values):
    ordered = sorted(values)
    n = len(values)
    return {name + "_ns": ordered[(n * rank + 999) // 1000 - 1] if n >= minimum else None
            for name, rank, minimum in [("p50", 500, 1), ("p95", 950, 200), ("p99", 990, 1000), ("p999", 999, 10000)]}


def compact(spec, n, report, *, allow_h3=False):
    """Retain every measured timing in request order and allowlist error details."""
    check_profile(spec, n, allow_h3=allow_h3)
    require(type(report) is dict and report.keys() == _RESULT and report["event"] == "result")
    require(all(report[k] == value for k, value in spec.items()))
    require(all(integer(report[k]) for k in ("requests", "workers", "successes", "errors", "expected_bytes", "elapsed_ns")))
    size, digest = PAYLOADS[spec["workload"]]
    require((report["expected_bytes"], report["expected_sha256"]) == (size, digest))
    warm = spec["mode"] == "warm"
    primes, rows = report["warmups"], report["samples"]
    require(type(primes) is list and len(primes) == (spec["workers"] if warm else 0))
    require(type(rows) is list and report["requests"] == n)
    out = {**spec, "n": n, "expected_bytes": size, "expected_sha256": digest}
    for i, row in enumerate(primes):
        _check_row(row, i, spec, False, size)
    prime_errors = sum(bool(r["error"]) for r in primes)
    out["primes"] = [{k: row[k] for k in (*_NUMBERS, "error")} for row in primes]
    require(len(rows) == (0 if prime_errors else n))
    failures, values = [], []
    for i, row in enumerate(rows):
        _check_row(row, i, spec, warm, size)
        if row["error"]:
            failures.append({"index": i, "reason": row["error"], "status": row["status"]})
        else:
            values.append(row["latency_ns"])
    elapsed = report["elapsed_ns"]
    require(report["successes"] == len(values) and report["errors"] == len(failures))
    require((not rows and elapsed == 0) or (rows and 0 < elapsed and max(r["latency_ns"] for r in rows) <= elapsed))
    for field in _TIMES:
        out[field] = [r[field] for r in rows]
    return {**out, "successes": len(values), "errors": len(failures), "failures": failures, "issued": len(rows),
            "prime_errors": prime_errors, "dials": sum(r["dials"] for r in rows),
            "handshakes": sum(r["handshakes"] for r in rows), "reused": sum(r["reused"] for r in rows),
            "resumed": sum(r["resumed"] for r in rows), "elapsed_ns": elapsed,
            "http": DELIVERY_WIRE[spec["protocol"]][0] if values else None,
            "alpn": DELIVERY_WIRE[spec["protocol"]][1] if values else None,
            "tls": {"version": "TLS1.3", "group": "X25519MLKEM768", "cipher": "TLS_AES_128_GCM_SHA256"}
            if values and spec["protocol"] != "plain" else None,
            "rps": len(values) * 1_000_000_000 / elapsed if elapsed else None, **_stats(values)}
