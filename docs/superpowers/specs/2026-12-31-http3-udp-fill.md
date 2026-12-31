# Isolate compiler effects and UDP occupancy on native Go

The [four-way trial](2026-12-31-http3-edge-cpu.md) stopped on a
[control failure](../../../benchmarks/results/http3-static-delivery/linux-edge-cpu-stopped-2/block-11.json.gz)
at `233029ce4180c552d555bb55ee52105774f41a72`. nginx H2 returned a 502 at
file index 121. The proxy counted a premature close reading upstream
headers. Engine error counters stayed at zero. The failed control
is unresolved. Do not retry it or complete the four-way series
with different data. Four finished blocks remain descriptive only.

Use a **new native-only diagnostic** to isolate whether the compiler
reduces CPU. Start over with fresh observations and training data.
Retain both original network seeds and the exact order of Go builds
within each original block, excluding both proxies for the entire
series. Neither proxy is launched. Keep the same one-processor Go
setting, hybrid-required private mTLS, identity and payload checks,
worker and buffer limits, four clients, both bodies, four primes per
cell, time limits and teardown checks. Configure 25 ms and 0.5% loss
per direction and require each measured direction below 1% per arm.
Keep the previous study's stop rule. No retry of failed work.

Run two separate 32-request socket observations per cell, two
200-request CPU profiles per cell, then compile with fresh merged
profiles. Run two 32-request preflight pairs then twelve independent
200-request comparison pairs, for 9,600 timed responses plus 192
primes. Use the original 10,000 paired bootstrap draws and require
a stack CPU upper bound below 1 on both workloads, rate lower bound
at least 0.95 and four latency upper bounds at most 1.10 against
ordinary Go. Report absolute changes as well as uncertainty. A
passed test would only establish a within-Go improvement. It cannot
qualify Go against the incumbent or override the failed control,
the release CPU gate or other security and reliability requirements.
No production changes follow solely from this diagnostic.

## Occupancy in the two untimed socket observations

Count only the following aggregates, including connection setup and
shutdown, inside a dedicated test executable.

* Use the same Linux `ipv4.PacketConn.ReadBatch` used by quic-go
  v0.67.0. Check all eight slots were offered. Record one bin for
  each positive return size. A full return is necessary for more
  slots to help that read. It does not prove more data was available.
* Verify the backing capacity of every UDP_SEGMENT send is the
  provider's 20 KiB. Count writes ending in a short segment. For
  writes ending in a full segment, count those with insufficient
  room for one more full segment. Only that last group can stop
  because of capacity alone. Congestion, pacing, data or ECN can
  also end a batch. Do not infer the actual stopping cause.
* Count entries into the underlying write that overlap another
  write at this wrapper. This cannot see work still in the
  provider's per-connection queues. Do not infer a possible
  saving from call counts or introduce a wait to gather writes.

No data, addresses, per-connection identifiers or timestamps of
individual operations are retained. The socket observer is absent
from ordinary builds. Roll back by omitting this test command.

## Socket observer correction

The [first observer](../../../benchmarks/results/http3-static-delivery/linux-edge-cpu-native-stopped-1/block-01.json.gz)
on `96f14aba60e934ba71f155282e9c7aedb458f4f9` completed 64 requests and
stopped without a valid meter on shutdown. A separate private
Linux ARM64 test reproduced a return of −1 with a deadline error
when [quic-go stops reading](https://github.com/quic-go/quic-go/blob/v0.67.0/transport.go#L468-L483).
The observer had classified all negative counts as invalid. Count
one such terminal wake-up separately only after an explicit
immediate read deadline. Preserve the underlying result and reject
any further reads, unexpected errors or invalid counts. The failure
has no measurement credit. Start with fresh profiles and unchanged
workloads, limits, preflight checks, stop rule and thresholds.
