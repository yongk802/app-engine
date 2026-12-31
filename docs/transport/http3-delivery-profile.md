# Delivery during an upload

**The session carrying the upload had slower average short requests
in all 24 private-read runs.** Its most consistent extra delay accumulated
between the client issuing a short request and the app recording its
arrival. That interval includes client-library scheduling, the network,
the edge, the private connection, the engine and application dispatch.
The available markers cannot separate those costs. Changing how Go
reuses private sockets alone did not eliminate the delay.

This is an exploratory analysis of saved timestamps. It adds no runs
and changes no decisions in the [private read study](http3-private-read-study.md)
or the [mixed reference series](http3-mixed-reference.md). Keep Go and
advertisement off by default.

## Short traffic on the upload session

The app is the same for all four sessions. In each of eight epochs,
one rotates into the upload role. Each session opens an event stream.
The upload begins only after every stream has emitted its first event.
The client then schedules 64 short requests across the four sessions.
Group the 512 short responses by whether they share a session with
that epoch's upload. Preserve all offers, including responses completing
after the upload. This comparison uses **all** requests. The separate
study of the slowest 26 per run asks a different question.

For each arm subtract the mean of the 384 other responses from the
mean of the 128 on the upload session. Positive values mean slower
on the upload session. Each interval is measured separately. Medians
and endpoints below need not sum to the median or endpoints of the
full interval.

| Time in ms | Median difference | Range across 24 runs | Slower on upload session |
| --- | ---: | ---: | ---: |
| Scheduled time to enqueue | −0.064 | −0.303 to 0.186 | 7 / 24 |
| Enqueue to issue | 1.843 | −0.137 to 99.929 | 22 / 24 |
| Issue to app arrival marker | 13.810 | 7.067 to 37.095 | 24 / 24 |
| App marker to complete response | −0.398 | −1.805 to 5.737 | 10 / 24 |
| Scheduled time to complete response | 17.146 | 6.484 to 136.165 | 24 / 24 |

The issue-to-app gap persisted in both private TLS policies. The median
difference was 13.810 ms for fresh sockets and 13.905 ms for reuse.
The corresponding total differences were 18.317 and 14.848 ms. These
are within-arm contrasts, grouped by build. They do not override the
predeclared paired p95 decision. The 24 arms use 12 seed pairs, so
treating them as 24 independent replications would overstate confidence.

## Event delivery and upload completion

These observations use the six runs of the earlier diagnostic comparison
on the [packaged builds](http3-mixed-reference.md#matched-diagnostics-on-31-december).
The client requested 25 ms delay and 0.5% random loss per direction.
First event and stream completion are relative to the start of that
stream. For each stream take the largest gap between two events.
The table reports medians over 32 streams for each measure. Upload
time is the median of eight intervals from starting the paced 1 MiB
upload to receiving its response. The client sends 16 chunks at least
40 ms apart. The last column divides 512 successful shorts by the entire
eight-epoch batch duration, including startup and completion of the
streams. It describes achieved delivery at this offer schedule.
It cannot establish maximum server capacity or unpaced link throughput.

| Seed | Path | First event ms | Largest gap ms | Stream ms | Upload ms | Shorts/s |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 20261222 | nginx H2 | 64.712 | 95.577 | 1313.092 | 1158.114 | 36.515 |
| 20261222 | Caddy H3 | 62.385 | 31.473 | 1288.055 | 1015.569 | 41.733 |
| 20261222 | Go H3 | 66.242 | 50.317 | 1289.735 | 1793.108 | 33.269 |
| 20261224 | Go H3 | 66.676 | 31.115 | 1288.659 | 960.440 | 45.979 |
| 20261224 | Caddy H3 | 62.988 | 33.393 | 1299.410 | 1001.321 | 48.315 |
| 20261224 | nginx H2 | 64.983 | 92.684 | 1340.507 | 1247.603 | 36.953 |

Both H3 paths had smaller median worst gaps than nginx H2 on both seeds.
The Go edge reached the first event slightly later than either control
in both comparisons. Its upload was slower than both controls on the
first seed and faster on the second. The sample counts do not support
per-run p95, p99 or p99.9 estimates for stream or upload times.
In the separate Go read study the median of the 12 first-event medians
was 66.936 ms with fresh sockets and 66.925 ms with reuse. The two
studies use different application builds. Do not pair them.

## Reproduce from checked-in data

The [offline calculator](../../scripts/http3_delivery_profile.py) verifies the
pinned summaries, raw arm digests, requested and observed impairments,
eight epochs, completion, payload checks, teardown, timing order and
interval sums. The [derived receipt](../../benchmarks/results/2026-12-30-readiness/delivery-profile.json)
contains the arm results, driver revisions and both input summary hashes.
Use the original studies for the hardware, credentials policy, command
lines and binary pins. No listener or guest is used for this calculation.

```sh
.venv/bin/python -B scripts/http3_delivery_profile.py | cmp - benchmarks/results/2026-12-30-readiness/delivery-profile.json
.venv/bin/python -B -m pytest -q tests/test_http3_delivery_profile.py tests/test_http3_mixed_evidence.py tests/test_http3_read_evidence.py
```

A future diagnostic could keep the same offered work and permission
checks, and add monotonic markers for client transport entry, edge
receipt and private dispatch. Compare them under a fixed total connection
and worker budget before changing concurrency, prioritization or replay
policy. Preserve the original schedule and compute its endpoints separately.
