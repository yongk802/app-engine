# Where the Go edge spends CPU during delivery

Keep the private TLS policy and the current flush behavior. Both
profile passes suggest testing whether fewer Go scheduler workers
can save CPU, particularly on large H2 and H3 transfers. The counts
show where work occurs. They cannot tell how much time can be saved.

## Scope and validation

The [registered design](../superpowers/specs/2026-12-31-http3-delivery-cost.md)
follows the [matched comparison](http3-delivery-confirmation.md).
The clean measurement revision was
`a26fd873872fb250d37cb4d31feec8e206fbba3f`. The lab used an
M4 Max with 16 CPU cores and 64 GiB, Python 3.15.2, Go 1.27.5 and
quic-go 0.67.0 on macOS. Four clients used loopback without added
loss, TLS 1.3 with X25519MLKEM768, and a mutually authenticated
private TLS hop. All launches used the restricted worker treatment.
H1 and H2 used the pinned conventional driver with UDP disabled.
H3 used the local H3 driver with unadvertised UDP.

Each of six probes and 24 measured launches had its own server pair
and temporary certificates. Six warm probes verified 192 requests and
24 primes. Forward and reverse passes verified **79,872 responses and
72 primes** in total. Each large cell used 2,048 requests per pass,
warm metadata 8,192 and fresh metadata 1,024. All warm cells added
four primes. No delivery failed, no late FIN fallback fired, at most
four file workers ran together and all cleanup checks passed.

Only a tagged test executable started the CPU sampler. It included
startup and shutdown with no debug listener. The runner reduced
each private 0600 profile (maximum 4 MiB) using local
`go tool pprof -raw -symbolize=none`, removed the profile and retained
the [fixed predicates](../../scripts/http3_delivery_cost.py), histogram
counts, digests and delivery receipts. Branch checks also excluded
the profiled test entry point from normal builds. No timing under
profiling counts toward performance or release qualification.

## Overlap in the sampled stacks

Every one of the 16,014 samples in the two full passes had at least
one recognized symbol. The scheduler group includes network polling,
thread wakeups and parking. The syscall group includes runtime
calls. Percentages show the share of stacks containing each group,
including intersections. Columns overlap. H1 fresh metadata fell
short of the 100-sample requirement and remains descriptive.

| Case | Samples | Proxy flush | Handshake | Scheduler | Syscall | Scheduler with syscall | Network I/O | Proxy flush with I/O |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| H1 File warm | 475 | 1.1% | 0.0% | 23.6% | 91.2% | 16.0% | 75.2% | 1.1% |
| H1 1 MiB JSON warm | 478 | 1.7% | 0.0% | 23.2% | 89.1% | 15.1% | 74.1% | 1.5% |
| H1 Metadata fresh | 95 | 4.2% | 28.4% | 37.9% | 58.9% | 16.8% | 38.9% | 4.2% |
| H1 Metadata warm | 196 | 9.2% | 0.0% | 63.8% | 75.0% | 41.3% | 33.7% | 8.7% |
| H2 File warm | 1076 | 0.0% | 0.0% | 46.6% | 74.7% | 25.4% | 49.4% | 0.0% |
| H2 1 MiB JSON warm | 1065 | 0.0% | 0.1% | 49.7% | 72.2% | 25.2% | 47.1% | 0.0% |
| H2 Metadata fresh | 135 | 0.7% | 17.8% | 47.4% | 50.4% | 17.8% | 30.4% | 0.0% |
| H2 Metadata warm | 266 | 0.4% | 0.0% | 58.6% | 66.9% | 29.3% | 37.6% | 0.0% |
| H3 File warm | 5825 | 0.0% | 0.0% | 49.2% | 64.3% | 18.1% | 38.0% | 0.0% |
| H3 1 MiB JSON warm | 5726 | 0.0% | 0.0% | 48.4% | 65.3% | 17.8% | 39.3% | 0.0% |
| H3 Metadata fresh | 340 | 0.0% | 20.0% | 38.5% | 46.8% | 16.2% | 25.3% | 0.0% |
| H3 Metadata warm | 337 | 0.3% | 0.0% | 62.3% | 63.2% | 30.6% | 30.9% | 0.0% |

Only warm H1 metadata met the proxy flush review threshold in both
passes (7.5% and 10.7%). Nearly the entire 9.2% combined share also
contains network I/O. A small one-part response still has to reach
the client. With large H2 and H3 responses the proxy flush path was
at most 0.04% in either pass. Removing immediate delivery or buffering
more data has little support here.

Fresh H2 and H3 metadata met the handshake review threshold. These
stacks include certificate verification. The fresh workload changes
the public connection on every request. Opening a private connection
across those client boundaries would invalidate the binding tested
here. As the matched comparison shows, on Linux even a hypothetical
zero-cost edge would leave the engine over budget for fresh H3.
Preserve the private authentication and one-attempt contract.

In both passes scheduler frames appeared in 46–50% of large H2
samples and 48–50% of large H3 samples. The syscall intersections
explain part of those totals. A separate unprofiled experiment can
test actual CPU per success, throughput and response latency as a
function of scheduler parallelism. Lower CPU at the expense of
delivery, cancellation or safety would fail the goal.

## Reproduction

Use the clean revision, the [pinned conventional client and Mac
environment](http3-reference-cells.md) and a fresh directory under a
private absolute scratch path outside the checkout.

```sh
"$py" -B scripts/run_http3_delivery_cost.py --client "$client" --output "$LAB/edge-cost"
```

On the results branch, replay the [preserved receipts](../../benchmarks/results/http3-static-delivery/edge-cost/)
and recompute counts and trial eligibility offline.

```sh
"$py" -B -m pytest -q tests/test_http3_delivery_cost_evidence.py
```

The [follow-up scheduling screen](http3-delivery-scheduling.md) tested
these leads without CPU sampling and retained every workload result.
