# Isolated upload generator and short-request delivery

This diagnostic follows [the original paired comparison](http3-p04-upload.md).
The [design](../superpowers/specs/2026-12-30-http3-client-placement-design.md)
preserves its 20 pairs, two control repeats, six short workers per lane,
100 ms dispatch interval and one independent QUIC drop per 200 packets
in each direction. Both protocols schedule a 1 MiB upload every five
seconds alongside concurrent SSE and short requests. It adds a dedicated
guest CPU for the load generator. The physical host remains shared.

## Why the original 36 requests did not reach the server

Replaying the original 1,868 scrubbed files against the published compact
digests gives 504,000 scheduled short requests per protocol in the measured
windows. The clients did not send 18 on each protocol. All 36 records
end at wake with no worker, send, HTTP response or transport error.
The client [checks lateness before acquiring a slot](../../scripts/http3-edge/cmd/resource-client/main.go).
Neither outcome authorizes a replay.

| Reason | HTTP/2 | HTTP/3 | Evidence |
| --- | ---: | ---: | --- |
| Busy short slots | 14 | 14 | Six previous workers on the same lane were still serving requests in all 28 cases |
| Missed deadline | 4 | 4 | Both lanes missed the same four targets, waking 101.593 to 129.631 ms late |

The [short-request replay](../../benchmarks/results/2026-12-30-http3-isolated-client/shared-shorts.json)
contains the complete distribution including warmup and drain. In the
measured windows only 28 wakes had six visible workers. Every one was
refused locally. A worker retains its slot through emitting its result,
so observed unfinished work generally gives a lower bound on occupancy.

The 168 occupied slots at the 28 refused wakes represented **82 distinct
requests**. Of the snapshots, 90 were waiting for the managed application's
response headers and 37 were in private TLS. Counting each request's full
duration once, those two phases accounted for 40.7% and 30.4% of elapsed
worker time. The largest phase was backhaul TLS for 40 workers and the
managed exchange for 32. Elapsed phase durations include waiting and
scheduling. They cannot establish how long cryptographic computation took.

### Where delays accumulated

The [clock investigation](../../benchmarks/results/2026-12-30-http3-isolated-client/shared-clocks.json)
uses the [same window as the prior missed-offer analysis](../superpowers/specs/2026-12-30-http3-dispatch-timers.md).
From one second before each wake through 200 ms after it, at least one
engine-loop pulse was 100 ms late near 34 of the 36 misses, and near
1,306 of the 1,008,000 scheduled shorts overall. The sampler had such a
delay near 11 misses. The host probe had none near a miss. These windows
overlap. The counts identify associations and cannot assign causality.

In the four measured macOS timer gaps above the threshold, 42 short
requests were scheduled inside the guarded intervals. All finished inside
those intervals. A late host observation does not by itself establish a
pause of the guest. The engine loop recorded 78 delayed callbacks.
The guest charged roughly 10.22 s of thread CPU during their 12.67 s of
elapsed callback intervals. This accounting cannot identify what else
was executing on the host.

## What changed

[The launcher](../../scripts/http3-buffer-lab/isolated/run.py)
keeps four vCPUs by default. Only the named upload diagnostic can
select a fifth. The isolated runner verifies the online CPU set, then
starts the generator with taskset before its first thread receives
configuration. The engine, app, edge and sampler retain their old
affinities. The engine and Go runtime sources were unchanged at the
measurement revision `15d3c1079f01762b3f33e60312adc65dab6760c1`.

| vCPU | Work |
| --- | --- |
| 0 | Observer threads including fixed reader, ss, heartbeat, nginx |
| 1 | Go edge |
| 2 | Managed fixture |
| 3 | Engine |
| 4 | Resource client for capacity, pressure and sustained phases |

Two [preflights](../../benchmarks/results/2026-12-30-http3-isolated-client/preflight.json)
delivered 732 and 728 measured requests, respectively. Each checked the
generator before all eight launches received credentials and sampled
23 thread maps. All masks matched. The original four-CPU topology
checks correctly rejected the new placement. Their results are kept
separate from the five-CPU checks. Missing, empty or mixed masks and
gaps above two seconds invalidate the isolated evidence.

Each trial runs in its own loopback-only Linux arm64 guest. A uses ss.
B keeps ss and adds the fixed reader. Each diagnostic guest warms up for
300 seconds, then measures for 1,200. It cannot earn the 1,800-second
managed P04 decision. No failed workload, local refusal, warmup error,
late dispatch or slow upload is discarded. No release, default or
production configuration changes follow from these diagnostics.
