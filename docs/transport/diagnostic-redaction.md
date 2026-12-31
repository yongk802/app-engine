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
  logging stays off at the gateway. The public engine also appends one
  startup record to a sixth file, `state/audit.log`. Require a private,
  owner-only file with the expected event, UTC time, layout and synthetic
  origin. Scan the exact bytes and decoded JSON. Retain only its byte count.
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

## Gateway failure and correction

The [original run](../../benchmarks/results/2026-12-30-readiness/redaction-e4a02c9-failed.json)
at `e4a02c941691fa23bb18ebb50bf748781cbc67dc` failed in the
gateway phase. It exported a 203-byte failure receipt with no partial
profile data. The [location](../../benchmarks/results/2026-12-30-readiness/redaction-location-e4a02c9.json)
and [marker classes](../../benchmarks/results/2026-12-30-readiness/redaction-classes-e4a02c9.json)
come from two further failed diagnostic runs. These retain stack
locations and counts only. The last capture identified a synthetic
application scope on the eighth engine log line. The engine emitted
6,390 bytes in 22 lines and nginx emitted zero bytes. The startup
banner printed the configured app list. This finding concerns an app
scope. The captured class count gives no evidence of credentials or
request content in that line.

The startup code was identical in the staged `e9502dd` build. Check
with `git diff --exit-code e9502dd e4a02c9 -- engine.py`. Treat the
scope disclosure as a release failure for that code. The original
[38 offline checks](../../benchmarks/results/2026-12-30-readiness/redaction-tests-e4a02c9.json) passed
without detecting it.

Revision `24c4f0bd7e05464ef115c05f4d069c0867787ed3` prints only
the number of distinct configured apps. The allowlist and routing are
unchanged. A new regression checks stdout, stderr and captured records
while confirming the two configured names remain active. The
[87 focused checks](../../benchmarks/results/2026-12-30-readiness/redaction-startup-tests-24c4f0b.json)
passed with one warning. To repeat the focused check use the recorded
command in that receipt. For each live attempt follow the clean build
procedure above at the indicated revision. Preserve the original failure
when evaluating any later build. Rolling back the startup change would
restore the disclosure.

Run the offline receipt checks with
`.venv/bin/python -B -m pytest -q tests/test_transport_redaction_evidence.py`.

### Inventory check after the startup fix

The [live repeat](../../benchmarks/results/2026-12-30-readiness/redaction-24c4f0b-inventory-failed.json)
at `24c4f0b` also returned a fixed 203-byte failure record. A separate
[gateway diagnostic](../../benchmarks/results/2026-12-30-readiness/redaction-location-24c4f0b.json)
found no matching markers in the 6,373 engine bytes or the empty nginx
log. It stopped at the file inventory assertion on line 48 of that
revision. The previous fixture accounted for only five files.

The public engine's `Audit.record` writes a separate startup log. An
offline test using that actual writer reproduced the inventory refusal.
The updated verifier requires and scans this additional file. It rejects
missing, oversized, malformed, unexpected, duplicated and incomplete
startup records, aliases, unexpected files, public permissions on the
live platforms and marker matches even in escaped JSON. It leaves the
runtime audit policy intact. Run `tests/test_transport_redaction.py`
alongside the receipt checks above.

The [Python 3.15 check](../../benchmarks/results/2026-12-30-readiness/updated-redaction-tests-b7d1761.json)
at `b7d1761` passed 69 tests across the redaction verifier, saved
receipts and compiler checks. Keep these separate from live observations.

## Same verifier, two engine revisions

The [reference package](http3-packaged-lab.md) **failed S09** on the
public-role gateway. Its engine file matches the initial scope disclosure
at `e4a02c9` byte for byte. The corrected engine logged the configured
app count. The startup line was the only change to `engine.py` between
these two live subjects. The same audit-aware verifier and provider
versions ran on both. Each subject used its own pinned Darwin ARM64 edge.

| Subject | Result | Checked evidence |
| --- | --- | --- |
| `e9502dd0d6167bb3336f3373a328b7415c17e69c` | [FAIL](../../benchmarks/results/2026-12-30-readiness/redaction-e9502dd-audit-run.json) | Gateway stopped. [Input pins](../../benchmarks/results/2026-12-30-readiness/redaction-e9502dd-audit-pins.json) were unchanged on exit. |
| `24c4f0bd7e05464ef115c05f4d069c0867787ed3` | [PASS for this fixture](../../benchmarks/results/2026-12-30-readiness/redaction-24c4f0b-audit-run.json) | All four profiles completed. [Input pins](../../benchmarks/results/2026-12-30-readiness/redaction-24c4f0b-audit-pins.json) were unchanged on exit. |

The corrected run checked 21,119 bytes in six files including the
127-byte startup audit log. It found zero canary matches and verified
the single 3,808-byte export. The direct and ASGI fixtures each supplied
six markers, the edge six and the gateway nine. The three write events
in every profile joined their expected requests. The edge recorded six
success and refusal exchanges across HTTP/1.1, H2 and H3, plus an H3
denial in the gateway profile. Both Go legs reported TLS 1.3 and
X25519MLKEM768. The separate machine listing path reported X25519
and HTTP/1.1 on both 200 and 401. All eight TCP and two UDP listener
checks verified release or reuse.

This addresses the specific startup disclosure. Other hosts, sinks,
deployment integrations and release artifacts still need review. Do
not extend this result to an earlier build or infer that an earlier
performance result was collected on the correction. Use the
conventional path and keep public exposure disabled if a safe build
is unavailable.

### Recheck different subjects without modifying either one

Use a separate clean checkout of `b7d1761f04cecdb2d4a5aed4380f4981327a569e`
for `CHECKOUT`. From a clean subject checkout, prepare its own edge and
environment as above. The following command loads only the test driver
from `CHECKOUT`. Imports, engine, tool paths and runtime checks use the
subject. Use separate private output directories per attempt and preserve
the result on a nonzero exit.

