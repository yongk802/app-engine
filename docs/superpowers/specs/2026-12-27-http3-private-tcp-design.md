# All private TCP sockets in the isolated App Engine lab

Continue atrium-yzhv0r.15 from the [dispatch report](../../transport/http3-dispatch.md).
The original workload and H2 preflight failures remain failures. The new
experiment asks whether the private socket change helps at full coverage,
whether pressure cancellation is reliable, and whether load delivery is
repeatable with dedicated guest CPUs. It cannot qualify a deployment.

## Scope and controls

Use the same local Debian image filesystem, kernel version, four virtual
CPUs, public chain, strict hybrid TLS, dedicated MCP gateway, controlled
managed app and networkless topology. Give only the test VM its own
resources. Do not change host scheduling, stop other work or use a
shared Linux VM for the isolated measurements. Verify guest CPU
allocation, actual task masks, memory, runnable wait, throttling, gaps
and cleanup. Physical macOS cores remain shared.

Cover both ends of Go to engine mTLS including the startup probe, the
engine to managed HTTP application hop, and nginx to dedicated MCP mTLS.
Keep front-end TCP, QUIC, Unix credits, production defaults and security
policy unchanged. Check live socket behavior and record any difference
between direct readback and source-only evidence. The existing lab
profile remains the rollback.

Keep the protected identity boundary at 16, with six short slots per
lane, ten short offers per second, eight replacement SSEs and one
1 MiB upload every five seconds. Retain every 200th datagram drop in
both directions, all byte limits, pressure probes, timeouts and the
prior RSS and queue checks. Log no secrets, identities, request content
or private key material.

## Order and assessment

Reproduce the historical cancellation path with the original deadlines.
Distinguish the client result, private delivery, producer terminal
state and sampler failures, including an independently forced error
path in tests. Preserve all failed attempts and distinguish missing
data. Exercise bounded repeat cancellation under the same budgets.
Do not relax the observation interval or hide a failed preflight.

Validate the guest, measurement, cancellation and rollback in short
tests. Then run the same binaries serially in control / all-on /
all-on / control order on fresh, dedicated four-vCPU guests. Keep
the CPU placement identical across the four trials. Each has five
minutes of warm-up and 30 minutes of measurement. Compare each
lane's p50, p95, p99, miss counts, matched pressure, resource and
cancellation results. Require no failed offers, all normal gates
and confirmed socket policy for a clean target run. Preserve failed
runs. Give no release credit for unmatched or partial observations.
Use an explicit separate diagnostic if a material flaw prevents a
valid comparison. Keep Go off and leave Atrium untouched.
