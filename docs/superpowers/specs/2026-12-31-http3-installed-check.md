# Strict console shutdown on the launcher package

The [first installed check](../../../benchmarks/results/2026-12-30-readiness/installed-643ceed-failed.json)
at `643ceed115afacfc06f439b9bdfb86cd14c851b2` returned
`CheckFailed` in shutdown. Preserve the failure. Rollback and the
bounded diagnostic replays are [separate observations](../../transport/http3-packaged-lab.md#launcher-and-startup-corrections).
This finding is specific to this later build. It cannot qualify or
disqualify a different binary on its own.

## Bounds on the cause

The console and module default cases completed. In strict console mode
the identity, launcher and file checks completed for all three protocols.
The client observed TLS 1.3 hybrid key exchange on each. The receipt
contains `exit_ns`, so the owner and group exit checks returned before
the failure. Cleanup confirmed release of the known ports. There was
no verified final edge count or runtime active count in the record.

At the pinned revision, [the fixture](../../../scripts/verify_installed_transport.py)
uses two different types of assertions. The local artifact check raises
`ValueError`. The drain and diagnostics helpers can raise `CheckFailed`.
The unresolved check lies among the bounded output policy, Uvicorn
lifecycle, runtime diagnostic records, edge collection and trace
validation. The retained data cannot distinguish them. A log policy
failure, a resource leak or a telemetry race would each require its own
evidence. The test discarded its temporary log. No raw logs, identities
or exception messages were collected for publication.

In the reporting tree, commit `9a93b08` adds a finite `shutdown_check`
identifier to future installed-verifier failures during shutdown when
the helper raises `CheckFailed`. An unrecognized reason maps to `other`.
This does not change a pass condition, startup behavior or the target
wheel. The historical receipt has no such field.

## Reproduction

Follow the [packaging recipe](../../transport/http3-packaged-lab.md#reproduce-on-apple-silicon)
at the exact subject above. Verify the receipt SHA-256 and use the
normal installed command first. For the diagnostic run use a new
private output directory, the same clean checkout, preprovisioned
Python 3.15.2, Go 1.27.5 and offline dependencies. Set `pkg` to the
package root, `py` to that interpreter and `curl` to the pinned client.
The package receipt is `$pkg.json`. Set `OUT` to a new private directory
outside either checkout.

The limit was three full runs with a stop at the first recurrence.
The observer wraps only the existing exercise function. It re-raises
the original failure. It reads selected counts only on a helper error.
Each run uses a fresh process and temporary test fixture. The outer
runner also checked clean source, package, manifest, edge, engine,
tool versions and client pins before and after each invocation. The
fixture independently validates its inputs and checks them again
on success. The observer repeats that validation on return.

```sh
set -euC
umask 077
unset SSLKEYLOGFILE
export PYTHONDONTWRITEBYTECODE=1 UV_OFFLINE=1
export GOPROXY=off GOTOOLCHAIN=local GOENV=off GOWORK=off GOMAXPROCS=1
test "$(go env GOVERSION)" = go1.27.5
for idx in 1 2 3; do
    nice -n 18 "$py" -I -B - "$pkg" "$curl" > "$OUT/exit-$idx.json" <<'PY'
from argparse import Namespace
import hashlib
import json
from pathlib import Path
import signal
import sys

sys.path[:0] = [str(Path.cwd() / "scripts"), str(Path.cwd())]
import verify_installed_transport as fixture

proof = "e84f165ee3e060dc262a23fbc193942708d9b78e988fb759a98f506ade329425"
root, curl = (Path(arg).absolute() for arg in sys.argv[1:])
args = Namespace(root=root, proof=Path(str(root) + ".json"), curl=curl, sha256=proof)
assert fixture.stage.identity() == "643ceed115afacfc06f439b9bdfb86cd14c851b2"
assert hashlib.sha256(args.proof.read_bytes()).hexdigest() == proof
signal.signal(signal.SIGTERM, fixture.drain.managed.terminate_benchmark)
original = fixture.exercise
checks = {
    "sensitive or excessive diagnostic output": "log_policy",
    "missing orderly Uvicorn shutdown": "uvicorn_shutdown",
    "runtime lifecycle": "engine_lifecycle",
    "runtime error or unfinished exchange": "engine_reports",
    "unbounded diagnostic samples": "engine_samples",
    "invalid request IDs": "engine_ids",
    "edge diagnostic collection": "edge_reports",
    "edge schema or sample limit": "edge_samples",
    "edge did not drain": "edge_drain",
    "unexpected edge fields": "edge_fields",
    "unverified strict parameters": "edge_tls",
    "repeated or invalid edge stream": "edge_stream",
    "connection changed protocol": "edge_protocol",
    "missing or repeated edge ID": "edge_ids",
    "invalid edge outcome": "edge_outcome",
}
observations = {}


def watched(*params):
    try:
        return original(*params)
    except fixture.drain.CheckFailed as error:
        observations["check"] = checks.get(str(error), "other")
        tb = error.__traceback__
        while tb:
            frame = tb.tb_frame
            if frame.f_code is fixture.drain.diagnostics.edge_pairs.__code__:
                if observations["check"] == "edge_drain":
                    pressure = frame.f_locals["edge"]["pressure"]
                    for k in ("connections", "exchanges"):
                        n = pressure[k]["active"]
                        if type(n) is int and 0 <= n <= 1024:
                            observations[k] = n
            if frame.f_code is fixture.drain.uvicorn_exit.__code__:
                log = frame.f_locals["log"]
                for marker in ("ERROR:", "Application shutdown complete.", "Finished server process"):
                    observations[marker] = min(99, log.count(marker.encode()))
            if frame.f_code is fixture.drain.diagnostics.parse.__code__:
                lines = frame.f_locals["lines"]
                for name in ("ENGINE_PREFIX", "EDGE_PREFIX"):
                    prefix = getattr(fixture.drain.diagnostics, name)
                    observations[name] = min(99, sum(line.startswith(prefix) for line in lines))
            tb = tb.tb_next
        raise


fixture.exercise = watched
report = fixture.measure(args)
assert fixture.stage.identity() == "643ceed115afacfc06f439b9bdfb86cd14c851b2"
assert fixture.validate(args.root, args.proof, args.sha256, args.curl) == report["inputs"]
print(json.dumps({"check_observations": observations, "report": report}, sort_keys=True))
sys.exit(int(report["status"] != "PASS"))
PY
done
```

Check all four launch combinations in each diagnostic receipt. A clean
repeat cannot explain a previous incomplete shutdown. Any subsequent
release trial needs a single, reviewed package, causal evidence of
lifecycle and cleanup, and all applicable qualification checks.
Replay the preserved results without a service using
`python -m pytest -q tests/test_installed_transport.py tests/test_http3_packaged_evidence.py`.
