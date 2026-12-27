# P04 dispatch delays and CPU scheduling

The [follow-up study](http3-private-tcp.md) compares both private
socket policies on dedicated guest CPUs and investigates the
incomplete HTTP/2 cancellation.

**The sustained workload failed. All five measured memory checks passed.**
The [five-run series](../../benchmarks/results/2026-12-27-http3-dispatch.json)
missed 199 of 332,426 measured offers. Every miss occurred in the
load generator before dispatch. All 332,227 dispatched requests
completed successfully, including every upload and SSE stream.
The verifier found zero invalid successes and zero 502s. One
additional warm-up tick ran late.
An incomplete pressure check remains a separate failure.

**Keep Go off by default and `atrium-yzhv0r.15` open.** CPU pressure
on the shared execution path coincided with the largest cluster.
Neither CPU placement delivered every request consistently.
A separate experiment identified about 40 ms of avoidable private
TCP response delay. It cannot explain most of the occupied slots.
This report covers the isolated standalone App Engine lab only.

[Original evidence](http3-joint-memory.md) ·
[Run records](../../benchmarks/results/2026-12-27-http3-dispatch/) ·
[Replay](../../scripts/summarize_http3_dispatch.py) ·
[Paired socket data](../../benchmarks/results/2026-12-27-http3-dispatch-socket-sustained.json)

## Matched sustained results

