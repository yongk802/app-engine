# What the Go 1.27.5 build verified

The [staged package](http3-packaged-lab.md) is an experimental App Engine
lab build. Go and its HTTP/3 advertisement remain disabled by default.
These results describe individual checks. They do not approve release,
deployment, or a change to Atrium.

## Same-build interoperability and recovery

All rows in this section used commit
`e9502dd0d6167bb3336f3373a328b7415c17e69c`, the same Darwin ARM64
edge with SHA-256 `091b381ef3a4af4ee60feb85c6af96c40d50033162b0bc5c473a1f49d9f016c1`,
Go 1.27.5, quic-go 0.67.0, CPython 3.15.2 and OpenSSL 4.1 on macOS
26.5.1. Every exchange was synthetic and local.

* [Standard MCP](../../benchmarks/results/2026-12-30-readiness/mcp-e9502dd.json) completed
  all three supported protocol versions through conventional HTTP/1.1,
  the Go edge over HTTP/1.1, HTTP/2 and HTTP/3, and the separate
  machine-certificate gateway. All 15 expected tool effects occurred.
  Missing client identity, wrong role, missing bearer and an unsigned-in
  browser were refused. This is the finite JSON scope defined in
  [standard MCP](standard-mcp.md).
* [Lifecycle observations](../../benchmarks/results/2026-12-30-readiness/signals-e9502dd.json)
  joined preparation, commit and reuse of one write to distinct
  requests. Each managed path verified a 1 MiB upload, 10 ordered
  events and access refusal after revocation. The mTLS gateway
  returned 200 while the browser received 401.
* [Lost acknowledgement](../../benchmarks/results/2026-12-30-readiness/ack-e9502dd.json)
  recovered a committed write in 7.761 ms. The single retry added
  zero effects. A distinct cancellation race ended in one commit.
  This does not establish exactly-once side effects for arbitrary apps.
* [Restart](../../benchmarks/results/2026-12-30-readiness/restart-e9502dd.json) preserved
  the saved value across the tested retry. Interrupted child and
  execution-runtime outcomes were unknown. The edge case reported a
  lost operation. From readiness to an authorized response, recovery
  took 56.758 ms for the managed child, 20.336 ms for the edge and
  24.104 ms for the execution runtime. From the incident to recovery
  the edge took 1.984 s. The final ledger, process-group and
  active-exchange counts were zero. The [preflight replay](../../benchmarks/results/2026-12-30-readiness/restart-preflight-e9502dd.json)
  binds the original output to the retained inputs.

### Cancellation on loopback

The [smoke run](../../benchmarks/results/2026-12-30-readiness/cancel-smoke-e9502dd.json)
prefaced [five blocks of 40 observations per profile](../../benchmarks/results/2026-12-30-readiness/cancel-e9502dd.json).
Every cancellation overlapped independent sibling activity. The longest
block, including cleanup, took 5.963 s. Every profile passed the local
100 ms p95 bound. These numbers are single-host observations.

| Profile | Cancellations | p95 upper bound (ms) |
| --- | ---: | ---: |
| Direct | 200 | 2.673 |
| ASGI | 200 | 2.889 |
| Go HTTP/1.1 | 200 | 3.305 |
| Go HTTP/2 | 200 | 3.543 |
| Go HTTP/3 | 200 | 3.384 |

The original impairment was not run. Its 1% loss per direction exceeds
the authorized range. The paired upload and mixed diagnostics use 0.5%
per direction and do not replace that test.

### Reproduction

