# HTTP/3 delivery on a delayed, lossy link

**Keep Go disabled by default.** For a 1 MiB file, the combined
candidate improved throughput, CPU per response and completion
latency over previous Go. Against nginx HTTP/2 the file arrived
sooner at much higher CPU cost. Caddy HTTP/3 delivered a similar
rate. Neither the candidate nor either other H3 stack established
the required gains across both workloads against the incumbent.

## What a client would notice

With four active clients on this link, median file completion p95
fell from 2.57 seconds on nginx H2 to 1.66 seconds on the candidate.
The paired reduction was 35.9%. Caddy H3 reached 1.64 seconds.
The candidate used 3.2% less CPU than Caddy on files but took 2.4%
longer at completion p95. For the 39-byte engine response, the large
CPU savings over previous Go came with a 3.8% increase in p95.
Throughput on that response remained inconclusive against previous
Go and Caddy.

The table compares the combined candidate with each control. These
are median paired changes. Each row has 16 complete pairs. CPU
includes both server processes per verified response.

| Control | Body | Rate | CPU | First p95 | Completion p95 | Bounds outside margins |
|---|---|---:|---:|---:|---:|---:|
| nginx H2 | File | +52.2% | +238.6% | −26.0% | −35.9% | CPU |
| nginx H2 | Metadata | +11.3% | +32.6% | −1.4% | −1.7% | CPU |
| Caddy H3 | File | −2.4% | −3.2% | +1.9% | +2.4% | None |
| Caddy H3 | Metadata | −2.3% | −4.5% | +0.5% | +0.5% | None |
| Previous Go H3 | File | +4.1% | −11.8% | −3.5% | −2.0% | None |
| Previous Go H3 | Metadata | −1.9% | −67.8% | +3.8% | +3.8% | None |

The [full tables](http3-delivery-path-tables.md) show absolute
measurements, all six comparisons, intervals and both seeds.
The [registered diagnostic](../superpowers/specs/2026-12-31-http3-delivery-path.md)
requires a rate lower bound above 1, a CPU upper bound below 1 and
all four latency upper bounds at most 1.10 for **both** workloads.
A rate lower bound below 0.95 or CPU upper bound above 1.10 also
flags a missed margin. Only the file case passed the gain test
against previous Go. No comparison established a joint gain.
The candidate stayed inside the margins on both cases against
Caddy. This does not establish superiority.

## Where further work could matter

The edge alone cost **2.78 times** the entire nginx stack per file.
It exceeded the 1.10 allowance in every block. With the Python cost
held constant, the median required reduction in edge cost is
82.4% for files and 45.2% for metadata. The engine itself already
used about 4% less CPU for files than reference Uvicorn. Improving
the Python reader alone cannot close that gap.

