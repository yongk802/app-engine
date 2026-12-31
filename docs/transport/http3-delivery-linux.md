# Static delivery on HTTP/3

Go remains off. These are diagnostic results under zero added loss on
one ARM64 Linux guest. The [native readiness decision](native-readiness.md)
and [conventional screen](http3-static-delivery.md) remain separate.

## Method

Follow the [registered design](../superpowers/specs/2026-12-31-http3-delivery-guest.md).
The Mac host used Apple M4 Max hardware, 64 GiB and an offline local
Docker daemon. Each fresh guest had two serving CPUs and two separate
load generator CPUs, a four-CPU quota and 1.5 GiB of RAM. Each arm ran
a single Uvicorn process and one edge on loopback. Python 3.15.2,
Uvicorn 0.54.0, Starlette 1.10.0, FastAPI 0.163.2 and OpenSSL 3.5.10
were common. The conventional controls used release `1d0b1a9` with
nginx 1.26.3 on H2 or Caddy 2.11.9 on H3 and plaintext private HTTP.
All Go arms used Go 1.27.5 and quic-go v0.67.0 with mutually authenticated
private TLS. The client checked TLS 1.3, X25519MLKEM768 key establishment,
AES-128-GCM, ALPN, the actual response protocol, connection reuse and
every expected byte. The ephemeral certificate chain used conventional
ECDSA signatures. Each arm used four workers and the three workloads
from the conventional study. The measurements include all serving CPU.

The [first attempt](../../benchmarks/results/http3-static-delivery/linux-attempt-1/)
on `f546ea6` stopped in block 7. The initial
[probe](../../benchmarks/results/http3-static-delivery/linux-probe-1/)
passed. Six complete blocks and the partial run are preserved. On
the combined arm, all 520 large requests including primes completed,
with 9 dials and 510 lease hits. One dispatch was unaccounted for.
A held first read reproduced this count gap. The original event
cannot be attributed. See the [accounting amendment](../superpowers/specs/2026-12-31-http3-delivery-fresh-accounting.md)
and [failure replay](../../tests/test_http3_delivery_stopped.py).
No data from that attempt enters the estimates below.

The corrected probe on `dfff94a` delivered all 1,152 timed requests
and 72 warm-ups with a delivery meter on the four Go builds. Each of
the 108 warm exchanges in each Go build had one upstream request write
and a confirmed hybrid backhaul. For 72 large responses, both lease
builds used eight private handshakes and 64 hits. Every one of the 36
metadata requests used a new private handshake. All 96 fresh exchanges
per Go build used separate private handshakes. Batching changed body
writes on the 108 warm exchanges from 4,644 to 2,412 and explicit
flushes from 4,752 to 2,520. The client and the controls exercised
real H3, except for the intentional nginx H2 control.

## Outcome

All **55,296 timed responses and 864 primes** in twelve corrected blocks
verified. No cgroup CPU throttling was recorded inside any timed cell.
No forced cleanup or retained lease was observed. Each lease build
handled 6,240 large requests including primes. Lease alone used 98 dials,
6,140 hits and two explicit fresh fallbacks. Both used 99 dials, 6,138
hits and three explicit fresh fallbacks. All five fallbacks cost time
and CPU, received valid responses over verified private TLS and ended
their incoming body with a clean empty FIN after the probe timed out.
The probe used a two-millisecond timer. Go could select a ready read
when the timer was also ready, so this build cannot establish a strict
cutoff. We cannot distinguish
network timing from scheduling delay at that boundary.

Batching and reuse together raised throughput on the two large workloads
by 28–35% and reduced total CPU per success by 23–27% relative to the
corrected stock Go build. The additional batching benefit over reuse
alone was clear on large JSON throughput and CPU and both first-byte
p95s. It was uncertain on file throughput and CPU.

**Hold activation.** Against nginx H2, the combined HTTP/3 path lost
7–10% throughput and used 22–26% more CPU for the two large workloads.
For these same workloads the combined vs Caddy H3 intervals include
parity for throughput, total CPU and both p95s. Neither comparison
establishes a release gain. Small engine metadata took 5.41 times
the CPU per response of nginx H2 and 3.48 times that of Caddy H3.
Each measured Go build opened a fresh private connection on every
H3 metadata GET in the probe. This is a candidate for a separate
empty-body check. The private hop remains mutually authenticated.

