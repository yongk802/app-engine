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