The [process counters](http3-delivery-path-tables.md#exploratory-breakdown-of-file-edge-cpu)
put user time at 14.15 ms and system time at 14.05 ms per file on
the Go edge. Each component alone exceeded the entire incumbent
CPU allowance in all 16 comparisons, even after accounting for tick
precision. Caddy showed the same pattern. A useful next experiment
would have to reduce work on both sides of the system call boundary.

The candidate and Caddy spent about 28.5 and 30.0 ms of edge CPU
per file respectively. This comparison cannot separate the costs of
packet processing, encryption, reduced offloading and scheduling.
Investigate that edge work before spending more effort on private
connection lifetime or widening reuse. Keep the current identity
checks, single attempt and private mTLS. No change to authentication,
negotiation or retry policy follows from this result.

## What ran

Use [the plan](../../benchmarks/results/http3-static-delivery/linux-delivery-path/plan.json.gz)
and [the 16 paired blocks](../../benchmarks/results/http3-static-delivery/linux-delivery-path/)
from `94a68f5b15c02babaacd8ec4f564676240190cd3`. The guest
used Linux ARM64 on a 64 GiB M4 Max host. The edge and Python engine
shared two CPUs. The Go client used two other CPUs. Each arm started
in a fresh private network namespace. It had no published ports,
host mount or route to the external network. A separate restricted
helper configured the private loopback link and restored it before
the app stopped.

* nginx H2 and Caddy H3 used reference Uvicorn at `1d0b1a9` with
  a local plaintext HTTP/1.1 upstream. Both native builds used
  the corrected engine, the normal Go scheduler and a private
  hybrid-required mTLS upstream. These are stack comparisons.
* Previous Go was built without the delivery tags. The candidate
  enabled bounded response batching, one-attempt private leases,
  narrowly scoped metadata reuse and the checked file reader.
  Both used Go 1.27.5 and quic-go 0.67.0. The guest ran Python
  3.15.2, Uvicorn 0.54.0 and OpenSSL 3.5.10. The [worker study](http3-overflow-scheduling.md)
  covers delivery under higher concurrency.
* All clients checked TLS 1.3, X25519MLKEM768, AES-128-GCM,
  negotiated protocol, first body data, length, digest and EOF.
  The hybrid group describes key exchange. This experiment does
  not independently qualify private-hop negotiation or signatures.
  Each cell used four new front connections and four verified
  warm-ups. No timed request required a new front handshake.
* A balanced rotation of the four stacks crossed both workload
  orders and both seeds. Each cell issued 200 warm requests.
  All **25,600 timed responses and 512 additional warm-ups** passed.
  The arms took 4,933 seconds in total. No CPU quota throttling or
  counted proxy or engine error was observed. Both containers were
  removed after each arm. Neither the client nor the experiment
  retried failed work.

For every arm the target was 25 ms and 0.5% loss in each direction
on the frontend port. MTU was 1500, with TSO, GSO, GRO and UDP
segmentation disabled on loopback. This affects the private hop's
packetization too. The ranges are observed percentages including
warm-ups, measured separately in each direction. Drops are the
shaper counter totals by direction. Realized loss differed between
directions and stacks. All observations stayed strictly below 1%.

| Stack | Driver s | Client to edge % | Edge to client % | Client to edge drops | Edge to client drops |
|---|---|---:|---:|---:|---:|
| Candidate H3 | 62.02–69.09 | 0.5003–0.5415 | 0.2033–0.2292 | 3,712 | 5,637 |
| Previous Go H3 | 63.96–74.70 | 0.4995–0.5408 | 0.2164–0.2488 | 3,734 | 6,220 |
| Caddy H3 | 62.32–67.13 | 0.5009–0.5463 | 0.2087–0.2328 | 3,837 | 5,690 |
| nginx H2 | 91.35–109.12 | 0.4655–0.5298 | 0.2378–0.2884 | 1,571 | 6,606 |

### Private connections and resource checks

Including warm-ups, file traffic made 385 new private leases and
2,879 reuses. The checked worker completed all 3,264 reads, with
four of eight dedicated workers active at peak, no fallback and
no failure. Metadata used 66 new leases and 3,196 reuses. Two
late end-of-stream signals in blocks 8 and 12 took the fresh
private path. Those are separate first attempts. Every candidate
arm returned to zero active and idle leases and zero remaining
private sockets. This exercises four clients only.

### Initial stop and uncertainty

The [first preflight](../../benchmarks/results/http3-static-delivery/linux-delivery-path-probe-stopped-1/)
stopped after nginx returned one 502 during metadata warm-up.
The original logs were temporary. The cause remains unknown.
Its 32 successful files contribute nothing to the results above.
The new [count-only preflight](../../benchmarks/results/http3-static-delivery/linux-delivery-path-probe/)
passed 512 requests and 64 primes with no matching errors. Its
slowest driver ran for 19.07 seconds, below the registered
32-second cap. The timed run verified that preflight before
launch. A successful rerun cannot erase the first stop.

The median ratios use 10,000 bootstrap resamples of whole pairs
and seed 20261222. Bounds are pointwise. Repeated measurements
on one machine with two shaper seeds do not represent independent
device populations. There is no p99 estimate from these small
cells. The [unimpaired Mac results](http3-mac-delivery-controls.md)
show why the delayed-path advantage cannot be assumed on a fast
local link. No conclusions here cover uploads, managed sessions,
MCP, desktop interaction, mobile devices, sustained capacity or
Atrium. The [readiness decision](native-readiness.md) and all
release criteria remain unchanged.

## Verification

From the results checkout, verify the compressed file pins and
replay the workload, custody, traffic, CPU and interval checks.

```sh
base=benchmarks/results/http3-static-delivery/linux-delivery-path
python -B -m pytest -q tests/test_http3_delivery_path*.py
python -B scripts/http3_delivery_path_review.py "$base" "$base-probe"
```

The [summary](../../benchmarks/results/http3-static-delivery/linux-delivery-path/summary.json.gz)
has canonical JSON digest
`db691ad944acb91fd698cd935f94b9bd77f1285848904f3188c4b4d3daef9119`.
The [offline review](../../scripts/http3_delivery_path_review.py)
recomputes the comparisons from the blocks. Its margin calculations
are descriptive and cannot enable the service.

For new measurements use a clean checkout of the measurement
revision above, pinned local images, offline Go modules and the
recorded Python environment. Choose an unused private absolute
scratch path outside the checkout. Verify the preflight and set
`PROBE_SHA256` to its printed summary digest before timing.
The original preflight digest was
`5fa9251d967109d0cdab9a76f06762fb321660e649562c514c46e0e67cab58aa`.
Keep separate attempts in separate directories.

```sh
python -B scripts/run_http3_delivery_path.py --output "$LAB/probe"
python -B scripts/run_http3_delivery_path.py --output "$LAB/timing" \
  --probe "$LAB/probe" --probe-sha256 "$PROBE_SHA256"
```

To retain the conventional service leave the Go lab, UDP, static
lab, file worker and HTTP/3 advertisement disabled. Omit the
experimental tags to reproduce the unoptimized Go control.

## Follow-up

The [separate scheduler comparison](http3-delivery-link-scheduling.md)
found that a single logical processor cut CPU per file 20.6%
against automatic Go on this delayed link. It still cost 2.69
times the matched nginx and engine CPU. Keep the original results
and the automatic setting unchanged.
