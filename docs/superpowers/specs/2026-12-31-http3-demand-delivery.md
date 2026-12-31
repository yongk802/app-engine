# Static delivery with one file worker per active response

## Producer results

The [scheduling microprofile](2026-12-31-http3-producer-cost.md) at
`a15fb2d457b88612093999455f413f57b6e3cf38` verified 4,608 measured file responses
and 144 primes using Starlette 1.10.0 on Python 3.15.2. Each response
had 16 full 64 KiB reads and one final empty read. Re-run the
[driver](../../../scripts/http3_delivery_producer.py) with
`python -B scripts/http3_delivery_producer.py --output "$LAB/producer"`.
See the [measurements](../../../benchmarks/results/http3-static-delivery/producer-scheduling/)
and [independent replay](../../../tests/test_http3_delivery_producer.py).

| Reader | Responses/s | CPU ms/response | First data p50 ms | Completion p50 ms |
| --- | ---: | ---: | ---: | ---: |
| Standard | 677 | 1.678 | 0.912 | 5.272 |
| Executor per read | 772 | 1.653 | 0.926 | 4.903 |
| Single worker on demand | 905 | 1.560 | 0.875 | 4.252 |

| Pair | Throughput | CPU per response | First data p50 | Completion p50 |
| --- | ---: | ---: | ---: | ---: |
| Executor / standard | 1.077 [1.045, 1.119] | 1.003 [0.969, 1.016] | 1.055 [0.973, 1.079] | 0.925 [0.908, 0.950] |
| Demand / standard | 1.257 [1.221, 1.326] | 0.920 [0.882, 0.986] | 0.993 [0.935, 1.024] | 0.808 [0.779, 0.840] |
| Demand / executor | 1.179 [1.136, 1.199] | 0.911 [0.885, 1.013] | 0.952 [0.885, 1.023] | 0.848 [0.835, 0.919] |

Only the single-worker variant met both prespecified criteria compared
with standard dispatch. This justifies an opt-in network trial. It does
not isolate the entire residual CPU gap. It excludes TLS, sockets,
authorization, application discovery and real clients. No throughput
claim for the product follows.

## Full-stack experiment

Limit this to the same double opt-in private lab, with one extra
`APP_ENGINE_HTTP3_STATIC_WORKER=1` switch. Require hybrid mTLS, no
public or managed credit mode, no credentials and no extended privilege.
Use the exact existing positive static route check, per-request app
authorization and discovery. Preserve Starlette framing, timing of the
first chunk, headers, disconnect handling, 64 KiB file chunks and the
edge's original budgets. Only the local direct regular files in the
existing 64 KiB through 16 MiB range can opt in. No caching, read-ahead,
growing queues or per-client polling threads. Require file identity at
open. Bound active workers at eight. Use the ordinary path on saturation.
Test cancellation during a read and while blocked on send, reader
failure, descriptor replacement, ordinary requests and shutdown. Count
active, peak, admitted, fallback, completed and failed transfers without
paths, client identifiers or secrets. Require every eligible enrollment
and zero outstanding workers at teardown. Roll back by clearing the
extra switch.

Repeat the [Linux study](2026-12-31-http3-delivery-guest.md) with the
[same fresh fallback verification](2026-12-31-http3-delivery-fresh-accounting.md)
and four arms in order of indices. Use nginx H2, Caddy H3, combined
Go H3 with identity reuse, then the identical binary with the extra
worker switch. Only large JSON and file downloads. First require a
byte-verified and fully metered four-client probe with 32 requests
per cell warm and fresh plus four primes in each warm cell. Follow
with twelve warm timing blocks of 256 requests for each of the eight
arm and workload combinations, four clients and four primes. Rotate
0, 1, 3, 2 by one per block and reverse workload order every other
block, inverting this pattern every four blocks. Reuse the same
pairing, error policy, host, CPU isolation, client, zero added loss,
timing builds without delivery meters and estimator. Keep all outcomes.
A benefit requires both the CPU and throughput intervals to favor the
new path over the exact prior build. A release gain additionally
requires the incumbent and Caddy comparisons and all original gates.
If promising, confirm separately at higher volume including p99 and
conventional protocols. A diagnostic cannot change a qualification gate.
