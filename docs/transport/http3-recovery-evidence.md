# Transport recovery evidence

The December 30 trials verified local cancellation, reconnect, recovery
and cleanup on macOS ARM64. These are loopback subcases of
[Q-R01 to Q-R03](qualification-matrix.v1.json) on isolated state. Go stays
off by default. Required Linux and conventional platform coverage remains
separate. The owner limits loss to less than 1% in each direction, so
the frozen 1% impairment remains **BLOCKED**. These trials used no
network impairment.

## R01 · a committed write with no acknowledgement

The [private MCP trial](../../benchmarks/results/2026-12-30-readiness/ack-c6aa4b6.json)
used a scoped synthetic key, a separate mTLS machine listener and a
hybrid mTLS backhaul. The outer machine key exchange was X25519. The inner
exchange was X25519MLKEM768. Each role used TLS 1.3.

An independent observation of one atomic save preceded closing the
connection with its response unread. A fresh connection and one identical
retry recovered the committed receipt after 8.623 ms. The retry performed
zero additional saves. A late cancellation returned the committed outcome.
A second prepared operation raced cancellation. In this run publication
won and the second operation produced one save. The verifier binds the
observed decision to the originating request through its measured body
length and request correlation. The live race exercised one winner. The
[offline fixtures](../../tests/test_execution_ack_receipt.py) check both.
Three foreign-credential requests and one different-app request were
refused. The cleanup clock ended at 456.747 ms.

The shared idempotency scope is one engine and one prepared built-in
save. A lost network reply says nothing about whether another tool ran.
The trial disabled nginx request buffering only for this synthetic race.
See the [predeclared sequence](../superpowers/specs/2026-12-30-http3-execution-ack.md)
and [execution contract](execution-recovery.md).

## R02 · simultaneous streams and resource reclamation

The [two-trial smoke](../../benchmarks/results/2026-12-30-readiness/cancel-smoke-e5af2e8.json)
was followed by [1,000 cancellations](../../benchmarks/results/2026-12-30-readiness/cancel-e5af2e8.json)
in five profiles. Each profile had five consecutive blocks of 40. Each
block used one launch and one lease. H2 and H3 used one connection per
block through all cancellations. H1 used multiple connections. The Go
edge required hybrid TLS. The two conventional clients used plaintext
loopback H1.

| Client path | Observations | P95 upper bound (ms) | Slowest fresh reconnect (ms) | Slowest block including cleanup (s) |
| --- | ---: | ---: | ---: | ---: |
| Uvicorn direct | 200 | 2.611 | 5.169 | 5.869 |
| ASGI adapter | 200 | 4.140 | 4.330 | 5.684 |
| Go H1 | 200 | 3.651 | 4.182 | 5.908 |
| Go H2 | 200 | 5.226 | 4.094 | 6.060 |
| Go H3 | 200 | 4.681 | 4.162 | 6.016 |

Each clock began immediately before client cancellation and stopped only
after receiving the upstream cancellation observation. Polling and response
delivery are included. The 190th observation in sorted order is P95. The
slowest upper bound of all 1,000 was 17.424 ms. Every eight-event sibling
completed with exact bytes and ordering after its paired target reported
cancellation on the same child clock. Every follow-up verified the original
child before lease release.

For reconnect the client closed its transport, gated new local dials,
observed a refusal, reopened the gate and required a fresh verified result.
The ten-second cleanup check includes all 40 observations from before
client start through teardown. Measured separately, the longest interval
from lease release request to teardown was 738.422 ms. All 25 blocks
verified lease invalidation, stopped launch, retired process groups,
released listeners and zero active work. No lease was released to cause
the cancellations. This checks a client interruption on loopback. It does
not simulate a carrier handoff.

The [plan](../superpowers/specs/2026-12-30-http3-sibling-cancellation.md)
was frozen before the smoke run. A [later reporting change](../../scripts/verify_transport_cancel.py)
at `1fc1aab` keeps a known failure visible on a subsequent abort and
preserves partial timeout counters. The measured series completed at
`e5af2e8`. No sample was replaced. A shared host also ran a separate
Linux VM in warmup during this series. There is no comparative performance
claim or primary-impairment credit.

## R03 · process failures and reconnect

