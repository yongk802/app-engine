"""Reduce a local Go CPU profile to fixed stack predicates. Never export symbols."""
from __future__ import annotations

import re
from collections import Counter

from http3_static_cells import integer, require

# Overlapping, inclusive predicates. A stack can show both a syscall and
# the kind of operation that reached it. Don't add these percentages.
PATTERNS = {
    "symbol": r"^(?!\?\?|runtime\._(?:External|Lost)|unknown\b)\S+\.",
    "proxy_flush": r"(\.staticWriter\.FlushError|http\.\(\*ResponseController\)\.Flush|"
                   r"httputil\.\(\*maxLatencyWriter\)\.delayedFlush)$",
    "any_flush": r"\.(?:[fF]lush(?:Error|Frame|Locked)?|delayedFlush)$",
    "private_read": r"\.(?:\(\*(?:staticBody|readResponse|persistConn)\)\.(?:Read|readLoop)|altSvcFilteredBody\.Read)$",
    "front_write": r"\.(?:staticWriter|edgeResponse)\.Write$",
    "proxy_copy": r"httputil\.\(\*ReverseProxy\)\.copy(?:Buffer|Response)$",
    "read_lease": r"\.\(\*readLeases\)\.(?:borrow|release|send|retire)$",
    "handshake": r"crypto/tls\..*[hH]andshake|quic-go/.*\..*Handshake|crypto/x509\.\(\*Certificate\)\.Verify$",
    "tls": r"^crypto/tls\.",
    "crypto": r"^(?:crypto/(?!tls\.)|golang\.org/x/crypto/|vendor/golang\.org/x/crypto/)",
    "h2": r"^net/http\..*http2|golang\.org/x/net/http2",
    "quic": r"github\.com/quic-go/quic-go[./]",
    "h3": r"github\.com/quic-go/quic-go/http3\.",
    "syscall": r"^(?:syscall\.|internal/(?:runtime/)?syscall|runtime\.(?:kevent|syscall|read|write|libcCall))",
    "net_io": r"^(?:internal/poll\.\(\*FD\)|net\.\(\*(?:netFD|conn|UDPConn|TCPConn)\))\.(?:[Rr]ead|[Ww]rite)",
    "schedule": r"^runtime\.(?:schedule|findRunnable|park_m|mcall|wakep|startm|stopm|handoffp|futex|sema|netpoll)",
    "gc": r"^runtime\.(?:gc[A-Z]|mallocgc|scanobject|greyobject|sweep|markroot|newobject|makeslice)",
    "copy": r"^runtime\.(?:memmove|memclr|slicecopy|typedslicecopy)",
}
RULES = tuple(re.compile(value).search for value in PATTERNS.values())
LOCATION = re.compile(r"^\s*(\d+): 0x[0-9a-fA-F]+(?: M=\d+)?(?: \[F\])?(?:\s+(.*))?$")


def _classify(lines, rules=RULES):
    locations = {}
    current = None
    for line in lines:
        first = LOCATION.fullmatch(line)
        if first:
            current = int(first[1])
            require(current > 0 and current not in locations)
            locations[current] = 0
            symbol = first[2] or ""
        else:
            require(current is not None and line.startswith("             "))
            symbol = line.strip()
        if symbol:
            name = symbol.split()[0]
            locations[current] |= sum(1 << i for i, rule in enumerate(rules) if rule(name))
    return locations


def parse(raw, *, rules=RULES):
    require(isinstance(raw, str) and 0 < len(raw) <= 24 << 20)
    header, samples = raw.split("\nSamples:\n")
    require("PeriodType: cpu nanoseconds" in header and "Period: 10000000" in header.splitlines())
    samples, locations = samples.split("\nLocations\n")
    locations = locations.splitlines()
    masks = _classify(locations[:locations.index("Mappings")], rules)
    fields, *lines = samples.splitlines()
    require(fields.replace("[dflt]", "").split() == ["samples/count", "cpu/nanoseconds"])
    histogram = Counter()
    for line in lines:
        left, right = line.split(":")
        n, ns = map(int, left.split())
        require(n > 0 and ns == n * 10_000_000)
        mask = 0
        for number in right.split():
            require(number.isdecimal() and int(number) in masks)
            mask |= masks[int(number)]
        histogram[mask] += n
    return [[mask, count] for mask, count in sorted(histogram.items())]


def counts(rows, *, patterns=PATTERNS):
    require(type(rows) is list)
    last = -1
    totals = dict.fromkeys(("samples", *patterns), 0)
    for row in rows:
        require(type(row) is list and len(row) == 2)
        mask, n = row
        require(integer(mask) and last < mask < 1 << len(patterns) and integer(n, 1))
        last = mask
        totals["samples"] += n
        for i, field in enumerate(patterns):
            if mask & (1 << i):
                totals[field] += n
    return totals


def aggregate(passes):
    require(len(passes) == 2 and all(set(p) == set(passes[0]) for p in passes))
    combined = {k: sum(p[k] for p in passes) for k in passes[0]}
    power = combined["samples"] >= 100 and all(p["samples"] > 0 for p in passes)
    usable = power and combined["symbol"] * 10 >= 9 * combined["samples"]
    review = [key for key in ("proxy_flush", "handshake")
              if usable and all(p[key] * 20 >= p["samples"] for p in passes)]
    return {"counts": combined, "usable": usable, "review": review}
