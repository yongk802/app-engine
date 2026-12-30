# Conventional reference lane for the standalone transport

Freeze the [P01/P03 comparison](../../transport/acceptance-gates.v1.json)
before inspecting candidate throughput. Measure on the same Apple Silicon
reference host with a single test process group per server. Run sequentially
outside other pressure or performance sessions. No public sockets, traffic
shaping, remote systems or service state. Use a fresh private directory for
each arm. Revert by ending the experiment and leaving the launcher unchanged.

## Matched profiles

Use source from Git archives for the frozen incumbent
`1d0b1a9e606b6025f9ea930b3b681e81ec1ea445` and the integrated candidate
`e9502dd0d6167bb3336f3373a328b7415c17e69c`. Match the Python 3.15.2
environment, synthetic static app, loopback bindings, Go 1.27.5 client
and policy per block. Hold the same server certificate within a block.
For secured traffic require full verified TLS 1.3, X25519MLKEM768, the
selected ALPN and consistent negotiated cipher. Use new connections
without resumption or observed reuse on a primed connection per worker.
Record every failure and all connection counters. Use single-process
nginx directly in front of the reference Uvicorn for verified TCP.
The candidate includes its private mTLS cost.

| Lane | Reference | Candidate |
|---|---|---|
| Plaintext H1 | Direct Uvicorn | Direct Uvicorn at default settings |
| Verified H1, verified H2 | nginx plus Uvicorn | Go TCP only plus Uvicorn |
| Verified H1, verified H2 | Same nginx plus Uvicorn | Go H3 enabled, unadvertised, clients forced to TCP |

No public plaintext listener exists in the Go topology. The requested
H3-enabled plaintext comparison stays BLOCKED. Do not expose a second
listener or use a private bridge to simulate that profile.

## Sample and budget

Each protocol/arm runs 18 cells. Use all three baseline workloads, one
warm and one fresh mode and 1, 4 and 16 workers. Each full cell offers
1024 measured requests (at least 1000 successful observations for P99).
Verify every response byte and retain errors and timing. No P99.9 estimate.
Warm priming and teardown are outside timed work. Use total successful
requests divided by elapsed time, nearest-rank P99 to completion, and
total stack CPU per success. The client and coordinator are excluded.
Read user and system time for each owned server process separately with
Darwin proc_pid_rusage RUSAGE_INFO_V0. Confirm PID start time and executable
ownership at boundaries. Convert Mach ticks with mach_timebase_info and
calibrate against process CPU before each block. Record resolution and wall
brackets. Any missing, zero or backwards process CPU delta blocks CPU
credit. Polling overhead must be small relative to timed work.

Before measuring candidate results complete two same-source reference
passes per paired control block, reverse order on the next block, save
ratios and sample distributions. Diagnostic smoke results have no grade.
Before running the controls pin the exact client and runner hashes and the
24 ordered manifests. Arm order is deterministic and counterbalanced, with
identical cell permutations within each block. Collect the first 20 valid
blocks in order. Only independently evidenced loss of host or instrumentation
can invalidate a block. Keep each failed block and never replace a candidate
failure. Apply the frozen paired median, 10,000 bootstrap resamples and
95% intervals with seed 20261222. Throughput needs a lower bound of 0.95,
P99 and CPU an upper bound of 1.10. Distinguish FAIL and inconclusive results.
An integrity violation or unexpected fixture request error independently
fails that comparison. A static CPU check cannot certify mixed CPU.
