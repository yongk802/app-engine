"""Fixed numeric delivery counters and request accounting for both private labs."""
import http3_static_cells as cells
from http3_static_cells import integer, require

ATTEMPTS = {"assigned_new", "dial_with_reuse", "request_writes", "request_errors"}
BATCH = "appengine_staticbatch"
LEASE = "appengine_staticlease"
BUILDS = {"stock": (), "batch": (BATCH,), "lease": (LEASE,), "both": (BATCH, LEASE)}
PRIVATE = {"dials", "hits", "peak_idle", "idle", "active", "idle_limit", "remaining_sockets"}
STATIC = {"static_probes", "static_confirmed", "static_batched"}
PROFILE = "appengine_deliveryprofile"
METER = set(("transfers responses response_errors verified_hybrid transport_reuse dials dial_errors "
             "tls_starts tls_ok tls_ns tls_errors reads read_bytes reads_le_4096 read_errors writes "
             "write_bytes writes_le_4096 write_errors flushes flush_errors").split())
SIZES = {"receive_window_per_connection_bytes": 384 << 10, "receive_window_per_stream_bytes": 128 << 10,
         "max_request_streams_per_connection": 16, "upload_chunk_bytes": 32768, "response_copy_chunk_bytes": 32768}
LIMITS = {"connections": 32, "exchanges": 64}
LOANS = {"response_buffers_idle", "response_buffers_allocated"}


def verified_counters(line, instrumented, treatment, *, allow_late=False, identity=False):
    row = cells.decode(line, 16384)
    require(not identity or treatment == "both")
    groups = {k: {"active", "limit", "peak", "refused"} for k in LIMITS}
    if instrumented:
        groups["delivery"] = METER | ATTEMPTS | (STATIC if BUILDS[treatment] else set())
    if LEASE in BUILDS[treatment]:
        groups["private_reads"] = PRIVATE
        if identity:
            groups["private_reads"] = PRIVATE | {"identity_dials", "identity_hits", "late_identity_fresh"}
        if allow_late and not instrumented and "late_empty_fresh" in row["private_reads"]:
            require(integer(row["private_reads"]["late_empty_fresh"], 1))
            groups["private_reads"] = groups["private_reads"] | {"late_empty_fresh"}
    scalars = LOANS | SIZES.keys()
    require(row.keys() == groups.keys() | scalars and all(integer(row[k]) for k in scalars))
    for key, fields in groups.items():
        require(type(row[key]) is dict and row[key].keys() == fields and all(integer(n) for n in row[key].values()))
    return row


def clean(row):
    if "private_reads" in row:
        reads = row["private_reads"]
        if (reads["idle_limit"] != 16 or reads["peak_idle"] > 16 or
                reads["idle"] or reads["active"] or reads["remaining_sockets"]):
            return False
    for key, limit in LIMITS.items():
        counts = row[key]
        if counts["limit"] != limit or counts["active"] or counts["refused"] or not 0 < counts["peak"] <= limit:
            return False
    return (all(row[k] == v for k, v in SIZES.items()) and
            0 < row["response_buffers_allocated"] == row["response_buffers_idle"] <= LIMITS["exchanges"])


def complete(cell):
    return (cell["issued"] == cell["successes"] == cell["n"] and not cell["prime_errors"] and
            not cell["errors"] and cell["exit"] == 0 and cell["cpu"]["valid"])


def assignments(m, leased, metadata):
    n = m["transfers"]
    if not m.keys() & ATTEMPTS:
        # Preserve the original result for earlier, already pinned evidence.
        return m["transport_reuse"] + m["dials"] + leased["hits"] == n
    if not ATTEMPTS <= m.keys() or m["request_errors"] or m["request_writes"] != n:
        return False
    # GotConn is reported on Transport dispatch. Direct ClientConn requests
    # instead have an explicit checkout. Count new assignments, not dials.
    races = m["dial_with_reuse"]
    return (races <= m["transport_reuse"] and (metadata or not m["transport_reuse"]) and
            m["assigned_new"] + m["transport_reuse"] + leased["hits"] + leased["dials"] == n and
            m["assigned_new"] + leased["dials"] + races == m["dials"])


def accounted(counter, result, treatment="stock"):
    if not clean(counter) or not complete(result):
        return False
    m = counter["delivery"]
    n = result["n"] + len(result["primes"])
    reads = {"hits": 0, "dials": 0}
    if BUILDS[treatment]:
        expected = 0 if result["workload"] == "small_json" else n
        if (m["static_probes"] != expected or m["static_confirmed"] != expected or
                m["static_batched"] != expected * int(BATCH in BUILDS[treatment])):
            return False
        if LEASE in BUILDS[treatment]:
            reads = counter["private_reads"]
            hits = reads["hits"]
            if hits + reads["dials"] != expected or (result["mode"] == "fresh" and hits):
                return False
            if expected and (reads["dials"] != m["dials"] or (result["mode"] == "warm" and not hits)):
                return False
    return (all(m[k] == 0 for k in METER if k.endswith("_errors")) and
            m["transfers"] == m["responses"] == m["verified_hybrid"] == n and
            0 < m["dials"] == m["tls_starts"] == m["tls_ok"] and m["tls_ns"] > 0 and
            assignments(m, reads, result["workload"] == "small_json") and
            m["read_bytes"] == m["write_bytes"] == result["expected_bytes"] * n and
            m["reads"] >= n and m["flushes"] >= m["writes"] >= n and
            m["reads_le_4096"] <= m["reads"] and m["writes_le_4096"] <= m["writes"])
