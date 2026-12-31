# Static file worker screen

The [scheduled-reader experiment](../superpowers/specs/2026-12-31-http3-demand-delivery.md)
used the [sealed Linux setup](http3-delivery-linux.md) and the same
strict hybrid policy. After two [stopped probes](../superpowers/specs/2026-12-31-http3-worker-cleanup.md)
the revision `c6f12a984b3ad8c9b46425a3fabe1e01899e4853` verified
[all 512 metered requests plus 32 primes](../../benchmarks/results/http3-static-delivery/worker-probe-3/).
The two Go arms used the same binary and launcher. The worker arm
also had `APP_ENGINE_HTTP3_STATIC_WORKER=1`. Both were compiled with
static batching, static leases and H3 identity reuse. The only functional
difference was the opt-in Python reader. The switch is disabled by
default. Remove it to use ordinary Starlette reads.

The [timed run](../../benchmarks/results/http3-static-delivery/worker-timing-3/)
verified 24,576 requests and 384 warm-ups across twelve blocks without
CPU throttling. Of 6,240 exchanges in the worker arm, 6,239 admitted
and completed a worker transfer. One late FIN took the verified fresh
path and remained in all measurements. Peak active workers reached
five of eight. No worker pool overflow, failed send, interrupted worker
or retained worker was reported. These results cover regular files on
the sealed guest. They give no bound for slow or remote storage.

**Retain for confirmation.** Versus the same Go build without the
worker, warmed throughput improved 12% on large JSON and 10% on files.
Serving CPU fell 10–11%. Both first-body and completion p95 improved.
Against Caddy H3, first-body p95 improved but throughput, CPU and total
p95 were inconclusive. Against nginx H2 the worker still cost 9–13%
more CPU per success. Its file throughput and completion p95 were worse.
An activation decision would require substantially broader evidence.

Review identified two limitations in this revision. The two-millisecond
timer raced the first read, so it did not prove a strict cutoff under
delayed scheduling. A second cancellation could delay final worker
accounting past event-loop teardown. Retain these results as observations
of this build. Verify the corrections on an independent series before
drawing further conclusions.

The [larger study after both corrections](http3-delivery-confirmation.md)
includes first body and completion p99. It preserves all prior measurements.

## Ratios

Higher throughput and lower CPU and latencies are preferable. Values
are median paired ratios with 95% bootstrap bounds, 10,000 draws and
seed 20261222. Each cell contains 256 requests. No p99 is available.

| Pair | Workload | Throughput | CPU per response | First byte p95 | Completion p95 |
| --- | --- | ---: | ---: | ---: | ---: |
| worker/identity | JSON | 1.120 [1.053, 1.167] | 0.899 [0.873, 0.933] | 0.849 [0.787, 0.916] | 0.908 [0.872, 0.968] |
| worker/identity | File | 1.100 [1.074, 1.156] | 0.891 [0.857, 0.926] | 0.869 [0.787, 0.960] | 0.900 [0.862, 0.985] |
| worker/caddy | JSON | 1.001 [0.935, 1.029] | 0.998 [0.973, 1.064] | 0.839 [0.815, 0.937] | 1.025 [0.926, 1.155] |
| worker/caddy | File | 0.990 [0.942, 1.059] | 1.018 [0.975, 1.053] | 0.922 [0.819, 0.953] | 1.004 [0.960, 1.079] |
| worker/nginx | JSON | 1.015 [0.959, 1.047] | 1.091 [1.072, 1.144] | 0.919 [0.878, 0.997] | 1.058 [0.988, 1.202] |
| worker/nginx | File | 0.963 [0.940, 0.993] | 1.132 [1.099, 1.162] | 0.932 [0.902, 1.003] | 1.153 [1.083, 1.228] |
| identity/caddy | JSON | 0.884 [0.839, 0.927] | 1.112 [1.089, 1.191] | 1.015 [0.998, 1.059] | 1.129 [1.082, 1.200] |
| identity/caddy | File | 0.891 [0.875, 0.913] | 1.135 [1.126, 1.155] | 1.058 [0.989, 1.124] | 1.116 [1.040, 1.165] |
| identity/nginx | JSON | 0.909 [0.865, 0.958] | 1.237 [1.204, 1.279] | 1.090 [1.004, 1.221] | 1.212 [1.087, 1.302] |
| identity/nginx | File | 0.865 [0.839, 0.913] | 1.266 [1.247, 1.323] | 1.142 [0.987, 1.215] | 1.291 [1.198, 1.330] |

## Medians

Each column is a separate median over blocks. CPU is in milliseconds
per success and latency in milliseconds. The full
[summary](../../benchmarks/results/http3-static-delivery/worker-timing-3/summary.json.gz)
includes every paired ratio. Use the [replay test](../../tests/test_http3_worker_evidence.py)
to verify receipt pins, per-response timings, budgets and exact work.

| Arm | Workload | Requests/s | Engine CPU | Edge CPU | CPU total | First byte p95 | Completion p95 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| nginx | JSON | 378 | 2.434 | 1.450 | 3.868 | 6.241 | 15.711 |
| nginx | File | 393 | 2.370 | 1.440 | 3.811 | 6.206 | 15.546 |
| caddy | JSON | 388 | 2.227 | 2.049 | 4.275 | 6.656 | 17.158 |
| caddy | File | 380 | 2.225 | 2.021 | 4.250 | 6.498 | 18.065 |
| identity | JSON | 348 | 2.694 | 2.067 | 4.756 | 6.802 | 19.286 |
| identity | File | 342 | 2.773 | 2.103 | 4.876 | 6.887 | 20.068 |
| worker | JSON | 381 | 2.270 | 2.048 | 4.330 | 5.889 | 17.844 |
| worker | File | 380 | 2.266 | 2.051 | 4.299 | 5.771 | 17.901 |

To reproduce use this clean revision and the pinned host and images.
Supply a private absolute scratch folder. Set `PROBE_SHA256` to the
block digest printed after the first command succeeds.

```sh
python -B scripts/run_http3_delivery_guest.py --design worker --output "$LAB/probe"
python -B scripts/run_http3_delivery_guest.py --design worker --output "$LAB/timing" \
  --probe "$LAB/probe" --probe-sha256 "$PROBE_SHA256"
python -B scripts/http3_delivery_replay.py "$LAB/timing" "$LAB/probe"
```
