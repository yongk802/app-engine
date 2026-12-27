# P04 simultaneous queues and sustained memory

**All three runs passed the RSS growth check. The workload series failed.**
The first run missed 216 measured offers and the same-build control
missed 757. The repeat completed all 66,345 measured offers. All 195,956
requests dispatched during the three measurement periods succeeded.
There were 196,929 offers in total. No run exceeded the observed adapter
budgets. Sampling leaves gaps in the evidence for hard provider bounds.

**Keep Go off by default and keep `atrium-yzhv0r.15` open.** This is an
isolated App Engine lab result. No deployment or Atrium changes were made.

[Machine-readable comparison](../../benchmarks/results/2026-12-27-http3-joint-memory.json) ·
[Raw records](../../benchmarks/results/2026-12-27-http3-joint-memory/) ·
[Offline verifier](../../scripts/summarize_http3_joint_memory.py) ·
[Prior credit experiment](http3-backpressure.md) ·
[Follow-up on the 973 misses and private TCP delay](http3-dispatch.md)

## Sustained memory

Each long run had five minutes of warm-up and 30 minutes of measurement.
Per signed identity the client held eight replacement SSE requests,
offered ten short requests per second and sent a 1 MiB upload every
five seconds. Each SSE response carried 24 events of 8 KiB at 40 ms
intervals. Both protocols shared the same engine. The eager producer
probes ran separately. A slow response postpones its replacement, so
the SSE totals can differ between trials.

The control used the same stamped binaries, fixture and service
configuration with the joint reader, Python responders and extra
resident-page reads disabled. The Go counters and independent provider
and socket observers stayed in place. The final run restored the same
joint reader settings as the first. After the first warm-up missed
offers, the control and repeat were specified before measured results
were available. The three runs were serial on a shared host.

| Run | Measured RSS samples | First median (MiB) | Final median (MiB) | Change (MiB) | Peak sum (MiB) | Measured successes / offers |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| First, reader on | 358 | 182.451 | 182.930 | +0.479 | 187.156 | 65,053 / 65,269 |
| Control, reader off | 359 | 188.449 | 191.588 | +3.139 | 196.621 | 64,558 / 65,315 |
| Repeat, reader on | 360 | 187.449 | 158.656 | −28.793 | 188.801 | 66,345 / 66,345 |

The frozen test compares the first and last five-minute medians within
the measurement window. It allows the larger of 10 MiB or 5% of the
initial median. Every comparison here used 10 MiB. Each sum was computed
per sample before taking medians. Shared pages can appear in multiple
processes. At least 59 readings fell in each five-minute interval. The
largest gap was 5.269 s, rounded up. Shifting the two windows by five
seconds either way preserved all 15 RSS verdicts.

| Change in median RSS (MiB) | Engine | Application | Go edge | nginx group |
| --- | ---: | ---: | ---: | ---: |
| First | +0.703 | −0.125 | +0.348 | −0.500 |
| Control | +2.891 | 0.000 | +0.217 | 0.000 |
| Repeat | −15.375 | −8.375 | +0.148 | −5.125 |

The repeat's first five measurement bins had summed RSS medians between
187.002 and 187.449 MiB. The engine, application and nginx all lost
resident pages in the samples at 1,739.211 and 1,749.230 seconds from
launch of the sustained client. Private clean plus dirty page medians
for the engine and app fell only 2.104 and 0.438 MiB across the two
windows. The Go edge gained 0.182 MiB of private pages. This evidence
does not establish an allocator improvement. The nginx group lacked
complete `smaps_rollup` visibility. Its RSS is included, with incomplete
proportional and private samples explicitly marked. The cgroup also
includes the generator and diagnostic files in tmpfs. Its total is
unsuitable as a substitute for the service RSS measurement.

## What missed the workload target

| Run | H2 short | H3 short | Uploads, both lanes | SSE, both lanes | Short p95 H2 / H3 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| First | 17,883 / 18,000 | 17,901 / 18,000 | 720 / 720 | 28,549 / 28,549 | 248.131 / 257.669 |
| Control | 17,626 / 18,000 | 17,619 / 18,000 | 718 / 720 | 28,595 / 28,595 | 257.719 / 252.894 |
| Repeat | 18,000 / 18,000 | 18,000 / 18,000 | 720 / 720 | 29,625 / 29,625 | 57.637 / 59.059 |

