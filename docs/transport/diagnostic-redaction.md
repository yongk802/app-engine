# Counted diagnostic canary check

This separate [Q-S09](qualification-matrix.v1.json) fixture checks a small
loopback MCP workload. A `PASS` applies only to its own captures and one
receipt. The receipt keeps `release` at `BLOCKED`. It does not change the
[original diagnostic series](observability.md) or enable Go by default.

## Reproduce

Use a clean standalone checkout, an unprivileged lab account with the
hybrid-capable CPython 3.15 environment, pinned Go compiler and cached
modules, OpenSSL, nginx and the verified HTTP/2 and HTTP/3 curl. Set
`OUT` to a new private absolute path outside the checkout and use absolute
paths for the interpreter and curl. The runner requires a matching clean
edge build and checks input identities before and after the exercise.

```sh
umask 077
unset SSLKEYLOGFILE
export CGO_ENABLED=0 GOMAXPROCS=1 GOWORK=off GOTOOLCHAIN=local GOPROXY=off
(cd scripts/http3-edge && nice -n 18 go build -mod=readonly -trimpath -p 1 -o "$OUT/edge" .)
nice -n 18 "$SERVER_315/bin/python" -B scripts/verify_transport_redaction.py \
  --edge "$OUT/edge" --curl "$CURL_H3" > "$OUT/redaction.json"
```

## Required observations

Each role receives a fresh synthetic app scope, restricted credential,
payload, invalid bearer and private write handle. A prepared save, commit
and repeat must agree with the saved state and the three correlated write
events. The client checks each HTTP status on the required protocol.

| Role | HTTP 200 | HTTP 401 | Evidence |
| --- | ---: | ---: | --- |
| Direct | 3 | 1 | HTTP/1.1 |
| ASGI adapter | 3 | 1 | HTTP/1.1 |
| Go edge | 3 | 3 | HTTP/1.1, HTTP/2 and HTTP/3, each with a success and denial |
| Dedicated gateway | 4 | 3 | Three machine writes and a denied repeat, a successful and denied tools listing, one browser H3 denial |

The two internal edge readiness exchanges are checked separately. Each
server must return the expected bounded trace sequence. Go request IDs
must join exactly to the expected engine rows. The existing strict
allowlist verifies each public and backhaul TLS record. Separate machine
listing probes use a client certificate and the gateway's X25519
compatibility policy. Those TLS values come from the listing client only.
This check makes no claim about negotiated parameters on the nginx
upstream or the other machine exchanges.

## Counting and retention

- Each of the four engine stdout/stderr files includes its own runtime
  diagnostics and, where applicable, the supervised Go output. The fifth
  file captures nginx stdout/stderr. Its error stream can be empty. Access
  logging stays off at the gateway.
- `profiles.*.files` contains exact byte counts. `embedded` counts the
  three lifecycle records per engine and the diagnostics and resource
  records from both Go runs, including line endings. They are subsets of
  `log_bytes`. `canaries` counts distinct checked values per profile,
  including extra fixture credentials and grant IDs.
- Full files must fit the existing bounds and pass the original secret
  checks. Decoded diagnostic JSON is scanned again. Unexpected log files,
  missing records, unmatched outcomes, unknown TLS fields and incomplete
  listener cleanup prevent a pass.
- `export` counts the one serialized JSON receipt and its exact bytes
  including the newline. Before output the verifier scans it against all
  profile canaries plus the observed request IDs and execution tags.
  On failure it discards partial profiles and scans only a fixed diagnostic
  status and stage receipt. Do not retain raw fixture contents.
- This is an exact marker check with JSON decoding for structured records.
  It cannot detect arbitrary transformations, omitted messages or external
  collectors. It does not cover managed process output, crashes, Linux
  enforce mode, public-chain identities, other builds or previously
  exported artifacts. Synthetic state, keys and app data are disposable
  inputs and effects. They are outside the log and export byte counts.

To roll back, stop invoking this optional verifier. It uses temporary
loopback listeners and temporary credentials without changing runtime
settings or adding a persistent service.
