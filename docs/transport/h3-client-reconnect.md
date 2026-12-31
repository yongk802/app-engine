# Q-R03 active HTTP/3 client disconnect

This supplemental managed-lab check targets one client closing its own
active QUIC connection. It uses throwaway local approval, a single legacy
fixture child and private IPv4 loopback listeners. The edge is enabled
explicitly for this run with advertising disabled. Go remains default-off
and release stays blocked. This exercise gives no credit for network
impairment, partitions, migration, event resumption or production.
The [H2 relay](../../scripts/verify_transport_reconnect.py) and
[cancellation series](../../scripts/verify_transport_cancel.py) retain
their separate schedules.

## Fixed schedule and acceptance

1. A separate TLS HTTP/1.1 observer approves one fixture, opens one lease,
   and records the managed child's verified process generation privately.
   The client receives the synthetic session, expected child, CA and a
   distinct probe over stdin.
2. Open one authorized H3 event stream with 24 events spaced 40 ms apart
   and zero payload bytes. Verify the exact first SSE frame and continue
   reading while the observer confirms the producer is streaming.
3. Block new client dials and close the owned QUIC connection with
   `H3_NO_ERROR`. Require a local close on both the connection and body
   read plus an exact incomplete SSE prefix. EOF, timeout, peer close or
   finishing the response cannot pass. The loss marker must precede the
   earliest natural completion, 920 ms from the controller's start.
4. Require exactly one health dial denied locally before opening a socket.
   Through HTTP/1.1 verify the managed producer reports cancellation after
   the close command, still under the original lease. The observer and
   child share the host monotonic clock. The command timestamp precedes the
   actual QUIC close by the pipe and client handling delay.
5. Restore client dial permission once. Verify one fresh H3 health response
   with the exact expected child and a complete body, followed by clean
   client exit. The two-second upper bound includes the restore command,
   full handshake, authorized response, validation and process exit.
6. Recheck the same process generation before release. Verify invalidation,
   zero live launches, child exit, engine and edge shutdown within five
   seconds of shutdown request, and resource cleanup within ten seconds of
   the close command. Check TCP listener release, UDP rebind, process groups,
   ledger, exchange counts and returned response buffers.

The two H3 exchanges must use distinct new connections with one initial
stream each, verified non-resumed TLS 1.3 and X25519MLKEM768. Join both
edge observations to engine outcomes internally. The complete H3 count
must be exactly two with one cancelled stream and one successful health
response. No automatic retries, additional H3 dispatches or fallback are
allowed. Only counts, fixed outcomes, timings, runtime versions and input
fingerprints leave the fixture. No operation changes application state.

## Reproduction

Use a clean standalone revision on a non-root macOS or Linux lab host.
Provide the locked CPython 3.15.2 interpreter as `PY`, an H2/H3-capable
curl as `CURL`, and a fresh private output directory name as `OUT`, all
absolute and outside the checkout. Curl supplies the inherited version and
digest preflight only. Use the cached Go 1.27.5 toolchain and locked
quic-go v0.67.0. Both binaries must match the clean runner revision.
The preflight also checks frozen gates and benchmark app digests and
repeats after the trial.

```sh
export PATH="$HOME/sdk/go1.27.5/bin:$PATH" GOMAXPROCS=1 GOTOOLCHAIN=local
export GOPROXY=off GOENV=off GOWORK=off CGO_ENABLED=0 GOPRIVATE='' GONOPROXY=none
nice -n 18 "$PY" -B -m pytest -q -o asyncio_default_fixture_loop_scope=function --tb=short \
  tests/test_transport_h3_reconnect.py tests/test_transport_reconnect.py tests/test_transport_cancel.py
(cd scripts/http3-edge && nice -n 18 go test -p 1 -mod=readonly -count=1 ./cmd/cancel-client)
```

The following step starts the lab. Reserve it for a live run.

```sh
umask 077
mkdir "$OUT"
export TMPDIR="$OUT"
(cd scripts/http3-edge && nice -n 18 go build -p 1 -mod=readonly -trimpath -o "$OUT/edge" .)
(cd scripts/http3-edge && nice -n 18 go build -p 1 -mod=readonly -trimpath -o "$OUT/client" ./cmd/cancel-client)
nice -n 18 "$PY" -B scripts/verify_transport_h3_reconnect.py \
  --edge "$OUT/edge" --client "$OUT/client" --curl "$CURL" \
  >"$OUT/receipt.json" 2>"$OUT/private.stderr"
```

## Observed client disconnect on Go 1.27.5

The [live result](../../benchmarks/results/2026-12-30-readiness/h3-reconnect-8dc21a1.json)
and [67 focused checks](../../benchmarks/results/2026-12-30-readiness/h3-reconnect-tests-8dc21a1.json)
use `8dc21a16ac47e6f6836f81e4265db9b6b12c90d8` on macOS ARM64 with
CPython 3.15.2 and quic-go 0.67.0. Both the client and server came
from this same clean revision.

The stream delivered one verified event and then ended incomplete. The
engine observed peer loss at 0.310 ms from the close command. The
producer recorded cancellation by 3.866 ms. One attempted dial was
refused locally. After permission returned, the client reached the
same child over a fresh H3 connection in 4.624 ms. The two H3
connections carried exactly two application exchanges. No automatic
retry occurred. Shutdown took 266.000 ms and cleanup finished 736.131 ms
from the cut. The three TCP listeners refused a new dial, UDP rebound
and no ledger entries, busy buffers, active exchanges or owned process
groups remained.

Replay these outcomes with
`.venv/bin/python -B -m pytest -q tests/test_transport_supplemental_evidence.py`.
A controlled client close leaves network partitions, migration and
resumption untested by this experiment.