The [generator](../../scripts/http3-edge/cmd/resource-client/main.go)
has six pending short-request slots and one pending upload slot per
lane. In the first measurement 212 offers found a full queue and four
missed their scheduling interval. Another 486 found full queues during
warm-up. In the control all 757 misses were measured queue-full events,
including one upload per lane. No other offers failed, including drain.
Neither credits nor identity limits were relaxed. Both protocols and
the private hop passed negotiation and integrity checks on the dispatched
work. The inherited `completed_with_verified_tls` check combines completion
and TLS, so it fails on a client miss. All runs had zero invalid successes.
Latency statistics describe successful requests only.

A queue-full report coincided with six visibly active short requests
in that lane 211 of 212 times in the first measurement and 753 of 755
times in the control. Slot acquisition precedes the recorded start, and
slot release follows the recorded end. H2 and H3 filled their queues
in the same one-second bins in 37 of 51 affected seconds in the first
run and 106 of 120 in the control.

| Measured five-second windows | With misses | Engine runnable wait with / without misses (ms per second) | VM idle with / without misses |
| --- | ---: | ---: | ---: |
| First | 33 / 360 | 87.50 / 19.48 | 56.1% / 80.8% |
| Control | 31 / 360 | 119.50 / 29.74 | 50.7% / 79.1% |
| Repeat | 0 / 360 | — / 21.51 | — / 79.4% |

These are coarse scheduling associations. Heartbeat intervals are grouped
by midpoint against approximate client start. The VM reported no cgroup
CPU throttling or out-of-memory kills. Host load differed between runs.
The macOS monitor began partway through the first warm-up. None of the
three runs saw host swap-outs during the monitored intervals. The control
shows misses can occur without the reader. This series cannot isolate its
cost or establish why the engine had to wait. A follow-up should isolate
host scheduling with the same workload and client limits, and compare
engine run-queue delay with client dispatch and service latency.

## Simultaneous queues during the measured 30 minutes

Both instrumented runs recorded private backlog and active providers
in every five-minute bin. The control collected the original independent
provider and socket samples only.

| Measured readings | First | Repeat |
| --- | ---: | ---: |
| All brackets | 3,533 | 3,619 |
| Stable with live exchanges | 970 | 1,115 |
| Adapter, provider and private TCP all active | 293 | 312 |
| Also private TCP unread or unsent | 253 | 258 |
| Also every edge slot paired with an application slot | 83 | 62 |
| Median bracket time | 7.328 ms | 6.697 ms |
| Longest bracket | 417.933 ms | 194.051 ms |
| Longest gap between starts | 907.226 ms | 693.642 ms |
| Largest adapter charge while stable | 405,512 B | 405,224 B |
| Largest one-exchange charge while stable | 33,262 B | 33,622 B |
| Largest conservative estimate, stable aggregate | 405,512 B | 433,865 B |
| Largest conservative estimate, stable stream | 41,493 B | 41,853 B |
| Largest aggregate estimate, including moving endpoints | 671,233 B | 590,322 B |
| Largest stream estimate, including moving endpoints | 115,614 B | 107,317 B |

Of 605 readings with all three layers active, 511 still had TCP data
unsent or unread after excluding transmit bytes awaiting ACK. In 145
of those, every live adapter slot also matched its peer. A slot can be
visible on just one side during setup or teardown. Matching slots does
not identify a particular socket or a particular QUIC stream.

Two fully paired readings illustrate why the layers must stay separate.

* In the first run, sequence 4,082 at 2,004.986 s covered 16 exchanges
  over 4.815 ms. The edge had 32,910 B of copies and the application
  had 301,906 B of response credit. QUIC held 35,514 B including
  pending writes. The edge also had 1,223 B of TLS input and 7,042 B
  unread on the private TCP sockets.
* In the repeat, sequence 1,907 at 862.891 s covered 16 exchanges over
  5.167 ms. There were 376,304 B of response credits, 114 B of retained
  QUIC data and 8,235 B unsent at the application's TCP endpoints.
  A credit is a liability until the acknowledgement arrives. It can
  remain outstanding after the corresponding bytes have been delivered.

Stable readings favor stalls and quiet periods. Neither sustained run
caught H2 handler DATA or allocated public UDP socket bytes in a stable
active scan. H2 appeared in the pressure scans. Independent high water
marks captured provider occupancy during the sustained runs. The largest
gap between server provider exports was under 700 ms. No sampled UDP
receive or send buffer error, TCP backlog drop, receive-queue drop or
zero-window drop was seen in the measured namespace deltas. TCP reported
6,154 retransmitted segments in the first run and 1,495 in the repeat.
Those counts do not measure the injected QUIC impairment.

