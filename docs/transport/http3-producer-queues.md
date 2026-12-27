# What happens when an app ignores backpressure?

**The pipe bounded the handoff. The worker still allocated the full response.**
Eight inline ASGI calls held 24 MiB of application input while readers stalled.
With the same producer behind a pipe, the eight kernel pipes filled to
128 KiB in total. The forwarding process held no pending body argument at
either pause observation. The eight workers' RSS readings summed to about
91 MiB, including shared pages. This is a containment experiment. It gives
no evidence of savings in total memory.

**Decision.** Keep the [cooperative credit path](http3-backpressure.md) for
trusted lab fixtures. Do not make a subprocess per response the default.
For an eager producer, enforce limits outside that producer and account for
its execution memory separately. Keep Go off by default and [P04](acceptance-gates.v1.json)
open. No production listener, deployment, Atrium change or application
migration is involved.

[Design](../superpowers/specs/2026-12-26-http3-producer-queues-design.md) ·
[Comparison and checks](../../benchmarks/results/2026-12-26-http3-producer-queues.json) ·
[All raw trials](../../benchmarks/results/2026-12-26-http3-producer-queues/)

The [simultaneous buffer and memory study](http3-joint-memory.md)
follows the same queues through individual socket scans and compares
three sustained RSS runs. It preserves the missed offers separately
from the memory results.

## What the comparison isolates

The two arms call the same fixed generator. It allocates 3 MiB at once
and has no knowledge of private credits. The inline arm offers that object
in one ASGI send. Slicing it inside the adapter limits bytes outstanding on
the private hops, but the blocked call keeps a reference to its argument.
Counting those references gives 3 MiB per call, above the 256 KiB stream
budget, and 24 MiB across eight, above the 16 MiB aggregate budget, **if
counted as queued input**. The result does not imply another 24 MiB of
copies. The frozen gate separates adapter-owned payload, application
memory, provider storage and kernel queues.

The pipe arm runs the generator once per admitted request. A blocking write
stops when the 16 KiB pipe fills. The trusted parent waits for a full
16 KiB of credit before each nonblocking read, without a prefetched reader.
It charges actual bytes through the existing adapter. Both arms reached
32,768 private bytes outstanding per stalled stream. The largest parent
slice in the pipe arm was 16,384 bytes. Linux reported each pipe's capacity
and unread bytes independently.

The launcher accepts no program or path from the request. The isolated
Python invocation starts with an empty environment and closes unrelated
descriptors. The fixed worker drops root privileges before producing
data, disables core dumps, and sets hard limits of 64 MiB address space,
four CPU seconds and eight file descriptors. The probe checks effective
non-root UID, address-space limit, virtual size and RSS through `/proc`.
The largest observed virtual size was 16,822,272 bytes per worker.
These controls cover the fixed program only. They do not isolate arbitrary
code from the filesystem, other processes or the network.

## Matched runs

The clean build was `7fec29b80a2d0e9c1a7d4567b930a8754e942b95`.
The Apple M4 Max hosted a four-vCPU ARM64 Linux lab with Python 3.15.2,
OpenSSL 3.5.10, nginx 1.26.3, Go 1.27.2 and quic-go v0.67.0.
The networkless container used its loopback interface, public-chain
verification, hybrid-required TLS, private mTLS and the separate MCP
gateway preflight. The signed player used H2 and the signed owner used
H3. The client confirmed negotiated ALPN. The loss shim dropped every
200th QUIC datagram independently per direction. Across the eight eager
phases, actual injected fractions were 0.376–0.496% toward the server
and 0.487–0.499% toward the client, rounded. No delay was added.

| Run | First arm | Peer stream window | Short mixed run, success / offered | Inline cancel batch | Pipe cancel batch |
| --- | --- | ---: | ---: | ---: | ---: |
| one | Inline | 32 KiB | 446 / 446 | 47.986 ms | 55.965 ms |
| two | Pipe | 32 KiB | 451 / 451 | 50.334 ms | 125.212 ms |
| three | Inline | 32 KiB | 448 / 448 | 49.076 ms | 51.895 ms |
| wide | Inline | 1 MiB | 448 / 448 | 48.128 ms | 56.336 ms |
| off | No eager routes | Standard | 451 / 451 | — | — |

