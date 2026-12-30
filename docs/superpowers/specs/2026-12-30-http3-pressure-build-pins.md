# Pin both pressure executables before collection

The pressure lab deliberately builds queue instrumentation with Go overlays
and a local module replacement. A clean Git revision and exact Go version can
describe several different binaries. New pressure runs must match a trusted
pair of binary digests chosen before collection. This applies to the shell
wrapper and every isolated profile, including the explicit observer control.

## Independent build receipt

Use a clean, approved build of the intended overlay. On the build side,
record its source revision, overlay inputs and this inventory once in a
protected location outside the trial, tools and results directories.
`trusted` names a fresh file there and `build_tools` holds that build's
`edge` and `resource-client` executables.

```sh
set -eu
umask 077
lab=scripts/http3-buffer-lab
revision=$(git rev-parse HEAD)
(set -C; python3 "$lab/queue_build.py" "$build_tools" "$revision" > "$trusted")
```

The two-argument command only inventories files. Keep the reviewed receipt
fixed across all matched trials. Never regenerate it from a runner input or
guest output to resolve a mismatch. A different overlay requires a separate
approved pair. The launchers rely on the operator to supply an independent
receipt. Digests alone cannot authenticate its origin.

## Collection

In the existing private lab shell, set `trusted` to that saved receipt.
Export both digests as exactly 64 lowercase hexadecimal characters.

```sh
set -eu
lab=scripts/http3-buffer-lab
LAB_EDGE_SHA256=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["edge"]["sha256"])' "$trusted")
LAB_RESOURCE_CLIENT_SHA256=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["resource-client"]["sha256"])' "$trusted")
export LAB_EDGE_SHA256 LAB_RESOURCE_CLIENT_SHA256
```

The existing host, group, credential and image prerequisites still apply.
The shell wrapper checks `$scratch/tools`. The isolated wrapper checks
`$group/tools` and the staged hard links. Examples for separately authorized
single trials follow. Use a fresh name for each.

```sh
name=pressure-smoke sh "$lab/run_pressure.sh" joint-smoke
"$python" "$lab/isolated/run.py" "$group" cost-smoke private --smoke \
    --upload-study fixed --isolate-client --instrument-cost both
```

Both wrappers require the local Go 1.27.5 compiler, the matching tool
versions and roles, a clean matching Git revision and Linux arm64 builds
with CGO disabled. They verify both digests before the collector starts
and recheck after it exits, including ordinary nonzero exits. These
point-in-time checks assume an owned, private lab and stable files during
execution. They cannot exclude a transient swap between observations.

## Evidence and rollback

A successful collection requires exit zero, a complete `run.json` with
the matching guest digests, declared revision and compiler, and a final
`queue-build.json` with no `queue-build.pending.json`. For an observer
comparison the selected reader and variant must also match the isolation
record and the reported engine switches. A failed or interrupted attempt
can retain pending or partial evidence. Preserve it separately and reject
it for qualification. Never manually promote a pending receipt.

This check establishes tool identity only. It grants no performance,
capacity or P04 credit. The registered analyses, schedules and historical
measurement commits remain unchanged. To stop collecting, unset
`LAB_EDGE_SHA256` and `LAB_RESOURCE_CLIENT_SHA256` and leave Go disabled.
Reproduce older evidence only at its recorded measurement revision with
its own procedure. No serving configuration changes are needed.

Run the focused offline checks with synthetic files and substitute collectors.

```sh
.venv/bin/python -B -m pytest -q -o asyncio_default_fixture_loop_scope=function \
    -p no:cacheprovider tests/test_http3_queue_provenance.py tests/test_http3_compiler.py
```
