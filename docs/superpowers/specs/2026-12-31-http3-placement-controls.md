# Recheck CPU placement against both proxy controls

A [native placement comparison](2026-12-31-http3-cpu-placement.md)
alone cannot establish whether a gain transfers to a comparison
against nginx H2 or Caddy H3. Run a separate four-stack diagnostic,
including both shared and split Go. The earlier [nginx control
failure](../../transport/http3-delivery-edge-cpu.md#why-the-original-comparison-stopped)
remains failed. Do not reuse earlier pairs or change the reference.

Use the same new Go binary for both treatments, the same four
clients and server quota, reference processes, original timeouts,
hybrid policy, leases, payload checks, shaper and cleanup rules.
Use 25 ms delay and 0.5% configured loss each direction. Every arm
must measure strictly below 1% each way. The Go treatments use
one logical processor. Each proxy keeps its ordinary two-CPU mask.
Caddy uses one logical processor. No timing or socket observers.

Preflight both seeds with 32 requests per cell and four primes.
Run four fresh 200-request blocks selected before launch from the
existing link schedule, rows 1, 2, 7 and 8. Each stack occupies
each position once. Each ordered adjacency occurs once. Each
seed and body order combination occurs once. Split Go uses each
assignment twice. Keep all validation, including the 32 s preflight
limit, deadline check before each arm and stop on any error.
Preserve failed blocks. Do not retry or substitute a control.

Report point estimates of the paired rate, CPU, first data and
completion latency. Keep the raw intervals in the summary. Four
pairs on one host are descriptive corroboration only. They cannot
qualify a release or be pooled with the native-only series.
Check whether either Go variant uses at most 1.10 times the nginx
stack CPU while preserving speed. Require all original security
and operational gates before an activation decision. No host
changes. Omit this command to retain normal scheduling.