Each mixed check ran separately from the pressure phases, with two
seconds of warm-up, twelve seconds of measurement and 500 ms resource
samples. All 2,244 measured offers succeeded, 2,620 including warm-up
and drain. Each run also passed the existing signed admission, slow-reader,
duplex upload and SSE, private socket, release and drain checks. These
short checks cannot replace the prior sustained run or establish RSS
growth over 30 minutes for the new profile.

Each enabled arm held four responses per protocol after reading 4 KiB
from each. The ordinary peer allowed 256 KiB per connection, the wide peer
8 MiB. Only the eager client changed for the wide test. After all eight
producers had reached a peer window, the client settled once for 350 ms
and measured a single 1,031–1,038 ms pause. All producers stayed at
81,920 bytes sent in the narrow trials and 1,097,728 bytes in the wide
trial. Those are cumulative positions. Independent requests completed
in 45.723–48.739 ms. Excess producer requests on both protocols received
the expected 503 while the eight slots were occupied.

The client cancelled two streams per protocol, waited for four releases,
then resumed the other four and checked size, SHA-256 and EOF. It repeated
the integrity check on a fresh response per protocol. Each pair started
and reaped ten workers. No slot, pipe content or pending argument remained.
Cancellation here times four closes through a status poll. The 125.212 ms
observation is included. These batches do not satisfy the separate
200-observation requirement for a cancellation percentile.

Across the four pairs the inline application started at 55.2–55.4 MiB
RSS and peaked at 79.1–79.4 MiB. The pipe parent peaked at 55.4–58.3 MiB.
Its children added 90.8–90.9 MiB in summed RSS readings at the pauses.
Shared mappings can appear in several processes. These numbers cannot
establish a bound on unique resident pages or total host memory.

## What the server queues held

These are whole-run high water marks across the five clean trials in
bytes, including startup, phase edges and drain. Each aggregate is the
largest simultaneous reading for **one gauge**. The peaks can occur
at different times. Several gauges see the same bytes.

| Gauge | One owner | All owners | Owner |
| --- | ---: | ---: | --- |
| H2 handler DATA | 16,384 | 106,964 | Stream |
| H2 scheduled DATA | 16,384 | 53,248 | Stream |
| H3 small response | 21 | 21 | Response |
| QUIC pending write | 16,384 | 67,157 | Stream |
| QUIC next frame | 1,377 | 5,845 | Stream |
| QUIC awaiting ACK or loss | 57,644 | 106,990 | Stream |
| QUIC queued for retransmission | 1,414 | 1,414 | Stream |
| QUIC retained STREAM payload | 57,644 | 106,990 | Stream |
| QUIC STREAM including pending write | 65,556 | 106,990 | Stream |
| QUIC datagrams through UDP write | 83,796 | 83,796 | Connection |

The [build overlay](../../scripts/http3-buffer-lab/queue_overlay.py)
observes H2 DATA from the handler through completion and separately
charges scheduler fragments until selection or close. H3 can briefly
buffer small responses. The small-response gauge saw activity elsewhere
in the run and stayed empty in the complete eager intervals. Under the
QUIC send-stream lock the observer combines the next frame, payload
awaiting ACK or loss, and queued retries. It separately reports that
combined value with the borrowed write argument included. The datagram
gauge measures encrypted bytes from enqueue through the UDP write,
including framing. A connection can carry several streams. Do not add
wire bytes to STREAM payload or add the two H2 peaks.

The [existing 96 KiB allowance](http3-backpressure.md) leaves 81,920 B
for other staging after reserving the pipe. The pipe arm's highest
retained QUIC payload was 32,900 B in the narrow trials and 57,644 B
in the wide trial. This one subset fits alone. The separate connection
wire queue reached 83,796 B. Its overlap with payload and distribution
among exchanges remain unresolved. The replay checks all observed
queues for activity and terminal drain. The earlier general provider
check also conservatively screens every individual gauge against
256 KiB, even for connection gauges.

The report uses complete export intervals for phase attribution.
It also checks the two Go providers across both boundaries of each
eager phase, requiring every expected gauge and rejecting gaps over
two 250 ms periods. The largest observed gap was under 253 ms.
The headroom check includes partially overlapping intervals. This
raised the wide inline peak from 31,366 B to 49,172 B. The latter
can include adjacent work. The pipe peak was unchanged. The separate
engine TLS gauge peaked at 16,436 B in complete eager intervals and
73,379 B over the entire run, including setup.