| Independent server maxima during measurement, bytes | First | Control | Repeat |
| --- | ---: | ---: | ---: |
| Engine TLS staging on one private connection | 27,182 | 27,113 | 27,218 |
| Private TLS input on one edge connection | 18,418 | 18,432 | 16,514 |
| H2 unread on one stream | 65,536 | 65,536 | 65,536 |
| QUIC unread on one stream | 65,536 | 65,536 | 65,536 |
| QUIC STREAM including pending write, one stream | 24,804 | 24,804 | 24,693 |
| QUIC retransmission payload, one stream | 1,418 | 1,412 | 1,411 |
| Encrypted datagrams through UDP write, one connection | 46,950 | 44,864 | 44,895 |

The provider table uses complete export intervals inside measurement.
Separate checks also inspect the whole run through shutdown. Each
sustained client dropped exactly one in every 200 QUIC datagrams per
direction, ignoring the final partial group. Observed injected loss
ranged from 0.49994% to 0.50000% rounded outwards, below 1% both ways.

## What a simultaneous reading means

The experiment used a clean standalone App Engine build at
`ff280dbb91cb51f6865a5e50ce1758065fdc9516`. The [design](../superpowers/specs/2026-12-27-http3-joint-memory-design.md)
keeps the existing [P04 limits](acceptance-gates.v1.json). A four-vCPU
ARM64 Linux VM on an Apple M4 Max ran the networkless deployment image
with Python 3.15.2, OpenSSL 3.5.10, nginx 1.26.3, Go 1.27.2 and quic-go
v0.67.0. The lab has its own loopback, a managed fixture, one engine,
an authenticated private hop and the dedicated MCP gateway preflight.
The owner uses H3 and the player uses H2. The QUIC shim drops every
200th datagram independently in each direction. There is no added delay.

A private [reader](../../scripts/http3-buffer-lab/joint_probe.py) obtains
byte levels and mutation counts from the edge, engine and fixture. It waits
for all three, reads Linux socket queues and network counters, then gets
another complete set of replies. All four times come from the same
monotonic clock. Association tags exist only inside the lab during
collection. The saved records identify slots by protocol and sizes.

* A stable interval has the same measured levels and mutation counters
  on both sides of the scan. The counters detect reported changes even
  when the byte count returns to its earlier value. Linux still visits
  sockets sequentially. A scan cannot detect every transient copy.
* The target intervals are 41 ms during pressure and 487 ms during
  sustained work, plus collection time. Gaps and durations are in the
  [receipt](../../benchmarks/results/2026-12-27-http3-joint-memory.json).
  Moving samples cannot establish a simultaneous total. Both endpoints
  still participate in the limit checks, along with separate provider
  high water marks, socket samples and drain checks.
* The [accounting](../../scripts/http3_joint_accounting.py) charges
  outstanding uploads, live response copies, response credits and pipe
  contents per matched exchange. The upload receiver can see the same
  credit. The inline argument belongs to the producer. Worker RSS is a
  process measure. Neither is an extra adapter copy.
* The additional conservative calculation charges H2 unread, handler
  DATA and scheduled DATA, plus QUIC unread and total STREAM bytes and
  small H3 responses. Some of these borrow bytes already charged.
  For one stream, it adds the largest live adapter slot to the larger
  of the H2 and H3 sums of live per-gauge owner maxima. The owners can
  differ within that interval. This bounds the **selected readings**
  only. It cannot establish total allocation or a hard transport cap.
* Connection TLS, datagram staging, socket allocation and TCP queues
  stay separate. TCP transmit includes bytes already sent and awaiting
  acknowledgement. Only the unsent subset belongs in a comparison with
  downstream unread data. UDP has socket allocation and drop fields.
  Its four TCP-only fields are placeholders. Kernel counter deltas
  cover the network namespace and have no per-identity attribution.

The earlier `pilot` at `8f181aa` is diagnostic only. It cached the
asyncio selector size until another TLS callback. A socket could drain
independently. The measured build refreshes this gauge at both ends of
the scan. The pilot remains in the archive and earns no qualification
credit.

## Paused uploads and responses