## Paired results

The following ratios use the median over complete pairs with 95%
percentile intervals, 10,000 resamples and seed 20261222. Higher
throughput is better. Lower CPU and latency are better. Each pair uses
one set of blocks. These intervals carry no simultaneous guarantee.
`both` means batching plus reuse. The file and JSON bodies are 1 MiB.
Each cell measured 256 requests. This does not support p99 or p99.9.

| Pair | Body | Throughput | CPU per success | First byte p95 | Completion p95 |
| --- | --- | ---: | ---: | ---: | ---: |
| both/stock | Metadata | 1.035 [0.876, 1.133] | 0.976 [0.905, 1.126] | 0.951 [0.850, 1.115] | 0.951 [0.850, 1.115] |
| both/stock | JSON | 1.280 [1.179, 1.394] | 0.767 [0.707, 0.821] | 0.651 [0.602, 0.716] | 0.824 [0.786, 0.883] |
| both/stock | File | 1.348 [1.157, 1.411] | 0.733 [0.706, 0.851] | 0.672 [0.618, 0.721] | 0.801 [0.741, 0.899] |
| both/lease | Metadata | 1.001 [0.939, 1.073] | 0.989 [0.940, 1.071] | 0.986 [0.884, 1.030] | 0.986 [0.884, 1.030] |
| both/lease | JSON | 1.044 [1.004, 1.087] | 0.927 [0.904, 0.981] | 0.880 [0.841, 0.970] | 0.944 [0.876, 1.019] |
| both/lease | File | 1.031 [0.954, 1.149] | 0.962 [0.880, 1.017] | 0.886 [0.853, 0.972] | 0.950 [0.906, 1.020] |
| both/caddy | Metadata | 0.289 [0.272, 0.336] | 3.484 [3.229, 3.781] | 3.407 [2.186, 3.597] | 3.407 [2.186, 3.596] |
| both/caddy | JSON | 0.972 [0.865, 1.020] | 1.064 [0.982, 1.158] | 0.856 [0.838, 1.035] | 1.016 [0.969, 1.105] |
| both/caddy | File | 0.867 [0.850, 1.071] | 1.138 [0.974, 1.185] | 1.005 [0.867, 1.070] | 1.164 [0.988, 1.195] |
| both/nginx | Metadata | 0.255 [0.225, 0.272] | 5.414 [5.109, 6.137] | 4.345 [3.911, 4.756] | 4.335 [3.902, 4.748] |
| both/nginx | JSON | 0.898 [0.853, 0.943] | 1.215 [1.195, 1.271] | 1.027 [0.986, 1.109] | 1.213 [1.166, 1.273] |
| both/nginx | File | 0.927 [0.854, 0.988] | 1.256 [1.171, 1.353] | 1.115 [1.078, 1.212] | 1.235 [1.115, 1.352] |
| lease/caddy | Metadata | 0.300 [0.267, 0.342] | 3.410 [3.236, 3.796] | 2.936 [2.241, 3.658] | 2.936 [2.241, 3.657] |
| lease/caddy | JSON | 0.933 [0.835, 0.983] | 1.124 [1.058, 1.221] | 1.018 [0.902, 1.125] | 1.107 [1.035, 1.180] |
| lease/caddy | File | 0.906 [0.803, 0.982] | 1.108 [1.033, 1.265] | 1.087 [1.019, 1.234] | 1.144 [1.036, 1.259] |
| lease/nginx | Metadata | 0.248 [0.223, 0.264] | 5.622 [5.167, 6.171] | 4.570 [4.103, 4.788] | 4.562 [4.094, 4.781] |
| lease/nginx | JSON | 0.844 [0.801, 0.913] | 1.339 [1.221, 1.416] | 1.158 [1.051, 1.242] | 1.233 [1.190, 1.450] |
| lease/nginx | File | 0.896 [0.847, 0.923] | 1.344 [1.228, 1.401] | 1.242 [1.150, 1.342] | 1.323 [1.181, 1.383] |

## Absolute medians

