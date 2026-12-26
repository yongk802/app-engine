# Go lab managed request admission

The opted-in Go lab handles authenticated managed proxy requests from HTTP/2
and HTTP/3 in one private Uvicorn listener. A process-local ledger enforces
16 active requests per authenticated identity across protocols and leases.
The route acquires a slot after session ownership, app grant and origin
authorization, before forwarding a request body to the managed application.
At capacity, HTTP 429 carries the error code `identity_concurrency_limit`.
There is no wait queue. A slot covers the private ASGI exchange through
upload and streaming response completion and is released if dispatch fails
or is cancelled. The public edge retains its shared request ceiling. The
conventional profile and the dedicated public MCP gateway use their existing
admission behavior. The Go lab stays default-off.

See the [Go lab configuration](http3-go-lab.md#managed-request-admission) and
the [previous sustained report](http3-resource-policy.md).

## Capacity regression

The lab established a publicly trusted TLS 1.3 chain with X25519MLKEM768,
one Go edge, a dedicated Nginx MCP gateway, and one App Engine state owner.
A signed owner and player each had two managed leases on the same synthetic
app. The probe verified the first event on every held SSE response before
sending a request on an alternate lease belonging to the saturated identity.
The other identity issued a short request on the same client transport while
all 16 holds were still open. A follow-up used the alternate lease after drain.

| Held streams | Protocol used for extra requests | Before | With admission | Other identity / after drain |
| --- | --- | ---: | ---: | ---: |
| 16 H2 | H2 | 200 | 429 | 200 / 200 |
| 16 H3 | H3 | 200 | 429 | 200 / 200 |
| 8 H2 and 8 H3 | H2 and H3 | 200 on both | 429 on both | 200 / 200 |

The pre-change runtime is `a92d69a`. The same harness ran the regression
against `a3a60fc`. The measured interval uses live client response streams
from first event to completion. The tests establish the App Engine request
budget on this listener. They do not count bytes queued on frontend QUIC
streams after a private ASGI response finishes.

[Pre-change receipt](../../benchmarks/results/2026-12-25-http3-identity-admission/before/before-summary.json)

## Sustained rerun

The measured revision completed the five-minute warm-up and 30-minute mixed
HTTP/3 and HTTP/2 run. The two lanes used the same public trust chain and
negotiated TLS 1.3 with X25519MLKEM768. It recorded 66,120 successful requests
from 66,141 measured offers.

| Workload | H3 owner succeeded / offered | H2 player succeeded / offered |
| --- | ---: | ---: |
| Managed SSE | 14,714 / 14,714 | 14,707 / 14,707 |
| Short requests | 17,989 / 18,000 | 17,995 / 18,000 |
| 1 MiB uploads | 357 / 360 | 358 / 360 |

The workload recorded 21 unexpected outcomes (15 HTTP 502, one transport error, 5 client queue misses). 3 additional unexpected outcomes occurred in warm-up. No measured request was refused by the new admission rule.
Observed SSE concurrency peaked at 8 and 8, averaging
7.530 on H3 and 7.525 on H2. The successful short-request
P95 was 62.39 ms on H3 and 62.19 ms on H2. P95 to the first
SSE event was 77.73 ms and 78.13 ms respectively.

| Component | First five-minute median RSS (MiB) | Last five-minute median RSS (MiB) | Change (MiB) | CPU time (s) |
| --- | ---: | ---: | ---: | ---: |
| App Engine | 94.38 | 94.63 | +0.25 | 351.83 |
| Go edge | 23.38 | 21.52 | -1.86 | 218.60 |
| Managed app | 53.24 | 53.03 | -0.21 | 85.03 |
| Nginx | 17.72 | 17.72 | +0.00 | 0.00 |
| Conservative sum | 189.15 | 186.94 | -2.21 | 655.46 |

Every component and the conservative sum passed the frozen RSS growth bound.
Shifting the windows five seconds in either direction preserved the RSS verdicts. The main measurement had
360 resource samples and a maximum interval of 5.055 s.
Both measured leases closed with HTTP 204, subsequent requests returned
HTTP 404, and the app was reaped in 570 ms. There
were zero active launches or owned processes after shutdown. The focused Go
suite and 48 Python checks passed. An empty launcher configuration still
selects conventional Uvicorn.

This run qualifies the managed per-identity admission check and measures the
Go candidate. The per-app execution and adapter byte budgets, queue accounting,
and matched incumbent sustained run remain open for full qualification.

[Machine-readable receipt](../../benchmarks/results/2026-12-25-http3-identity-admission.json) ·
[Raw observations](../../benchmarks/results/2026-12-25-http3-identity-admission)

## Reproduce

Use the [public-chain lab reproduction](http3-resource-policy.md#reproduce)
from the revision containing the admission policy. Build the resource client
from the same checkout. Pass `--capacity-only` to run the three bounded
admission checks without the sustained workload. The full verifier runs
these checks first and releases the two alternate leases before starting the
frozen five-minute warm-up and 30-minute candidate workload. Each authorized
lane offers eight replacement SSE streams, ten short requests per second
and one 1 MiB upload every five seconds. The default duration uses clean
loopback, with no injected packet loss. Store observations on container
tmpfs and copy them out when the run exits.
