# Fewer Go processors on a delayed link

**Keep automatic scheduling unchanged and Go off by default.**
On the private Linux link the native edge at one logical Go
processor used **20.6% less CPU per file** across the server stack
than the same candidate at its automatic limit of two. It saved **6.4%**
on small engine metadata. Both throughput intervals include parity.
There is no demonstrated joint speed and efficiency gain on both
workloads against any control.

## What improved

With a 1 MiB file, reducing parallelism brought the median edge
cost from 28.73 to 21.32 ms of CPU per response. Python cost was
nearly unchanged. In separate tick measurements, kernel time
fell from 14.25 to 9.30 ms and user time from 14.45 to 12.18 ms.
First body data p95 improved 2.0% against automatic Go, with
the paired ratio bounded between 0.959 and 0.992. Completion
p95 did not show a clear change.

The following are paired median changes for Go at one processor
against the named control. The last column flags interval bounds
outside the delivery margins.

| Control | Body | Rate | CPU | First p95 | Completion p95 | Bounds outside margins |
|---|---|---:|---:|---:|---:|---:|
| nginx H2 | File | +53.4% | +169.2% | −29.2% | −36.7% | CPU |
| nginx H2 | Metadata | +9.0% | +34.6% | −1.3% | −1.7% | CPU |
| Caddy 1 H3 | File | −2.9% | 0.0% | +0.7% | +1.6% | None |
| Caddy 1 H3 | Metadata | −1.4% | +6.7% | +0.7% | +0.7% | CPU |
| Auto H3 | File | +1.3% | −20.6% | −2.0% | +0.5% | None |
| Auto H3 | Metadata | +1.2% | −6.4% | −0.2% | −0.2% | None |

Against nginx HTTP/2 the file rate increased **53.4%** and
completion p95 decreased **36.7%**. CPU per success remained
**2.69 times** as high. The candidate edge's user time alone
exceeded the full nginx and Uvicorn allowance in every file block.
Holding engine cost constant would require a further 76.5% median
reduction in edge CPU to reach the 10% margin. The corresponding
metadata reduction is 57.6%. Another change confined to Python
cannot solve the file cost problem.

Against equally limited Caddy, throughput gains remain unproven.
The file CPU ratio was essentially 1.00, with interval 0.982 to
1.017. Median file completion took 2.5% longer. For metadata,
the CPU ratio was 1.067 with an upper bound of 1.116, outside
the 1.10 margin. The extra cost of automatic Go against limited
Caddy is larger. Comparing different processor limits would
overstate the difference between the implementations.

The [full results](http3-delivery-link-scheduling-tables.md)
cover all six comparisons with both seed pairs. The prior
[Mac screen](http3-delivery-scheduling.md) found much slower first
data at one processor on a fast link. Both findings stand.
This setting applies to the entire edge process. Selecting it
from the latency of one client risks slowing other clients.
Keep it confined to the explicitly tagged test configuration.

## Checks and limitations

The [registered study](../superpowers/specs/2026-12-31-http3-delivery-link-scheduling.md)
used clean standalone revision
`13a9105c260b358e262cb6660136e90373711f0c`. Both Go treatments
used the same static batching, bounded one-attempt private mTLS
leases, narrowly scoped metadata reuse and checked worker settings.
The built-in scheduler report verified the initial value of two
and both selected and final values on every Go launch. The pinned
Caddy process confirmed its own one-processor setting. The two
server CPUs, two dedicated driver CPUs and guest quota stayed the
same. The setting limits Go parallelism without pinning an OS thread.

The [preflight](../../benchmarks/results/http3-static-delivery/linux-delivery-scheduler-probe/)
passed 512 requests and 64 warm-ups. File CPU fell by 27.8% and
25.9% against automatic Go on the two seeds. The slowest arm's
driver took 15.77 seconds. Both seeds met the conditions for
continuing. These observations were excluded from timing.