**Remaining P04 evidence.** The test never demonstrates a simultaneous
upper bound across provider queues, kernel buffers and the adapter.
The tested peer windows and eight workers have finite scope. Ordinary
applications can allocate independently of adapter credits or bypass
this fixed producer interface. Other provider allocations and the outer
MCP TLS path under concurrent traffic remain unverified. A stronger
experiment would measure shared and unique resident pages under a
separate application memory budget and correlate egress ownership
across layers under sustained traffic. Keep the current limits and
deployment defaults unchanged.

## Retained attempts and build identity

The archive contains ten diagnostic directories in addition to the
five comparable measurements.

* `pilot` used the original observers at `7a2132c`. The `pre-*` tools
  reported a dirty `7a2132c` build for source recorded as `b644121`.
  Those five sets have metadata recovered from the actual binaries
  after the run. They cannot qualify a comparison. The launcher now
  checks both Go stamps against a clean revision and the replay
  checks the binary digests against the run record.
* `early-one`, `early-two`, `early-three` and `early-off` used clean
  `54750f4` builds. The pipe batch times were 50.649, 119.808 and
  51.825 ms. The first wide attempt, `early-wide`, failed the
  unchanged-position check in the inline phase. Six producers had waited
  for private credit before filling their larger peer windows and then
  advanced. It is incomplete and has no pipe result. The synchronized
  build waits for all eight declared positions before the fixed settling
  interval. Any subsequent movement still fails the check. All five
  trials were run again on that one build.

A forced rebuild at the original overlay path reproduced both measured
binaries byte for byte. An independent build at a different path changed
both hashes. Go records the absolute local quic-go module replacement
in the binary even with `-trimpath`. All 522 overlay and module files
matched after substituting the directory name. Use the same binaries
within a comparison. A new scratch directory can produce different
digests.

## Replay, reproduce and roll back

The archived replay needs Python 3.10 or later and no services,
credentials or network. Run from the standalone repository root.

```sh
raw=benchmarks/results/2026-12-26-http3-producer-queues
replay=$(mktemp)
python3 scripts/summarize_http3_producer_queues.py "$raw" > "$replay" &&
  cmp "$raw.json" "$replay"
```

For new measurements use a clean checkout with the same fixture and
probe sources, the [local deployment image](http3-deployment-tls.md#reproduce),
the pinned Go module cache and the [lab certificate setup](http3-backpressure.md#reproduce-or-roll-back).
Set `lab_host`, `certs` and a fresh absolute Docker-shared `scratch`
directory outside the checkout. The launcher reads the two PEM files
through read-only mounts and publishes no ports.

```sh
set -eu
export scratch lab_host certs
mkdir -p "$scratch/tools" "$scratch/trials"
overlay=$(python3 scripts/http3-buffer-lab/build_overlay.py "$scratch/overlay" --queues)
(
  cd scripts/http3-edge
  export GOOS=linux GOARCH=arm64 CGO_ENABLED=0 GOPROXY=off GOSUMDB=off
  go build -mod=readonly -trimpath -modfile "$scratch/overlay/lab.mod" -overlay "$overlay" \
    -o "$scratch/tools/edge" .
  go build -mod=readonly -trimpath -modfile "$scratch/overlay/lab.mod" -overlay "$overlay" \
    -o "$scratch/tools/resource-client" ./cmd/resource-client
)
for trial in wide one two three off
do
  case "$trial" in
    wide) profile=queues-wide ;;
    two) profile=queues-reversed ;;
    off) profile=queues-off ;;
    *) profile=queues ;;
  esac
  name="$trial" sh scripts/http3-buffer-lab/run_pressure.sh "$profile"
  mv "$scratch/$trial" "$scratch/trials/$trial"
done
python3 scripts/summarize_http3_producer_queues.py --fresh "$scratch/trials" \
  > "$scratch/comparison.json"
```

The fresh mode requires all five measurements. The archive replay
additionally requires every diagnostic run. File hashes cover the stored
bytes, including compression. The observed rollback, `queues-off`,
uses the same instrumented binaries and keeps cooperative credits while
omitting both eager routes and the worker. Omit `--queues` when rebuilding
the original observer and use the [prior lab profiles](http3-backpressure.md#reproduce-or-roll-back)
to remove the new instrumentation. The normal launcher has no dependency
on these probes.
