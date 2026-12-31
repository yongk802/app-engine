# Locate remaining CPU cost on the private delivery paths

After the [confirmation](2026-12-31-http3-delivery-confirmation.md),
use the measured process split to estimate how far edge-only savings
could go if engine CPU held fixed. In the fresh H3 metadata comparison,
engine CPU alone exceeded 1.10 times all of nginx plus Uvicorn in every
paired block. Fresh private handshakes are mandatory under the current
binding. Keep that constraint. Do not share private sockets between
frontends, cache payloads or permissions, permit retries, change TLS
or increase buffers.

## Diagnostic design

Profile only the opt-in worker candidate with strict timing, Go 1.27.5
and the same Python, fixture and M4 Max as the conventional trial.
Use the original conventional client on H1 and H2, and the local H3
client from this revision for verified H3. Run everything on IPv4
loopback with no added impairment. Enable UDP only in explicit H3
launches and do not advertise. Keep the usual authenticated backhaul,
edge and worker limits. Every launch uses a new server pair and test
certificates. Never touch a live daemon or keep a raw process log.

Collect CPU profiles only in a tagged Go test executable. Use Go's
runtime sampling without a profiling listener. Include startup and
shutdown. Keep only numeric samples classified by a fixed set of
stack predicates, digests and verified driver receipts. The private
profile and all temporary data expire with the owning scratch
directory. Capture neither source contents nor runtime arguments.
Record totals, unknown samples and overlapping counts for private
reads, front writes, flush paths, system calls, runtime scheduling and
GC, TLS and crypto, handshakes, H2, QUIC and HTTP/3, and lease handling.
One sample can meet several predicates. Report overlaps explicitly.
Stack presence cannot establish how much CPU is removable.

First verify each protocol on a warm file and a warm metadata read
with 32 requests and four primes each. Check the private profile
format, wire behavior, file worker, connection accounting and resource
cleanup. The short probes carry no timing claim and may have no
samples. Then run two passes in forward and exact reverse order.
Within each protocol in H1, H2, H3 order run a warm 1 MiB JSON, warm
1 MiB file, warm engine identity and fresh engine identity. Use 2,048
requests per large cell, 8,192 for warm identity and 1,024 for fresh
identity, with four clients and four additional primes per warm case.
No concurrent timing runs. Preserve partial results on failure and
stop on bad work, policy, resource accounting, unexpected data,
mismatched inputs or cleanup failure. Never pool incomplete runs.

## Decision

Each protocol and case requires at least 100 combined samples and a
symbol in at least 90% of sampled stacks to justify a follow-up from
sampling. Retain others as inconclusive. Inspect flush and handshake
paths separately. Look for a concrete safe way to reduce repeated
work when the corresponding stack appears in at least 5% of samples
in both passes. Check for overlap with unavoidable I/O before choosing
an experiment. If either stack falls below that threshold, retain any
other findings as leads only. No timing result under profiling counts
as a performance win. Any subsequent treatment requires its own
predeclared, matched and uninstrumented comparison. No release decision,
activation or change to historical evidence or frozen gates follows
from this profile.
