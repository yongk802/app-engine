#!/usr/bin/env python3
"""Pool serial loopback pressure cancellations by protocol and TCP policy."""
import argparse
import gzip
import json
import re
from contextlib import contextmanager, nullcontext
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory

import http3_private_backhaul as tcp
import summarize_http3_private_tcp as matched
from http3_dispatch_analysis import require
from summarize_http3_dispatch import joint

EXTRA = ("probe-on-2", "probe-off-2", "probe-off-3", "probe-on-3", "probe-on-4", "probe-off-4")
SERIES = matched.REPEATS + EXTRA
SUFFIX = ".records.jsonl.gz"
NAME = re.compile(r"[a-z0-9-]{1,96}\.jsonl?")
MAX_BYTES = 128 << 20


def pack(path, target):
    """Keep the original JSON bytes, with one file per line, in lexical order."""
    files = sorted(path.iterdir())
    require(files and all(NAME.fullmatch(p.name) and p.is_file() and not p.is_symlink() for p in files),
            "unexpected input file")
    with target.open("xb") as out, gzip.GzipFile(filename="", mode="wb", fileobj=out, mtime=0) as compressed:
        for p in files:
            compressed.write((json.dumps([p.name, p.read_bytes().decode()]) + "\n").encode())
    with restore(target) as restored:
        require([p.name for p in files] == sorted(p.name for p in restored.iterdir())
                and all(p.read_bytes() == (restored/p.name).read_bytes() for p in files), "archive mismatch")


@contextmanager
def restore(file):
    require(file.is_file() and not file.is_symlink(), "expected a regular archive")
    with TemporaryDirectory() as folder, gzip.open(file, "rb") as stream:
        path = Path(folder)
        previous = ""
        remaining = MAX_BYTES
        while line := stream.readline(min(remaining, 16 << 20) + 1):
            remaining -= len(line)
            require(remaining >= 0 and len(line) <= 16 << 20 and line.endswith(b"\n"), "oversized or incomplete record")
            record = json.loads(line)
            require(isinstance(record, list) and len(record) == 2 and all(isinstance(v, str) for v in record),
                    "malformed archive")
            name, text = record
            require(NAME.fullmatch(name) and name > previous, "invalid name or record order")
            with (path/name).open("xb") as output:
                output.write(text.encode())
            previous = name
        require(previous, "empty archive")
        yield path


def pool(groups):
    require([len(g) for g in groups] == [33, 57, 57, 57], "incomplete observation group")
    for group in groups:
        tcp.totals(group)  # Only compare monotonic stamps from the same guest.
    samples = [sample for group in groups for sample in group]
    index = ceil(95 * len(samples) / 100) - 1
    within = all(sorted(s[k] for s in samples)[index] <= 100_000_000 for k in ("producer", "confirmed"))
    return {**tcp.describe(samples), "within_100_ms_p95": within}


def compare(root):
    original = root.with_name(root.name.removesuffix("-cancellation"))
    require({p.name for p in root.iterdir()} == {k+SUFFIX for k in EXTRA}, "unexpected archive set")
    reference = matched.read(original.with_suffix(".json"))["trials"]
    first = reference["cancel-control"]
    fields = ("workload", "environment", "build", "certificate", "fixture_sha256", "credit_fixture_sha256")
    groups = {mode: {"h2": [], "h3": []} for mode in ("private", "private-control")}
    trials = {}
    last = 0
    for name in SERIES:
        enabled = name == "cancel-on" or "-on-" in name
        mode = "private" if enabled else "private-control"
        count = 32 if name in matched.REPEATS else 56
        archive = root/(name + SUFFIX)
        source = nullcontext(original/name) if name in matched.REPEATS else restore(archive)
        with source as path:
            row = matched.replay(path, enabled=enabled, count=count, full=False, revision=matched.REVISION)
            traces = tcp.samples(path, count)
        require(all(row[k] == first[k] for k in fields) and not row.get("direct_scan_calibration")
                and row["isolation"] == {**first["isolation"], "profile": mode}, "incompatible trials")
        require(row["interval"]["start_ns"] > last, "out of order trial")
        last = row["interval"]["end_ns"]
        if name in matched.REPEATS:
            require(row["raw_file_sha256"] == reference[name]["raw_file_sha256"], "different initial observations")
        groups[mode]["h2"].append(traces[::2])
        groups[mode]["h3"].append(traces[1::2])
        trials[name] = {k: row[k] for k in (
            "serial", "checks", "failed_checks", "outcomes", "interval", "release", "tcp_nodelay",
        )}
        if name in EXTRA:
            trials[name]["archive_sha256"] = joint.digest(archive)
    results = {mode: {lane: pool(samples) for lane, samples in lanes.items()} for mode, lanes in groups.items()}
    clean = all(not r["failed_checks"] for r in trials.values())
    within = {mode: all(row["within_100_ms_p95"] for row in lanes.values()) for mode, lanes in results.items()}
    return {
        "revision": matched.REVISION, "order": SERIES, "matched_summary_sha256": joint.digest(original.with_suffix(".json")),
        "trials": trials, "timing": results, "all_preflight_and_smoke_checks": clean,
        "within_100_ms_p95": within,
        "enabled_loopback_check": "PASS" if clean and within["private"] else "FAIL",
        "profile": "serial pressure only, H2 loopback and H3 loopback with every 200th datagram dropped per direction",
        "primary_impairment_tested": False, "release": "BLOCKED", "go_enabled_by_default": False,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--pack", type=Path, help="pack one new raw guest directory and compare bytes")
    args = parser.parse_args()
    if args.pack:
        require(args.pack.name in EXTRA, "unexpected guest name")
        pack(args.pack, args.root / (args.pack.name + SUFFIX))
    else:
        report = compare(args.root)
        print(json.dumps(report, sort_keys=True, indent=2))
        raise SystemExit(0 if report["enabled_loopback_check"] == "PASS" else 1)