The short mixed check succeeded on 442 of 442 measured offers and 524
of 524 overall. Under pressure the table counts intervals with a live
slot and stable readings. A three-layer reading also needs queued
adapter bytes, a nonempty provider and private TCP data in that scan.
Each column of maxima describes its own measure.

| Phase | Scans | Stable and active | Three layers | Peak adapter charges (B) | Largest adapter slot (B) | Largest stream estimate (B) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| H2 | 21 | 16 | 14 | 32,803 | 32,803 | 61,475 |
| H3 | 21 | 16 | 15 | 32,803 | 32,803 | 49,316 |
| Eight stalled responses | 42 | 33 | 32 | 262,424 | 32,803 | 61,475 |
| Duplex | 78 | 57 | 51 | 131,142 | 32,803 | 127,011 |
| Eager inline | 57 | 49 | 31 | 393,216 | 49,152 | 77,824 |
| Eager pipe | 57 | 46 | 30 | 524,288 | 65,536 | 94,208 |

In duplex reading 130, H2 and QUIC each had 65,536 B of unread input.
Uploads accounted for 65,536 B of live credit. Response copies and
response credits accounted for another 32,768 B and 32,838 B. The
adapter charge was 131,142 B. The calculation including the additional
stream gauges reached 307,493 B, with a 127,011 B single-stream estimate.

In pipe reading 231, the bracket spanned 5.070 ms. Four H2 and four H3
slots held 131,072 B of response copies, 262,144 B of private credits
and 131,072 B of pipe data. The resulting 524,288 B charge is 65,536 B
per slot. In that same interval H2 reported 65,536 B at the handlers and
49,152 B scheduled. QUIC reported 65,536 B pending and 1,729 B retained.
The conservative estimate was 706,241 B. Its largest stable value in
the phase was 706,330 B at a different reading. The limits are 262,144 B
per stream and 16,777,216 B across the adapter.

The inline producer still kept eight separate 3 MiB arguments alive.
The pipes limited the handoff to 128 KiB in total while eight workers
in reading 231 summed to 95,248,384 B RSS, including shared pages.
Moving the handoff into a pipe cannot establish a total execution
memory bound. See the [producer comparison](http3-producer-queues.md).

### Where the private response bytes were

For the eight matched, stalled responses, two 16 KiB credits per slot
account for 262,144 B. The table follows that payload across the private
response path. All other observed ranges in the ledger were empty in
these readings. Neither row includes an upload.

| One scan | Engine TCP unsent | Edge TCP unread | Edge TLS raw input | Total | Above payload |
| --- | ---: | ---: | ---: | ---: | ---: |
| Inline 174 | 42,630 | 216,482 | 3,864 | 262,976 | 832 |
| Pipe 231 | 46,479 | 212,653 | 3,844 | 262,976 | 832 |

All 24 matching inline scans and 23 pipe scans gave the same residual.
An [independent calibration](../../scripts/http3-buffer-lab/joint_framing.py)
using the pinned h11 encoder and verified in-memory private TLS peers
measured 16,392 B after HTTP/1.1 chunk framing and 16,436 B on the wire
for each 16,384 B write. That gives 52 B per write and **832 B across
16 writes**. The [size sweep](../../benchmarks/results/2026-12-27-http3-joint-memory/framing.json)
also measured 16,406 B on the wire for a 16,376 B payload whose encoded
size was exactly 16,384 B. The extra framing depends on write size.
The result reconciles this controlled stall. Adding the private credits
to the resulting wire total would count the underlying payload twice.

## Limits, cleanup and rollback

The configured reservation already fills 256 KiB per stream and
16 MiB globally. It includes 96 KiB of provider and egress allowance per
exchange. A reservation cannot constrain all provider allocations.
The samples do not bound unobserved transients, native allocation
capacity, arbitrary application execution memory or every public egress
queue. The separate MCP preflight cannot qualify concurrent sustained
MCP traffic. Each deployment profile needs its own evidence. These
remain blockers for full P04 even with a successful instrumented repeat.

The signed capacity, duplex cancellation and resumption, payload
integrity, credit release and drain checks passed. Each long run had
at most six edge connections and 30 simultaneous exchanges. All opened
credit slots closed. Every provider drained, response buffers returned
to the idle pool, both leases were released and no managed process or
joint socket remained after shutdown. The slowest measured release
was 675 ms rounded up. Rebuilding without the joint observer and
running `queues-off` succeeded on 436 of 436 measured offers and all
524 including warm-up and drain. These observations qualify removal
of the instrumentation in the isolated lab only.