Use the prepared [package environment](http3-packaged-lab.md#reproduce-on-apple-silicon),
the [MCP SDK environment](standard-mcp.md), a fresh private output
directory, the pinned edge and curl, and a clean checkout at the revision
above. Run without concurrent pressure. Keep stderr private. Failures
and new runs need separate file names.

```bash
set -euo pipefail
umask 077
unset SSLKEYLOGFILE
export GOENV=off GOTOOLCHAIN=local GOWORK=off GOPROXY=off
export CGO_ENABLED=0 GOMAXPROCS=1 PYTHONDONTWRITEBYTECODE=1
test "$(go env GOVERSION)" = go1.27.5
client=$out/cancel-client
(cd scripts/http3-edge && nice -n18 go build -mod=readonly -trimpath -p 1 -o "$client" ./cmd/cancel-client)
nice -n18 "$py" -B scripts/verify_standard_mcp.py --edge "$edge" --sdk-python "$sdk" --curl "$curl" > "$out/mcp.json"
nice -n18 "$py" -B scripts/verify_transport_diagnostics.py --edge "$edge" --curl "$curl" > "$out/signals.json"
nice -n18 "$py" -B scripts/verify_execution_ack.py --edge "$edge" > "$out/ack.json"
nice -n18 "$py" -B scripts/verify_execution_restart.py --edge "$edge" --curl "$curl" > "$out/restart.json"
nice -n18 "$py" -B scripts/verify_transport_cancel.py --edge "$edge" --curl "$curl" --client "$client" --smoke > "$out/cancel-smoke.json"
nice -n18 "$py" -B scripts/verify_transport_cancel.py --edge "$edge" --curl "$curl" --client "$client" > "$out/cancel.json"
```

Use the [restart preflight procedure](http3-recovery-evidence.md)
on the unchanged checkout. Run the offline replay on the checkout
containing these receipts.

```sh
.venv/bin/python -B -m pytest -q tests/test_transport_recovery_evidence.py \
  tests/test_transport_observation_evidence.py tests/test_standard_mcp_receipt.py
```

## Additional grant, request and recovery checks

These runs used separate fixture revisions on macOS ARM64. For each
revision below, the engine, Python runtime sources and Go edge sources
match `e9502dd` with the benchmark-only cell client excluded. The binaries
were built from their respective clean revisions and have distinct hashes.
Treat each receipt as evidence for the stated case. None transfers its
verdict to another artifact.

| Fixture | Observed behavior | Unverified |
| --- | --- | --- |
| [Player grant](../../benchmarks/results/2026-12-30-readiness/principal-c26b85b.json) | A player upload paused at the first 4,096-byte chunk. The owner removed access before releasing it. That request and the next returned 404 with no revoked dispatch or effect. The owner still had access. Restoring the grant allowed a health check on the same lease. | Browser cookies on the wire, another host and revocation after an irreversible effect |
| [MCP grant](../../benchmarks/results/2026-12-30-readiness/mcp-revocation-305f5ad.json) | Ten owner HTTP/3 requests and eight machine HTTP/1.1 exchanges used the dedicated mTLS topology. Grant deletion returned 204. The next affected call returned 401 with zero dispatches or effects. A sibling still returned 200. Two discovery-only calls were refused. | Already executing tools, new client stacks, expired and rotated identities |
| [Interrupted H2 stream](../../benchmarks/results/2026-12-30-readiness/reconnect-0d73380.json) | The old response remained incomplete and the producer cancelled. The closed relay refused a handshake. Fresh authorized traffic on the same child succeeded 20.018 ms from restoration and 40.036 ms from the cut. Zero automatic replays. Cleanup finished by 770.714 ms from the cut. | HTTP/3 link loss, migration, a routed network and general durable recovery |

The [ASGI case manifest](../../benchmarks/results/2026-12-30-readiness/asgi-manifest-af6cfad.json) specifies
32 cases for each of three profiles. The [first](../../benchmarks/results/2026-12-30-readiness/asgi-first-af6cfad.json)
and [second](../../benchmarks/results/2026-12-30-readiness/asgi-second-af6cfad.json) runs were byte-identical.
Each returned 69 successes, 21 body-limit refusals, three deadline
refusals and three cancellations. Each case cleaned up once. The refused
and cancelled cases had zero fixture effects. This is in-process ASGI
coverage. Provider parsing, protocol conformance and production traffic
remain outside its scope.

### Reproduce supplemental checks

Use a fresh private directory for each clean checkout. For the player
test and ASGI contract use the locked CPython 3.12.15 environment. The
player test uses HTTPX in-process and a managed child. The ASGI checks
use synthetic requests.

```sh
# c26b85b134f227959c7d827e43ff5b50e5e41544
nice -n18 .venv/bin/python -B scripts/verify_principal_lifecycle.py --live > "$out/principal.json"

# af6cfadca069ccb6ae11a1e613685375a1bd5a8b
nice -n18 .venv/bin/python -B scripts/verify_asgi_request_contract.py --manifest > "$out/manifest.json"
for name in first second; do
  nice -n18 .venv/bin/python -B scripts/verify_asgi_request_contract.py > "$out/$name.json"
done
cmp "$out/first.json" "$out/second.json"
```

For each network fixture, use the Go and CPython 3.15.2 environment above
and the private TLS inputs of the [machine topology](http3-private-policy.md).
Prepare `edge=$out/edge` in each new directory. Keep the owner and
machine roles on distinct listeners.

```sh
# 305f5ade48ddfc1c0f62eb28df91c4e105803bc6
(cd scripts/http3-edge && nice -n18 go build -mod=readonly -trimpath -p 1 -o "$edge" .)
nice -n18 "$py" -B scripts/verify_mcp_revocation.py --edge "$edge" --curl "$curl" > "$out/mcp-revocation.json"

# 0d73380739bc2321676b67fea5dd4ee53fc2db48
(cd scripts/http3-edge && nice -n18 go build -mod=readonly -trimpath -p 1 -o "$edge" .)
nice -n18 "$py" -B scripts/verify_transport_reconnect.py --edge "$edge" --curl "$curl" > "$out/reconnect.json"
```

On the evidence checkout, run
`.venv/bin/python -B -m pytest -q tests/test_transport_supplemental_evidence.py`.
The [diagnostic canary result](diagnostic-redaction.md) is a separate
release condition.

## Rechecking the exact reference with external fixtures

This second pass used the same synthetic inputs against the clean
`e9502dd0d6167bb3336f3373a328b7415c17e69c` checkout on Darwin ARM64. The two
wire fixtures used the edge SHA-256 above, Go 1.27.5 and CPython 3.15.2.
The in-process player fixture used CPython 3.12.15. These outcomes are
independent of the earlier fixture-development runs.

* The [player test](../../benchmarks/results/2026-12-30-readiness/principal-e9502dd.json)
  paused after 4,096 bytes, removed the grant and observed zero
  unauthorized effects. A distinct origin returned 403, the wrong
  lease returned 404, and owner access and restored access returned
  200. Both allowed operations dispatched and the ledger emptied.
* The [machine test](../../benchmarks/results/2026-12-30-readiness/mcp-revocation-e9502dd.json)
  observed ten owner H3 exchanges and eight HTTP/1.1 gateway requests.
  The missing role, wrong role and missing bearer controls returned
  400, 403 and 401. A discovery-only key could list the tool but both
  the ordinary call and one carrying synthetic instructions were refused.
  Grant deletion returned 204. The next affected call returned 401 with
  zero dispatches and effects. The sibling key stayed usable. The three
  allowed calls produced three effects. The lost-ack fixture above also
  recorded refusal for a different app. The scope is revocation before
  a **new** call. This does not demonstrate undo of an existing effect.
* In the [H2 relay trial](../../benchmarks/results/2026-12-30-readiness/reconnect-e9502dd.json),
  the old stream ended incomplete, cancel reached the producer by
  25.587 ms from the cut, and the fresh authorized response arrived
  17.892 ms from restoration. The same child remained healthy. No
  automatic replay occurred. Cleanup took 678.161 ms from the cut.
  The [H3 client disconnect](h3-client-reconnect.md) uses a separate
  build and a different kind of interruption.

### Reproduce the external fixtures

Set `target` to the clean reference checkout. Set `drivers` to the
parent of three clean fixture checkouts named by their full revisions.
Set `out` to a new private output directory and use the same independent
`edge`, `CURL_H3` and `SERVER_315` as above. Each script runs with
its imports resolved from the target. The fixture SHA-256 is independent
of any test app hash in the results. Check both Git identities and the
target edge before and after each run. Keep stderr private.

```bash
set -euC
umask 077
unset SSLKEYLOGFILE
cd "$target"
run_transport_fixture() {
    local rev=$1 file=$2 sha=$3 interpreter=$4
    shift 4
    local driver="$drivers/$rev/scripts/$file.py"
    test "$(git rev-parse HEAD)" = e9502dd0d6167bb3336f3373a328b7415c17e69c
    test -z "$(git status --porcelain)"
    test "$(git -C "$drivers/$rev" rev-parse HEAD)" = "$rev"
    test -z "$(git -C "$drivers/$rev" status --porcelain)"
    test "$(shasum -a 256 "$driver" | cut -c1-64)" = "$sha"
    test "$(shasum -a 256 "$edge" | cut -c1-64)" = 091b381ef3a4af4ee60feb85c6af96c40d50033162b0bc5c473a1f49d9f016c1
    nice -n18 "$interpreter" -I -B - "$driver" "$@" > "$out/$file.json" <<'PY'
import runpy, sys
from pathlib import Path
sys.path[0:0] = [str(Path.cwd() / "scripts"), str(Path.cwd())]
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
PY
    test "$(shasum -a 256 "$driver" | cut -c1-64)" = "$sha"
    test -z "$(git status --porcelain)"
}
run_transport_fixture c26b85b134f227959c7d827e43ff5b50e5e41544 verify_principal_lifecycle \
    e014647aa558f26ea89f56df93cccfea372446c742e73a2b15b8e851b7258d4a \
    .venv/bin/python --live
run_transport_fixture 0d73380739bc2321676b67fea5dd4ee53fc2db48 verify_transport_reconnect \
    5807ba43a6ec779ceaae01de786aec2c2234aa6582d405c5ad9c63ede475ad1d \
    "$SERVER_315/bin/python" --edge "$edge" --curl "$CURL_H3"
run_transport_fixture 305f5ade48ddfc1c0f62eb28df91c4e105803bc6 verify_mcp_revocation \
    16243336b7e9e7ec05a8f50f2786e2527c86541819b09e0bc13b2bb891de6173 \
    "$SERVER_315/bin/python" --edge "$edge" --curl "$CURL_H3"
```

The [offline checks](../../tests/test_transport_supplemental_evidence.py)
replay both sets of outcomes, the contract cases and the supplemental H3 trial.

## Independent review of the reference

The review compared the frozen [test definitions](qualification-matrix.v1.json)
with the fixture source, the reports above and the exact-revision receipts.
Two independent read-only reviewers checked the scope and attribution.
This was an evidence review. It did not repeat the live runs or provide a
release security assessment.

| Gate | Scope of the finding on `e9502dd` | Result |
| --- | --- | --- |
| S03 | The machine gateway requires the mTLS role and bearer. The external check revoked a grant before a **new** request. The [in-process test](../../tests/test_mcp_capabilities.py) also checks authority at dispatch. A separate in-process player fixture paused the body, outside the machine claim. | PASS |
| S04 | The [Linux ARM64 enforce check](application-permissions.md#separation-between-applications-and-principals) separated process owners, state, source, services, approvals and secrets. Only one scoped secret rotated. The broker grants stayed fixed. | PASS |
| R01 | The prepared save returned one authorized outcome after losing the acknowledgement. Completion won the observed race. A live cancellation win and arbitrary external side effects remain outside this result. | PASS |
| L02 | The [independent FastAPI fixture](independent-consumer.md) and staged package used the same ASGI helper. This checks compatibility at the versioned boundary only. | PASS |
| S09 | The [reference startup canary](diagnostic-redaction.md) exposed scope names. The corrected verifier reproduced this on the reference. A separate inventory mismatch on the count-only build did not cause that disclosure. A later clean result belongs to the corrected build. | FAIL |
| F01 and S02 | The [launcher](http3-launcher.md) used a null Origin and both conventional builds refused sign-out before revocation. The launcher bytes matched. The corrected client passed, while complete release platform and app coverage remains missing. | BLOCKED |

The reference has an observed security failure. The supported path stays
in place. The remaining qualification work includes other native clients,
deployment providers, authenticated failure and restoration across a
partition, and all release artifact and log sinks. The 1% per-direction
loss condition for the original impaired profile is outside authorization.
Any replacement needs a separately agreed profile, controls and results.
A blocked or failed result carries no approval to activate the edge.