```sh
set -euC
umask 077
export REDACTION_DIR="$OUT"
unset SSLKEYLOGFILE
nice -n 18 "$SERVER_315/bin/python" -I -B - \
  "$CHECKOUT/scripts/verify_transport_redaction.py" "$OUT/edge" "$CURL_H3" \
  > "$OUT/pins.json" <<'PY'
from argparse import Namespace
from pathlib import Path
import hashlib
import importlib.util
import json
import os
import subprocess
import sys

path, edge, curl = map(lambda name: Path(name).resolve(), sys.argv[1:])
target = Path.cwd().resolve()
checkout = path.parent.parent
expected = {
    "e9502dd0d6167bb3336f3373a328b7415c17e69c": (
        "091b381ef3a4af4ee60feb85c6af96c40d50033162b0bc5c473a1f49d9f016c1",
        "bb83dfab525299eeaee30d362407abe9ce3cea259c45500bbf355ab0bd5d129a"),
    "24c4f0bd7e05464ef115c05f4d069c0867787ed3": (
        "b550fc24a150cb287485689da4002ebdaf939ea66c2acea5f5ffbcab955943b4",
        "81220fe897cda1cba06f20ad7707dfb73cfa7482933bff0328ec0c69c7418e43"),
}

def revision(folder):
    git = ["git", "-C", str(folder)]
    assert not subprocess.check_output([*git, "status", "--porcelain"])
    return subprocess.check_output([*git, "rev-parse", "HEAD"]).decode().strip()

subject = revision(target)
assert revision(checkout) == "b7d1761f04cecdb2d4a5aed4380f4981327a569e"
sys.path.insert(0, str(target / "scripts"))
sys.path.insert(1, str(target))
assert hashlib.sha256(path.read_bytes()).hexdigest() == "1adafe3fa92d4ee1585e38ef6c9c410199c173b6481facee036f1851754dbde6"
spec = importlib.util.spec_from_file_location("verify_transport_redaction", path)
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)
assert fixture.diag.ROOT.resolve() == fixture.ack.drain.ROOT.resolve() == target
args = Namespace(edge=edge, curl=curl)
inputs = fixture.inputs(args)
assert inputs["source"] == subject
assert expected[subject] == (inputs["edge_sha256"], hashlib.sha256((target / "engine.py").read_bytes()).hexdigest())
preflight = {"source": inputs["source"], "inputs": inputs,
             "fixture": "b7d1761f04cecdb2d4a5aed4380f4981327a569e", "fixture_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
             "engine_sha256": hashlib.sha256((target / "engine.py").read_bytes()).hexdigest(),
             "go_default": False, "release": "BLOCKED", "schema": "app-engine.redaction.control.v1"}
with (Path(os.environ["REDACTION_DIR"]) / "run.json").open("xb") as f:
    raw = fixture.run(args)
    f.write(raw)
assert fixture.inputs(args) == inputs and revision(target) == subject
assert revision(checkout) == preflight["fixture"]
assert hashlib.sha256(path.read_bytes()).hexdigest() == preflight["fixture_sha256"]
preflight.update(receipt_sha256=hashlib.sha256(raw).hexdigest(), postflight=True)
print(json.dumps(preflight, allow_nan=False, sort_keys=True))
sys.exit(int(json.loads(raw)["status"] != "PASS"))
PY
```

The saved pins also bind the engine and test driver digests. Run
`tests/test_transport_redaction_evidence.py` to cross-check them against
the package manifests, outcome counts, provider versions and export sizes.

## Reproduction check on 31 December

The recipe above was run unchanged against both private staged inputs.
The [reference result](../../benchmarks/results/2026-12-30-readiness/redaction-e9502dd-replay-run.json)
and [reference pins](../../benchmarks/results/2026-12-30-readiness/redaction-e9502dd-replay-pins.json)
are byte-identical to the prior failed run and its sidecar. The
[corrected result](../../benchmarks/results/2026-12-30-readiness/redaction-24c4f0b-replay-run.json)
passed with zero canary hits across six files and 21,120 bytes. Its
[sidecar](../../benchmarks/results/2026-12-30-readiness/redaction-24c4f0b-replay-pins.json)
differs only in the output digest. The edge's embedded runtime record
was one byte longer. This accounts for the extra byte in the engine
file and overall byte count. All other fields matched. The [offline
replay](../../tests/test_transport_redaction_evidence.py) checks the two
reproductions without storing the original logs.

## Launcher package recheck

The [643ceed recheck](../../benchmarks/results/2026-12-30-readiness/redaction-643ceed-replay-run.json)
found zero canary hits across six files and 21,156 bytes.
The [pinned inputs and output](../../benchmarks/results/2026-12-30-readiness/redaction-643ceed-replay-pins.json)
bind the same external test fixture and the corrected engine to this
package's own macOS edge. This covers the synthetic direct, adapter,
browser edge and machine gateway sinks. Other deployments and logs
still need separate review.

Repeat the [two-subject procedure](#recheck-different-subjects-without-modifying-either-one)
in a clean checkout of the launcher revision. Pass the verified package
`darwin-arm64` path as the edge argument. Replace only the
`24c4f0b` entry in the command's expected map with the entry below.
Keep the fixture checkout, the reference entry and all checks unchanged.

```python
    "643ceed115afacfc06f439b9bdfb86cd14c851b2": (
        "b83a90b3c248b0db3a5f97699fd830a7b6a0cdbe7dc438812c3424075e0c8897",
        "81220fe897cda1cba06f20ad7707dfb73cfa7482933bff0328ec0c69c7418e43"),
```
