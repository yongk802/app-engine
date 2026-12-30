# Short slot wait v1

This client is a separate offline diagnostic. It never qualifies the original
series. From a clean standalone checkout, use a fresh private scratch directory
with cached Go 1.27.5 dependencies. The original comparison remains at
its registered Go 1.27.2 revision and keeps the existing nonwaiting client.
The resource policy summary rejects the alternate timing field to prevent
an experimental run from being scored as a standard qualification.

```sh
set -eu
umask 077
export GOMAXPROCS=1 GOPROXY=off GOSUMDB=off GOTOOLCHAIN=local GOWORK=off CGO_ENABLED=0
export PATH="$HOME/sdk/go1.27.5/bin:$PATH"
test "$(go env GOVERSION)" = go1.27.5
scratch=$(mktemp -d /private/tmp/app-engine-slot.XXXXXXXX)
dest="$scratch/build"
variant=$(nice -n 18 .venv/bin/python -B scripts/http3-buffer-lab/build_short_slot_wait.py "$dest")
(
  cd scripts/http3-edge
  SHORT_SLOT_BLOCK_NS='[[0,50000000],[10000000,90000000],[100000000,0]]' \
    nice -n 18 go test -mod=readonly -p 1 -count=1 -timeout=15s -run '^TestShortSlot' -v \
    -modfile "$dest/lab.mod" -overlay "$variant" ./cmd/resource-client
)
```

The optional replay accepts 1–1024 integer pairs of wake lag and remaining slot
hold in ns, each from zero to 60 seconds. Supply only synthetic durations.
The example admits one, expires one and skips one late wake. The replay uses
independent full windows. Earlier response completion provides an optimistic
lower bound on a slot hold because the worker must also emit its result.
Synthetic admissions cannot establish recovered deliveries or model feedback
from new work. The series tests separately exercise overlapping workers.

For a dedicated diagnostic build, use the existing isolated build recipe with
`$dest/lab.mod` for both tools. Use `$dest/overlay.json` for the edge and
`$variant` only for the resource client. Retain both digests and use a fresh
output group. Roll back by building the client with `$dest/overlay.json`.
The standard builder, client flags, six slots per lane and 12 s request timeout
are unchanged. Sustained mode requires the dispatch harness's `LAB_SCHEDULE=1`.

Short rows use `short_slot_wait_v1_ns` in place of `dispatch_ns` so registered
dispatch readers reject them. Keep one row per original `due` in each lane,
including all local and transport failures. Report elapsed time as `end - due`,
which includes scheduling and slot wait. Worker-only times still use `start`
and `end`. All stamps are integer monotonic ns. The independent `wake`, optional
`wait` on observing a full lane, `admission` on taking a worker and `timeout`
on a local cutoff distinguish the outcomes. A late wake or pre-send expiry
is a `schedule_miss`. An expired full wait is `client_queue_full`. A network
timeout retains the HTTP outcome `timeout` without a local cutoff stamp.

Both admission and the last check before `client.Do` must precede
`due + 100000000` on the recorded timeline and the original Go deadline.
A pre-send miss may therefore have an admission but no `send`. The latter
stamp describes a client attempt, never proof of delivery on the wire.
`end` precedes emission. A blocked emitter can still delay later offers.

## First replay on Go 1.27.5

At `9589f65c40949a3ed2d305f96f1dba2dc4c067bd` the Linux ARM64 builds
used a single byte-identical edge and distinct client binaries. The
[Go synthetic clock results](../../benchmarks/results/2026-12-30-readiness/slot-replay-9589f65.json)
were collected on Darwin ARM64. Each group used the 15 passing checks
above, including subtests. The original guest series stays unchanged.

| Independent simulated windows | Offers | Slot before cutoff | Full to cutoff | Already late |
|---|---:|---:|---:|---:|
| Shared CPU, all original misses | 36 | 16 | 12 | 8 |
| Dedicated client CPU, first control pair 01 | 47 | 33 | 12 | 2 |

Use [the recorded intervals](../../benchmarks/results/2026-12-30-readiness/slot-opportunities.json)
with `jq -c '.shared'` or `jq -c '.["isolated-pair-01-control"]'` as
`SHORT_SLOT_BLOCK_NS` above. Each first value is the measured wake lag in
ns. For a full lane the second value is the earliest same-lane completion
among six active workers minus the scheduled time and wake lag, rounded
to ns. Already-late windows use zero for the second value. No session
identifiers, requests or response contents are needed.

The replay lets a worker go at response completion. Real emission takes
additional time, and a newly admitted request can occupy a later slot.
This experiment therefore cannot establish a delivery gain, and it cannot
resolve cases where all workers remain busy or the scheduler wakes late.
Keep every miss in the original denominator. The ordinary summary rejects
the variant. Count any real improvement in a separate matched diagnostic.