The [restart run](../../benchmarks/results/2026-12-30-readiness/restart-bd6f64a.json)
used a supervised test edge with advertisement disabled. The harness
verified a fresh H3 scoped operation after recovery. The two faulting
POST requests went through verified HTTPS/1.1. The
[plan](../superpowers/specs/2026-12-30-http3-execution-restart.md)
starts reconnect timing at observed replacement readiness. The last
column includes downtime from the original operation or shutdown trigger.

| Interruption | Observed outcome | Readiness (ms) | Reconnect from ready (ms) | Total to verified response (ms) |
| --- | --- | ---: | ---: | ---: |
| Managed child exited after recording its effect | 502, unknown, stale lease 409 | 302.935 | 52.375 | 355.309 |
| Go edge stopped after the next recorded effect | Reply lost, supervisor exited 1, stale lease 404 | 1,980.521 | 21.323 | 2,001.844 |
| Engine restarted after a committed save | Unknown on retry, unchanged save, stale lease 404 | 1,034.063 | 21.791 | 1,055.854 |

The edge outage therefore exceeded two seconds **from the trigger**.
The two-second reconnect budget applies from readiness. Both clocks are
retained. The private supervisor reaped its own Go child and verified
listener and process-group retirement. Abrupt termination cannot supply
a final Go counter snapshot. At final orderly exit the ledger, remaining
groups and active exchanges all reached zero. The previous in-memory write
reservation did not survive restart. Its saved bytes, file identity and
SHA-256 revision were unchanged after the retry. Revocation then returned
401. No externally visible action was retried by the harness.

The separate [active drain](../../benchmarks/results/2026-12-30-readiness/drain-macos-d7abe45.json)
preserves the observed shutdown cases. This series exercised an orderly
engine restart, managed process loss and abrupt edge loss. Host power loss
and abrupt execution-owner termination remain outside this subcase.

## Reproduce and verify

Use a clean checkout at the stated revision per row, the offline locked
CPython 3.15.2 environment, Go 1.27.2 with verified quic-go v0.67.0 in its
local module cache, nginx and an OpenSSL curl 8.23.0 with H2 and H3.
Select a new private output folder for each run. The interpreter, curl and
output variables below are absolute paths. Keep output outside the tree.

| Revision and offline checks | Live command after building |
| --- | --- |
| [c6aa4b6](../../benchmarks/results/2026-12-30-readiness/ack-tests-c6aa4b6.json) | `"$PY" -B scripts/verify_execution_ack.py --edge "$OUT/edge"` |
| [e5af2e8](../../benchmarks/results/2026-12-30-readiness/cancel-tests-e5af2e8.json) | `"$PY" -B scripts/verify_transport_cancel.py --client "$OUT/client" --edge "$OUT/edge" --curl "$CURL"` with `--smoke` first, then without |
| [bd6f64a](../../benchmarks/results/2026-12-30-readiness/restart-tests-bd6f64a.json) | `"$PY" -B scripts/verify_execution_restart.py --edge "$OUT/edge" --curl "$CURL"` |

```sh
umask 077
mkdir "$OUT"
export TMPDIR="$OUT" GOMAXPROCS=1 CGO_ENABLED=0 GOWORK=off GOENV=off
export GOTOOLCHAIN=local GOPROXY=off GOPRIVATE='' GONOPROXY=none
(cd scripts/http3-edge && nice -n 18 go build -mod=readonly -trimpath -p 1 -o "$OUT/edge" .)
# Cancellation only
(cd scripts/http3-edge && nice -n 18 go build -mod=readonly -trimpath -p 1 -o "$OUT/client" ./cmd/cancel-client)
```

Run each command at nice level 18 with separate JSON stdout and private
stderr files. The restart verifier compares its preflight before and after
execution. Its original receipt omits binary hashes. The
[post-run preflight](../../benchmarks/results/2026-12-30-readiness/restart-preflight-bd6f64a.json)
binds the unchanged checkout, retained binary, curl and frozen inputs to
the SHA-256 of that receipt. The [additional 64 checks](../../benchmarks/results/2026-12-30-readiness/cancel-tests-1fc1aab.json)
cover failure classifications. Replay all saved counts and timings with
`nice -n 18 .venv/bin/python -B -m pytest -q tests/test_transport_recovery_evidence.py`.
