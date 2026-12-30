# Mixed traffic with 0.5% loss per direction

This experiment compares nginx over HTTP/2, Caddy over HTTP/3 and
the App Engine Go lab over HTTP/3. The [registered procedure](../superpowers/specs/2026-12-30-http3-mixed-replay.md)
covers the workload, input pins, ordering, traffic controls and commands.
Run the steps sequentially on the private lab. Go remains off by default.

The owner's loss limit excludes the frozen 1% profile. A shaped packet
drop setting of 0.5% in each direction is permitted. Report realized
loss separately. Reject a full comparison if any required direction
reaches 1%. Neither the two-seed schedule nor this loss treatment can
qualify P02 or P03.

## Establish the client and control

The [development probes](../../benchmarks/results/2026-12-30-readiness/mixed-early-chronology.json)
retain the initial shutdown failure. The first Caddy exchange returned
200 on H3. The Caddy process outlived the five-second stop deadline.
A separate wait-only diagnostic recorded a clean exit after 29.917 s.
It has no timing or cleanup credit. The corrected lab config set
Caddy's [HTTP grace period](https://github.com/caddyserver/caddy/blob/v2.11.9/modules/caddyhttp/app.go#L132-L138)
to two seconds. Shutdown starts after closing the workload clients.
The next probe passed the original deadline. This setting applies only
to the disposable benchmark. It is unsuitable as evidence of active
stream drain.

At `15fa8e353da3904f8cde76ffe92914128a7392d4`, the
[probe plan](../../benchmarks/results/2026-12-30-readiness/mixed-probe-plan.json) and
[handshake results](../../benchmarks/results/2026-12-30-readiness/mixed-probe-summary.json)
bind the source archives, client, Linux image and
[Go 1.27.5 package](http3-packaged-lab.md). The candidate uses
compatibility TLS on the browser edge with private mTLS. Use the
[separate TLS observations](http3-staged-assurance.md) for strict hybrid
negotiation. The shaping helper and workload used a disposable network
namespace with no external interface. Only loopback traffic was exercised.

| Probe | ALPN | Response | TLS | Cleanup |
| --- | --- | ---: | --- | --- |
| [nginx](../../benchmarks/results/2026-12-30-readiness/mixed-probe-arm-01.json.gz) | h2 | 200 | 1.3 | Verified |
| [Caddy](../../benchmarks/results/2026-12-30-readiness/mixed-probe-arm-02.json.gz) | h3 | 200 | 1.3 | Verified |
| [Go](../../benchmarks/results/2026-12-30-readiness/mixed-probe-arm-03.json.gz) | h3 | 200 | 1.3 | Verified |

These handshakes recorded zero drops in both directions. They establish
connectivity only. Replay the retained observations without Docker using
`.venv/bin/python -B -m pytest -q tests/test_http3_mixed_evidence.py`.
