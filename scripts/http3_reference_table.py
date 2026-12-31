"""Render per-cell verdicts from the already verified 20-block reference records."""
from __future__ import annotations

from collections import defaultdict
from statistics import median

from http3_static_cells import require

GROUPS = {
    ("default", "plain"): "Conventional direct HTTP/1.1",
    ("tcp_only", "h1"): "Go TCP only, HTTPS/1.1",
    ("tcp_only", "h2"): "Go TCP only, HTTP/2",
    ("hidden_h3", "h1"): "Go with unadvertised UDP, HTTPS/1.1",
    ("hidden_h3", "h2"): "Go with unadvertised UDP, HTTP/2",
}
LABELS = {"small_json": "Engine JSON", "large_json": "1 MiB JSON", "file_download": "1 MiB file"}
METRICS = ("throughput", "p99", "cpu")
VERDICTS = ("PASS", "BLOCKED", "FAIL")


def valid(rows):
    return len(rows) == 20 and all(r["issued"] == r["successes"] == 1024 and not r["prime_errors"] for r in rows)


def absolute(rows, name):
    if not valid(rows):
        return None
    if name == "throughput":
        return median(r["rps"] for r in rows)
    if name == "p99":
        return median(r["p99_ns"] for r in rows) / 1e6
    if all(r["cpu"]["valid"] for r in rows):
        return median(r["cpu"]["cpu_ns"] / r["successes"] for r in rows) / 1e3
    return None


def describe(metric, left, right, name):
    status = metric["verdict"]
    require(status in VERDICTS)
    if metric["confidence_interval"] is None:
        return f"**{status}** / unavailable ({metric['samples']} pairs)"
    require(metric["samples"] == 20)
    lo, hi = metric["confidence_interval"]
    a, b = (absolute(group, name) for group in (left, right))
    require(a is not None and b is not None)
    precision = 0 if name == "throughput" else 3
    return (f"**{status}** {metric['median']:.3f} [{lo:.3f}, {hi:.3f}]"
            f"<br>{a:,.{precision}f} → {b:,.{precision}f}")


def tally(summary):
    groups = {}
    for key, title in GROUPS.items():
        rows = [r for r in summary["cells"] if (r["comparison_arm"], r["protocol"]) == key]
        require(len(rows) == 18)
        groups[title] = {name: [sum(r[name]["verdict"] == s for r in rows) for s in VERDICTS]
                         for name in METRICS}
    return groups


def context(rows):
    if not valid(rows):
        return ["unavailable"] * 8
    blocks, rss = [], []
    for row in rows:
        connect, tls = row["connect_ns"], row["handshake_ns"]
        first, finish = row["ttfb_ns"], row["latency_ns"]
        require(all(len(a) == 1024 for a in (connect, tls, first, finish)))
        other = [f - c - h for f, c, h in zip(first, connect, tls, strict=True)]
        body = [end - f for end, f in zip(finish, first, strict=True)]
        require(min(other) > 0 and min(body) >= 0)
        blocks.append([median(connect), median(tls), median(first), median(other), median(body),
                       row["p50_ns"], row["p95_ns"]])
        parts = row["cpu"]["processes"]
        rss.extend(sum(p[name] for p in parts.values()) for name in ("rss_before", "rss_after"))
    times = [f"{median(column) / 1e6:.3f}" for column in zip(*blocks, strict=True)]
    return [*times, f"{max(rss) / (1 << 20):.1f}"]