All **25,600 timed responses and 512 warm-ups** in
[16 new paired blocks](../../benchmarks/results/http3-static-delivery/linux-delivery-scheduler/)
passed. The 64 arms took 4,855 seconds combined. No requests were
retried, no CPU throttling was observed, no counted errors were
reported and all owned resources were released. Each arm restored
its link and removed both disposable containers. All first connections
verified TLS 1.3, X25519MLKEM768 and the requested HTTP protocol.
The prior [method](http3-delivery-path.md#what-ran) specifies the
frontend, distinct private-hop protections and four-client workload.

Configured delay was 25 ms each way with 0.5% loss per direction.
The table shows the range of actual percentages across arms,
including warm-ups, and total drops. Each direction remained below
1%. Offload settings, the local Linux guest and two shaper seeds
limit the scope of these results.

| Stack | Driver s | Client to edge % | Edge to client % | Client to edge drops | Edge to client drops |
|---|---|---:|---:|---:|---:|
| One H3 | 60.57–69.96 | 0.4998–0.5392 | 0.1996–0.2292 | 3,676 | 5,595 |
| Auto H3 | 62.33–69.86 | 0.4983–0.5403 | 0.2039–0.2299 | 3,713 | 5,630 |
| Caddy 1 H3 | 58.65–67.57 | 0.5000–0.5409 | 0.2017–0.2361 | 3,824 | 5,689 |
| nginx H2 | 89.20–108.33 | 0.4654–0.5309 | 0.2367–0.2878 | 1,576 | 6,592 |

The counts below include primes. Late means an end-of-stream
signal arrived too late for reuse. These requests followed the
ordinary fresh path with no second attempt. Every arm finished
with zero retained private sockets, zero active leases and zero
idle leases. Peak dedicated file worker use was four of eight.
All admitted workers finished, with no overflow or failures.

| Go variant | Body | New leases | Reuses | Late | Worker completions |
|---|---|---:|---:|---:|---:|
| One | File | 380 | 2,884 | 0 | 3,264 |
| Automatic | File | 377 | 2,886 | 1 | 3,263 |
| One | Metadata | 64 | 3,200 | 0 | N/A |
| Automatic | Metadata | 69 | 3,190 | 5 | N/A |

The intervals use 10,000 paired bootstrap resamples with seed
20261222. Each is pointwise. A joint gain requires a throughput
lower bound above 1, CPU upper bound below 1 and latency upper
bounds at most 1.10 on both workloads. A rate lower bound below
0.95 or CPU upper bound above 1.10 misses the applicable margin.
No p99 estimate is made from 200 responses per cell. No result
applies directly to production, interactive desktop sessions,
mobile devices, managed execution, uploads or MCP. There is no
change to [release readiness](native-readiness.md).

## Reproduction and rollback

Recheck the [summary](../../benchmarks/results/http3-static-delivery/linux-delivery-scheduler/summary.json.gz)
against the compressed file pins and original request timings on
the results branch. Canonical JSON digest
`e5e34fa54ed785b5bf2ebca97711ef125e9107df9fdfc270c20b4bee6d96e709`.

```sh
base=benchmarks/results/http3-static-delivery/linux-delivery-scheduler
python -B -m pytest -q tests/test_http3_delivery_link_scheduling*.py
python -B scripts/http3_delivery_path_review.py "$base" "$base-probe"
```

For new lab measurements use the exact measurement revision and
pinned offline [inputs](../../benchmarks/results/http3-static-delivery/linux-delivery-scheduler/plan.json.gz)
in a clean checkout. Use a private, absolute scratch directory
outside the checkout. Proceed only when the first command verifies
both seeds and prints `Continue to timing True`. Use the newly
verified preflight summary hash for `PROBE_SHA256`. The recorded
preflight digest is
`f5cdbe70c980ca52baba2bccf6e649e2a7f759844e89336ae849c46b08f7abc6`.

```sh
python -B scripts/run_http3_delivery_path.py --scheduler --output "$LAB/probe"
python -B scripts/run_http3_delivery_path.py --scheduler --output "$LAB/timing" \
  --probe "$LAB/probe" --probe-sha256 "$PROBE_SHA256"
```

The test uses the existing `appengine_schedtrial` build tag only
in the lab. Omit the tag and its linker option to remove the
scheduling experiment. Leave all experimental settings disabled
to keep the conventional service.

The [follow-up CPU investigation](http3-delivery-edge-cpu.md)
measured actual UDP batching, profiled the Linux edge and tested
profile-guided compilation with the same delivery protections.