## Replay and reproduce

Replay the stored evidence from the standalone repository root with
Python 3.10 or later. This uses no server, certificate or network.
A nonzero verifier exit is expected for this archive. The independent
comparison of the regenerated report includes the hashes of the stored
raw files.

```sh
set -eu
raw=benchmarks/results/2026-12-27-http3-joint-memory
out=$(mktemp)
rc=0
python3 scripts/summarize_http3_joint_memory.py "$raw" > "$out" || rc=$?
test "$rc" = 1 && test -s "$out" && cmp "$raw.json" "$out"
```

For a fresh run use an isolated clean checkout on the same Apple Silicon
lab host with the [deployment image](http3-deployment-tls.md#reproduce),
the offline pinned Go cache and [certificate setup](http3-backpressure.md#reproduce-or-roll-back).
Use a new absolute Docker-shared scratch directory outside the checkout
and set `certs` and `lab_host` privately. The shell below uses a checkout
that includes the reporting utilities. The archive records the exact
revision of the measured binaries separately. Build paths can change
Go's module replacement stamp. Use the same binaries within one series.

```sh
set -eu
export lab_host certs
base=$scratch
raw=$base/observations
mkdir "$raw"
build_probes() (
  mkdir -p "$scratch/tools"
  overlay=$(python3 scripts/http3-buffer-lab/build_overlay.py "$scratch/overlay" --queues "$@")
  cd scripts/http3-edge
  export GOOS=linux GOARCH=arm64 CGO_ENABLED=0 GOPROXY=off GOSUMDB=off
  go build -mod=readonly -trimpath -modfile "$scratch/overlay/lab.mod" -overlay "$overlay" \
    -o "$scratch/tools/edge" .
  go build -mod=readonly -trimpath -modfile "$scratch/overlay/lab.mod" -overlay "$overlay" \
    -o "$scratch/tools/resource-client" ./cmd/resource-client
)
export scratch="$base/joint"
build_probes --joint
name=pressure sh scripts/http3-buffer-lab/run_pressure.sh joint-pressure
mv "$scratch/pressure" "$raw/pressure"

docker run --rm --network none --read-only --pull=never --cap-drop ALL \
  --tmpfs /tmp:rw,nosuid,nodev,noexec,size=16m --mount "type=bind,src=$PWD,dst=/repo,readonly" \
  --workdir /repo --env HOME=/tmp --env PYTHONDONTWRITEBYTECODE=1 \
  app-engine-http3-debian-deployment:local /opt/hybrid-python/bin/python \
  scripts/http3-buffer-lab/joint_framing.py > "$raw/framing.json"

for name in full control repeat
do
  export name
  profile=joint-full
  if test "$name" = control
  then
    profile=candidate
  fi
  python3 scripts/http3-buffer-lab/queue_build.py "$scratch/tools" "$(git rev-parse HEAD)" \
    > "$scratch/$name.stamp"
  cmp "$scratch/$name.stamp" "$raw/pressure/queue-build.json"
  sh scripts/http3-buffer-lab/run_pressure.sh "$profile" &
  trial=$!
  until test -d "$scratch/$name"
  do
    kill -0 "$trial" || exit 1
    sleep 1
  done
  python3 scripts/http3-buffer-lab/host_context.py "$scratch/$name" > "$scratch/$name.host" &
  monitor=$!
  wait "$trial"
  wait "$monitor"
  mv "$scratch/$name.host" "$scratch/$name/host-context.jsonl"
  if test "$name" = control
  then
    mv "$scratch/$name.stamp" "$scratch/$name/queue-build.json"
  fi
  mv "$scratch/$name" "$raw/$name"
done

export scratch="$base/rollback-tools"
build_probes
name=rollback sh scripts/http3-buffer-lab/run_pressure.sh queues-off
mv "$scratch/rollback" "$raw/rollback"
python3 scripts/summarize_http3_joint_memory.py --fresh "$raw" > "$base/comparison.json"
```

The fresh replay accepts plain JSONL or gzip files and requires all five
current trials. It omits the obsolete pilot. The ordinary Go lab remains
off by default. To remove the reader, omit the joint profile. To remove
the compiled observer additions as well, omit `--joint` at build time.
The rollback trial retains the older queue instrumentation and cooperative
credits. Omitting both overlay options restores the earlier live-buffer
observer. The normal server path uses none of these overlays.