def context_lines(lookup):
    paths = {
        ("direct_a", "plain"): "Uvicorn incumbent",
        ("default", "plain"): "Uvicorn candidate",
        ("nginx_a", "h1"): "nginx H1",
        ("tcp_only", "h1"): "Go H1",
        ("hidden_h3", "h1"): "Go H1, UDP on",
        ("nginx_a", "h2"): "nginx H2",
        ("tcp_only", "h2"): "Go H2",
        ("hidden_h3", "h2"): "Go H2, UDP on",
    }
    lines = [
        "", "## Setup, delivery and resident memory at four clients", "",
        "The middle concurrency gives context for the full set of decisions above.",
        "Each time is in milliseconds. Take a median in each of the 20 blocks,",
        "then a median across blocks. Completion p50 and p95 instead use the",
        "registered nearest-rank percentile per block before the second step.",
        "The [client](../../scripts/http3-edge/cmd/cell-client/sample.go) reports",
        "its first read of body data, which includes initial body bytes and",
        "response checks. TCP and TLS use the client trace intervals. Zero",
        "for either setup phase means no such work on that exchange.", "",
        "Other is time to first data less those two intervals on the same",
        "request. It can include request construction, scheduling, forwarding,",
        "private TLS, app work and verification. Finish is the remaining time",
        "including body verification and close. The separate medians need not",
        "add to the total. None of these durations isolates the private handshake.", "",
        "RSS is the largest summed serving-process snapshot in MiB among the",
        "40 start and end observations per row. Pages may be shared. The samples",
        "can miss peaks and reflect earlier workloads on the same processes.",
        "They cannot quantify memory per connection or qualify sustained memory.",
    ]
    for workload, title in LABELS.items():
        lines += ["", "### Four clients, " + title, "",
                  "| Path | Mode | TCP | TLS | First data | Other | Finish | p50 | p95 | RSS |",
                  "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
        for (arm, proto), name in paths.items():
            for mode in ("warm", "fresh"):
                data = context(lookup[arm, proto, mode, workload, 4])
                lines.append("| " + " | ".join([name, mode, *data]) + " |")
    return lines


def table(cells, summary):
    require(summary["complete_blocks"] == 20 and not summary["partial"] and not summary["faults"]
            and len(cells) == 20 * 144 and len(summary["cells"]) == 90)
    counts = tally(summary)
    lines = [
        "# Conventional performance by workload",
        "",
        f"**P01 {summary['P01']} · P03 {summary['P03']}**. See the [reference series](http3-reference-series.md)",
        "for inputs, versions, repetition checks and gaps. All results use the",
        "standalone Apple Silicon lab on loopback. HTTP/3 traffic is outside",
        "these tables. The last two groups have UDP enabled with no advertisement.",
        "",
        "## Counts of decisions",
        "",
        "Each entry lists **pass / blocked / fail** counts for 18 matched cells.",
        "The [frozen gates](acceptance-gates.md) apply to each cell individually.",
        "",
        "| Candidate and client | Throughput | p99 latency | CPU per response |",
        "| --- | ---: | ---: | ---: |",
    ]
    for title, metrics in counts.items():
        values = [" / ".join(map(str, metrics[name])) for name in METRICS]
        lines.append("| " + " | ".join([title, *values]) + " |")
    lines += [
        "", "## Reading the cells", "",
        "The first line of each metric gives the decision, median paired ratio",
        "and 95% bootstrap interval. The second shows the two unpaired medians",
        "in natural units, incumbent → candidate. They need not divide to the",
        "paired estimate. Decisions use unrounded values. The throughput lower",
        "bound must reach 0.95. The p99 and CPU upper bounds must be at most",
        "1.10. A bound crossing its threshold leaves the cell blocked unless",
        "a failure independently decides it. P99.9 is unavailable for 1,024",
        "requests per arm per block. CPU covers the full serving stack.",
        "", "Plain HTTP compares direct Uvicorn builds. Secured rows compare",
        "nginx and the incumbent with the Go edge and candidate engine.",
        "Warm connections are reused. Fresh connections include establishment",
        "and the full TLS handshake when applicable.",
    ]
    lookup = defaultdict(list)
    for r in cells:
        lookup[(r["arm"], r["protocol"], r["mode"], r["workload"], r["workers"])].append(r)
    graded = {(r["comparison_arm"], r["protocol"], r["mode"], r["workload"], r["workers"]): r
              for r in summary["cells"]}
    require(len(graded) == 90)
    for (name, proto), title in GROUPS.items():
        lines += ["", "### " + title, "",
                  "| Connection | Workload | Clients | Responses/s | p99 ms | CPU µs |",
                  "| --- | --- | ---: | ---: | ---: | ---: |"]
        for mode in ("warm", "fresh"):
            for workload, label in LABELS.items():
                for workers in (1, 4, 16):
                    key = (proto, mode, workload, workers)
                    r = graded[(name, *key)]
                    left, right = lookup[(r["control_arm"], *key)], lookup[(name, *key)]
                    require(len(left) == len(right) == 20)
                    values = [describe(r[m], left, right, m) for m in METRICS]
                    lines.append("| " + " | ".join([mode.title(), label, str(workers), *values]) + " |")
    lines.extend(context_lines(lookup))
    return "\n".join(lines) + "\n"