CPU is in milliseconds per success. Latencies are in milliseconds.
We took medians for each column separately. Component medians need
not sum to the median of the total. The paired effects above use
within-block ratios before taking the median.

| Arm | Body | Requests/s | Engine CPU | Edge CPU | Total CPU | First byte p95 | Completion p95 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| nginx | Metadata | 4692 | 0.212 | 0.050 | 0.263 | 1.090 | 1.092 |
| nginx | JSON | 352 | 2.603 | 1.566 | 4.152 | 6.489 | 16.736 |
| nginx | File | 335 | 2.562 | 1.592 | 4.151 | 6.283 | 17.184 |
| caddy | Metadata | 4031 | 0.231 | 0.180 | 0.411 | 1.498 | 1.498 |
| caddy | JSON | 337 | 2.546 | 2.347 | 4.895 | 7.220 | 19.055 |
| caddy | File | 337 | 2.590 | 2.318 | 4.917 | 7.153 | 19.529 |
| stock | Metadata | 1174 | 0.777 | 0.647 | 1.418 | 4.907 | 4.907 |
| stock | JSON | 253 | 3.678 | 2.953 | 6.632 | 10.301 | 24.425 |
| stock | File | 244 | 3.777 | 3.031 | 6.810 | 10.493 | 25.687 |
| batch | Metadata | 1192 | 0.774 | 0.636 | 1.409 | 4.882 | 4.882 |
| batch | JSON | 253 | 3.711 | 2.809 | 6.520 | 10.125 | 24.945 |
| batch | File | 254 | 3.784 | 2.810 | 6.600 | 9.939 | 24.259 |
| lease | Metadata | 1156 | 0.812 | 0.657 | 1.462 | 4.972 | 4.972 |
| lease | JSON | 300 | 3.015 | 2.480 | 5.495 | 7.719 | 21.605 |
| lease | File | 300 | 3.017 | 2.487 | 5.491 | 8.012 | 22.086 |
| both | Metadata | 1178 | 0.797 | 0.652 | 1.442 | 4.694 | 4.694 |
| both | JSON | 317 | 2.947 | 2.250 | 5.225 | 6.973 | 20.584 |
| both | File | 311 | 3.038 | 2.315 | 5.353 | 7.092 | 21.075 |

## Reproduction

The [probe](../../benchmarks/results/http3-static-delivery/linux-probe-2/),
[blocks](../../benchmarks/results/http3-static-delivery/linux-timing-2/),
[summary](../../benchmarks/results/http3-static-delivery/linux-timing-2/summary.json.gz)
and [pins](../../tests/test_http3_delivery_linux_evidence.py) can be
checked offline. Run the following at the App Engine root in the
development environment.

```sh
python -m pytest -q tests/test_http3_delivery_linux_evidence.py tests/test_http3_delivery_stopped.py
```

To make new measurements, use a clean detached checkout of
`dfff94a9338d68ee7ad954fe4b87521ca3371245` and the exact pinned local toolchain,
images, offline Go module cache and Python environment in the plan.
Use a private, absolute scratch directory outside the checkout. Set
`PROBE_SHA256` to the final block digest printed by the first command.
The timing command verifies the registration and successful probe,
including matching sources, platform, images and client.

```sh
python -B scripts/run_http3_delivery_guest.py --output "$LAB/probe"
python -B scripts/run_http3_delivery_guest.py --output "$LAB/timing" \
  --probe "$LAB/probe" --probe-sha256 "$PROBE_SHA256"
python -B scripts/http3_delivery_replay.py "$LAB/timing" "$LAB/probe"
```

This comparison covers warm static delivery and engine identity on a
single local system with zero injected loss. It does not measure mixed
traffic, mobile networks, interactive desktop sessions, external apps,
MCP, resumption, sustained resource limits or production hosts. The
control topologies differ in both protocol and private transport.
Nothing here changes P01 through P05 or the sub-1% per-direction loss
restriction. Roll back by leaving the lab switches unset and selecting
the conventional runtime.

The [identity follow-up](http3-identity-delivery.md) isolates the
additional private handshakes on small H3 requests. It covers warm
and fresh connections separately with 20 complete p99 pairs.