| Trial in order | Successful / offered | Misses H2 / H3 | Short p50 H2 / H3 (ms) | Short p99 H2 / H3 (ms) | RSS change (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Shared 1 | 66,649 / 66,649 | 0 / 0 | 49.14 / 49.47 | 87.24 / 87.61 | +1.22 |
| Split 1 | 66,409 / 66,420 | 5 / 6 | 51.83 / 52.17 | 112.06 / 114.15 | −0.87 |
| Split 2 | 66,575 / 66,575 | 0 / 0 | 51.28 / 51.68 | 99.72 / 99.86 | −4.07 |
| Shared 2 | 66,197 / 66,384 | 90 / 97 | 49.03 / 49.31 | 461.66 / 483.97 | +1.14 |
| Shared, response probes off | 66,397 / 66,398 | 0 / 1 | 52.25 / 52.71 | 92.09 / 95.33 | +0.70 |

Short latency measures elapsed time from worker start to finish. All 199 missed offers found six
visibly active short workers. The largest cluster accounts for 187.
The other 12 occurred in Split 1 and the wire control. Both shared and split placement had one clean and one failed instrumented
run. The control also missed once with no response stamps. It does
not support a fixed overhead correction. Median signed H3 minus H2
time for completed same-deadline pairs ranged from +0.084 to +0.177 ms.
The lane comparison alone does not establish a protocol advantage.

The original and new runs had different numbers of measurement windows,
changing host conditions and different instrumentation. The counts of
973 and 199 describe different samples. They cannot establish a
performance improvement.

## Reconstructing the original 973 misses

The generator recorded all 196,929 measured offers across the three
[original runs](http3-joint-memory.md). All 195,956 dispatched requests
succeeded. The 973 misses happened in the
[client scheduler](../../scripts/http3-edge/cmd/resource-client/main.go)
before an HTTP request existed. Treating them as HTTP errors, lost
QUIC datagrams or rejections at the 16-request identity gate would
misidentify the failure. They still count against the workload.

| Original measurement | H2 / H3 short queues full | Upload queues full | Late scheduler ticks | Full-queue events at visible limit | Shorts at least 600 ms, H2 / H3 |
| --- | ---: | ---: | ---: | ---: | ---: |
| First | 115 / 97 | 0 | 4 | 211 / 212 | 187 / 184 |
| Same-build control | 374 / 381 | 2 | 0 | 755 / 757 | 447 / 428 |
| Repeat | 0 / 0 | 0 | 0 | 0 / 0 | 0 / 0 |

There were 967 full short queues and two full upload queues, one per
lane. For 966 of the 969 full-queue events the recorded lifetimes already
show every slot occupied. A worker acquires a slot before recording
its start and releases it after emitting the result, so three lower
counts are inconclusive. All three gaps were H3. The nearest earlier
finish was 3.30, 3.69 or 11.17 ms before the wake. The original logs
do not include slot release. The four late ticks occurred in both lanes
at 930.8 and 1,181.9 seconds, 114.60–121.79 ms after target. The first
warm-up had a further 486 full-queue events, 485 at the visible limit. Drain
had no errors. The replay keeps all three windows separate.

Both lanes filled in 143 of 171 affected one-second bins. During the
first run and control, main-thread runnable wait in five-second windows
with misses was 87.50 and 119.50 ms/s, versus 19.48 and 29.74 ms/s
without misses. Both shared-path work and scheduling are plausible.
The original traces lack per-request hop clocks. They cannot recover
the individual reason each of those workers stayed busy.

## What occupied the slots in the new runs

The 199 misses fell in 37 of 9,000 measured seconds. All 199 occurred
in seconds when the engine event loop ran late. Only 21 coincided
with a similarly late macOS timer. That makes a uniform host pause
an inadequate explanation. The evidence points to the shared engine
and application scheduling path. The timing data cannot separate
every contribution from VM scheduling, busy application code and
physical host contention.

| Concurrent observation | Seconds meeting threshold | Misses in those seconds |
| --- | ---: | ---: |
| Engine main thread runnable wait ≥50 ms/s | 1,670 | 198 |
| Fixture main thread runnable wait ≥50 ms/s | 1,167 | 199 |
| Engine event loop ≥20 ms late | 483 | 199 |
| Independent Linux timer ≥20 ms late | 194 | 59 |
| Independent macOS timer ≥20 ms late | 553 | 21 |

Rows overlap. The fixture comparison is exploratory. These are
associations by scheduled second, with no missing one-second timer
bins. As a sensitivity check, using only the cumulative wait changes
between the first and last reads inside each second still puts 198
misses above the threshold on each thread. None of the 166 seconds
with uncertain engine threshold classification contained a miss.
One miss was in an uncertain fixture bin.

### A short stall in the first split trial

At each of the 11 misses in the first split trial, the trace showed
all six workers still busy. The generator woke within 4.95 ms of
target, well inside the 100 ms schedule interval. These were
capacity misses. Counting a worker each time it occupied a slot
gives 66 observations across 18 distinct workers.

| Active phase at the missed offer | H2 | H3 |
| --- | ---: | ---: |
| Private mTLS handshake | 13 | 14 |
| Waiting for managed HTTPX response headers | 9 | 15 |
| Handshake complete to ASGI entry | 5 | 5 |
| ASGI entry to HTTPX call | 2 | 2 |
| ASGI body send to edge read | 1 | 0 |

Ten misses clustered in seconds 1,542–1,543. The other occurred in
second 1,549. No worker was waiting to reach the public edge at these
instants. Across their full lifetimes, the 18 workers spent 5.036 of
13.666 aggregate seconds in private TLS and 4.310 seconds in the
managed header interval. These concurrent durations include peer work
and descheduling. The observations cannot identify a particular TLS
algorithm as the bottleneck.

| Split 1, per second | 3 seconds with misses | 1,797 other seconds |
| --- | ---: | ---: |
| Engine main-thread CPU, ms | 819.75 | 291.59 |
| Engine main-thread runnable wait, ms | 75.61 | 42.05 |
| Fixture main-thread runnable wait, ms | 326.38 | 36.70 |
| Mean of engine loop maximum lateness, ms | 172.40 | 8.60 |
| Mean of guest timer maximum lateness, ms | 60.38 | 5.92 |
| Mean of macOS timer maximum lateness, ms | 30.90 | 10.77 |

The first ten misses coincided with all three timers at least one
period late and engine runnable wait of at least 50 ms/s. The last
coincided with delayed guest and engine timers only. A high runnable
wait reading alone does not explain the misses. The clean first
shared trial also had 132 high-wait seconds. Only three affected
seconds are available for this comparison.

### A sustained wait for CPU on the return to shared placement

All 187 misses in this measurement occurred in seconds 1,958–2,001 and
found six active workers. The two lanes filled within the same second
in 28 of 33 affected seconds, including 34 exactly matched missed
deadlines. All measured uploads and streams completed. A separate H2
tick missed its wake-up interval during warm-up.

The engine spent a mean 738.42 ms per affected second runnable and
waiting for CPU, versus 23.03 ms in the other 1,767 seconds. It executed
for 248.91 ms per affected second. Every measured miss fell in a second
with high engine runnable wait and a late engine event loop. Only ten
coincided with a late host timer, and 48 with a late independent VM
timer. This distinguishes the guest engine's scheduling pressure from
a simultaneous stall of the entire host. It does not locate the
physical source of that pressure.

Of 1,122 occupied slots observed when queues filled, 832 were waiting
for managed response headers and 98 were in private TLS. Only three
were in the interval from the edge's first body read to the client's
first read. The 368 distinct workers spent 200.56 of 297.24 aggregate
seconds in the managed header interval. One worker can occupy a slot
at multiple missed wakes. Of those workers, 353 spent their largest
portion of time in the managed header phase and 15 in private TLS.
The public HTTP version cannot by itself explain these stalls.

### Incomplete control attempt

Before the completed wire measurement, one attempt ended during H2
pressure. The [preserved probe](../../benchmarks/results/2026-12-27-http3-dispatch/wire-incomplete/)
showed the producer still at one event in both observations.
The pressure client exited with status 1 without confirming cancellation.
The finalizer then reported a two-second timeout collecting a joint
reply from the app, edge or engine. Collection ended with an incomplete
clock exchange. The missing responder and precise cancellation failure
cannot be recovered. Both leases returned 204 and then 404, the child
exited and the disposable container was removed. The final service
counters were unavailable.

There were no sustained offers in this attempt. It has a failed
preflight verdict and null sustained counts. A separate retry using the
same binaries, limits, checks and timeouts collected the planned control.
No measured trial was discarded or replaced.

## Separate private TCP experiment

The first short checks showed that the engine's ASGI send returned
quickly while the edge still waited about 40 ms to receive the body.
The private socket usually had unsent bytes and TCP_NODELAY was off.
[Linux TCP documentation](https://man7.org/linux/man-pages/man7/tcp.7.html)
describes how TCP_NODELAY disables Nagle coalescing. The socket
experiment tests that mechanism without inferring exact packet or
acknowledgment timing from application timestamps.

For each consecutive pair of successful short response starts, the
lab applied TCP_NODELAY to one randomly selected fresh private socket
before headers were sent. It never disabled an existing setting.
Assignment used seed 20261227 and was verified against the option
read back after the send. Uploads and SSE were unchanged. This is a
within-run contrast conditional on reaching response headers.

The [initial two-minute measurement](../../benchmarks/results/2026-12-27-http3-dispatch-socket.json)
provided 1,200 complete H2/H3 pairs at matching deadlines. The paired
median reduction was 39.83 ms on the private body interval and 39.59 ms
on worker duration. Private delivery was faster in 1,182 pairs. The
median header difference was only 0.022 ms. Of 1,200 default sockets,
1,172 had unsent data after the write, versus zero of 1,200 with the
option enabled. The measured private body p95 fell below 0.7 ms on
both lanes. Whole-request p95 remained above 55 ms, with the managed
body read still taking about 40 ms at p95.

In the [separate sustained follow-up](../../benchmarks/results/2026-12-27-http3-dispatch-socket-sustained.json),
the lab completed 66,495 measured offers with zero misses and +1.64 MiB
summed RSS growth. The 36,000 short observations made 18,000 complete
pairs, including 17,998 at identical deadlines. Two pairs had the same
lane. The median within-pair reduction was 40.024 ms, with a 0.001 ms
median difference to headers. The private body interval improved in
17,689 pairs.

| Lane and private option | Short calls | Unsent after write | Private body p50 (ms) | Worker p50 (ms) | Worker p95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| H2 default | 9,132 | 8,763 | 40.222 | 49.579 | 59.220 |
| H2 TCP_NODELAY | 8,868 | 0 | 0.145 | 9.828 | 51.242 |
| H3 default | 8,868 | 8,497 | 40.220 | 49.885 | 59.809 |
| H3 TCP_NODELAY | 9,132 | 0 | 0.146 | 10.102 | 52.844 |

The median worker time with and without TCP_NODELAY was 15.74 versus
54.55 ms in 90 high-wait seconds and 9.80 versus 49.60 ms elsewhere.
The managed body read still reached 40.2 ms at p95 with the option
enabled. The engine's mean runnable wait was 15.31 ms/s across this
run. The large scheduling stall did not recur. The clean trial cannot
establish a cure for the missed requests, and the mixed setting does
not establish resource behavior with every socket changed.

Across the two failed instrumented measurements, 1,118 of 1,188
occupied slot observations were still before the ASGI response header
stamp. Enabling the option at that response would not directly shorten
the earlier parts of those calls. Treat the socket change as a candidate
for latency work. Keep the scheduling investigation separate. The most
useful next control is a reserved lab host with per-thread dispatch
evidence, the same workload and unchanged admission, followed by a
fully enabled private-socket comparison including cancellation and
queue peaks. No capacity or timeout increase is justified by this study.

## Coverage and limits

The [frozen gates](acceptance-gates.v1.json) are unchanged.
The five trials used the same verified binaries and four-vCPU image.
The calibration half-width at either endpoint was at most 1.589 ms.
Each trial recorded 1,800 placement audits without a mismatch. There
were 11 tied edge timestamps across the four instrumented sustained
trials. All had unique causal matches. Maximum gaps were 199.903 ms
for the host, 115.304 ms for the guest and 276.751 ms for the loop.
Each gap remains visible in the raw samples.

Each trial has 359 measured RSS samples. The last five-minute median
minus the first was below the frozen limit for each component and
their sum. The first trial's starting sum was 152.25 MiB versus
188.64–190.89 MiB in the others. Compare growth within a run.
The maximum joint-sampler gap was 1.078 s. Each measurement had
22–45 fully paired samples, private backlog in every five-minute
bin, and no failed observed queue checks. These sparse readings
do not prove a hard bound for unobserved allocations.

Actual injected datagram loss ranged from 0.499903% to just below
0.500000% in the two directions. The authority, admission, pressure,
provider drain and cleanup checks passed in all five completed
measurements. The inherited combined completion and verified TLS
check fails on a local miss, even when every dispatched call passed
the negotiated TLS and integrity checks. The original limits and
failure counts remain intact. The rollback without these probes completed
all 520 events with no dispatch fields.

Independent recounts checked the outcomes, pair assignments, memory
windows, injected drops and all 480 raw files. The three reports
replayed byte-for-byte with Python 3.10.22 and 3.12.15. The local suite
had 1,040 passes, 16 environment-dependent skips and one intentional
exclusion for a wildcard listener. The strict Linux subset passed 175
tests, including the combined gateway. The optional separate network
emulator and cross-repository knowledge checks were outside this run.

The focused gateway regression used the documented [strict OpenSSL
verifier](http3-tls-parity.md). An earlier check in the GnuTLS curl
image could not complete the combined gateway readiness request.
The deployment image has no pytest. The strict profile stayed in place
for the OpenSSL run. This provides no new GnuTLS parity evidence.

P04 remains blocked by missed work, the pressure failure, unmeasured
provider and public egress buffers, arbitrary producer memory, sustained
outer MCP, target profiles and independent cancellation timing. There was no
deployment, product acceptance, public listener or change to Atrium.

## What the clocks distinguish

The [registered sequence](../superpowers/specs/2026-12-27-http3-dispatch-design.md)
uses one Go client, shared engine state, a private mTLS hop, a dedicated
public MCP gateway preflight and the existing managed application. All
network traffic stays inside a four-vCPU Linux container with only
loopback. Every 200th QUIC datagram in each direction is dropped. The
public leaf, signed H2 player and H3 owner, fixture and credit limits
match the [prior study](http3-joint-memory.md). Identities are fixed per
lane, so the protocol and identity effects cannot be distinguished.

Each identity holds eight SSE requests, offers a short every 100 ms and
a 1 MiB upload every five seconds. The generator still allows six short
workers and one uploader per lane. The edge admits 16 requests per
identity across both protocols. There is no retry of a missed offer or
extra worker to catch up. The 300 s warm-up, 1,800 s measurement, final
drain, five-second resource sampling and joint reader remain intact.
The replay checks all 42,840 scheduled ticks per long run, including
the final one for each stream of offers. It also counts SSE, whose
replacement rate depends on completion time. It preserves the existing
start-based measurement window and separately checks due-time counts.

The separate [client](../../scripts/http3-buffer-lab/dispatch_client.go.in),
[edge](../../scripts/http3-buffer-lab/dispatch_edge.go.in) and
[engine](../../scripts/http3-buffer-lab/dispatch_engine.py) probes share
Linux monotonic time. They apply only to enrolled short and upload
requests. For each success, the replay partitions worker time from
request preparation through the first edge handler, the private dial and
TLS callbacks, entry to ASGI, HTTPX, response headers, first ASGI body
send, first positive edge read, first positive client read and cleanup.
TLS includes local and peer scheduling. The edge handler timestamp comes
after transport processing. The first positive read may include reader
delay. No phase alone measures pure wire time. Parallel observations such
as HTTPX body wait, client header receipt and socket state are reported
separately. Only disjoint intervals are added. A workload failure remains
in the outcome counts even without a complete path.

The only response timing header carries nine integer timestamps.
Body observations stay local. Distinct connections can reach the edge
in the same clock tick. A read must begin after its edge response
callback and finish before the client sees its first byte. The
[replay](../../scripts/http3_dispatch_analysis.py) resolves ties by
eliminating impossible matches and fails closed on ambiguity. It consumes
each scheduled probe once. The wire control suppresses the timing header
and the associated per-response probes, retaining the same binaries,
client timestamps and scheduling observers. Its differences include host
variation and the cost of response instrumentation together.

[Scheduling analysis](../../scripts/http3_dispatch_scheduling.py)
compares one-second bins. Host, independent guest and engine-loop timers
wake every 20 ms. A late callback records its actual delay once. Blank
bins remain unknown. Six bracketing clock exchanges before and after
each run bound the guest-minus-host offset at each endpoint. Linear
interpolation is approximate and cannot bound intermediate drift.
[Linux scheduler counters](https://docs.kernel.org/scheduler/sched-stats.html)
measure CPU and runnable wait on the engine and fixture main threads.
The replay interpolates 20 ms counter samples at bin boundaries and
reports bins where boundary uncertainty could change the 50 ms wait
classification. A late loop can reflect application work, a descheduled
thread or a delayed VM. A macOS timer observes one host thread and
cannot identify which host core ran a VM thread. No counter is subtracted
from request time. A supplemental comparison pairs H2 and H3 by the
same scheduled deadline. It counts one-sided and simultaneous misses
before taking signed H3 minus H2 differences for completed pairs.
These paired deltas are descriptive and do not isolate protocol effects.

Within the VM, the split gives the engine virtual CPU 3 and the app, edge, generator
and sampler CPUs 0–2. Both Go processes keep four execution slots.
The experiment changes placement and available parallelism together.
No host CPU was reserved. The pilot exposed helper threads outside
the intended mask. Its observations remain in the archive without
qualification credit. The corrected runs place all existing engine
threads and sample every observed thread mask once per second.
The timing summaries use nearest ranks with at least 200, 1,000 and
10,000 samples for p95, p99 and p99.9. The slow-worker thresholds
are 600 ms for short requests and five seconds for uploads. The slowest one percent
and timing by start-second conditions are exploratory analyses added
after the first shared run.

## Replay and reproduce

Run from the root of the results branch. This offline replay needs
Python 3.10 or later and the original joint-memory archive beside the
new traces. It needs neither a private key nor a running server.

```bash
set -eu
base=benchmarks/results/2026-12-27-http3-dispatch
replay=$(mktemp -d)
replay_exit=0
python3 scripts/summarize_http3_dispatch.py "$base" > "$replay/main.json" || replay_exit=$?
cmp "$replay/main.json" "$base.json"
echo "series exit $replay_exit"
python3 scripts/summarize_http3_socket_pairs.py "$base-socket" > "$replay/socket.json"
cmp "$replay/socket.json" "$base-socket.json"
python3 scripts/summarize_http3_socket_pairs.py "$base-socket-sustained" > "$replay/long.json"
cmp "$replay/long.json" "$base-socket-sustained.json"
```

The series exits nonzero for a failed check or unexpected offer.
The archived series returns 1. Both socket diagnostics return 0.
The historical report and raw workload hashes are pinned. Each replay
recomputes the new artifact hashes. Compare the full output to the
published reports to detect changes.

For new measurements use clean detached worktrees of the recorded
revisions. Use the [joint study prerequisites](http3-joint-memory.md)
including the prebuilt `app-engine-http3-debian-deployment:local` image,
Apple M4 Max host, Python 3.15.2 verifier, local Go 1.27.2 module
cache and private read-only certificate directory. Export
`lab_host` and `certs` as in that study. Keep scratch storage outside
the checkout. The following Bash commands use `main_lab`, `pair_lab` and
`pair_full_lab` for those absolute worktree paths. Use a distinct result
name per trial and leave host scheduling unchanged.

```bash
set -eu
umask 077
study=$(mktemp -d)
export scratch name
build_observer() {
  scratch="$study/$1"
  shift
  mkdir -p "$scratch/tools"
  overlay=$(python3 scripts/http3-buffer-lab/build_overlay.py "$scratch/overlay" --queues --joint "$@")
  (
    cd scripts/http3-edge
    export GOOS=linux GOARCH=arm64 CGO_ENABLED=0 GOPROXY=off GOSUMDB=off
    opts=(-trimpath -mod=readonly -modfile "$scratch/overlay/lab.mod" -overlay "$overlay")
    go build "${opts[@]}" -o "$scratch/tools/edge" .
    go build "${opts[@]}" -o "$scratch/tools/resource-client" ./cmd/resource-client
  )
}
observe_trial() {
  name="$1"
  python3 scripts/http3-buffer-lab/dispatch_host.py "$2"
}

cd "$main_lab"
test "$(git rev-parse HEAD)" = 717f246e6d428b247ce15ca1ba76fab2d587652f
build_observer checked --dispatch
observe_trial split-check dispatch-smoke-split
observe_trial shared-check dispatch-smoke-shared
observe_trial wire-check dispatch-smoke-wire
observe_trial shared-1 dispatch-shared
observe_trial split-1 dispatch-split
observe_trial split-2 dispatch-split
observe_trial shared-2 dispatch-shared
observe_trial wire dispatch-wire
build_observer rollback
name=rollback sh scripts/http3-buffer-lab/run_pressure.sh joint-smoke

cd "$pair_lab"
test "$(git rev-parse HEAD)" = c117d2db39b506f1168b007f1db6a3bbb3fc0a10
build_observer pairs --dispatch
observe_trial paired dispatch-paired

cd "$pair_full_lab"
test "$(git rev-parse HEAD)" = 584ac931587f2df6b8d7c66854b8906806b9d491
build_observer pairs-long --dispatch
observe_trial paired-full dispatch-full-paired
```

New trials can use plain JSONL or `gzip -n` archives. Run the offline
verifier from the results branch.
For a new series, create a fresh directory containing just the eight
trial directories under `$study/checked` and `$study/rollback/rollback`.
Pass `--fresh` with that directory to `summarize_http3_dispatch.py` to
omit the original pilot and incomplete preflight. Replay `$study/pairs/paired` and
`$study/pairs-long/paired-full` independently with
`summarize_http3_socket_pairs.py`. Omit the extra build and scheduling
flags to remove these probes. Omitting the lab entirely uses the
existing service. No production option was enabled.
