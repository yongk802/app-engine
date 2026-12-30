# Reproduce the dedicated CPU study

For current managed P04 qualification use [the adopted reader](#managed-p04-qualification).
The older commands below reproduce earlier studies under their original scoring rules.

Use the [result and limitations](../../../docs/transport/http3-private-tcp.md)
and the [predeclared comparison](../../../docs/superpowers/specs/2026-12-27-http3-private-tcp-design.md).
For an offline replay, run the following from the result revision with
the pinned Python environment. The command writes the report to stdout
and returns a failing status if any required comparison fails.

```sh
.venv/bin/python scripts/summarize_http3_private_tcp.py \
    benchmarks/results/2026-12-27-http3-private-tcp
```

## Recollect

This verifier is specific to an Apple Silicon Mac with
[Virtualization.framework](https://developer.apple.com/documentation/virtualization/running-linux-in-a-virtual-machine).
The guest uses [virtiofs](https://docs.kernel.org/filesystems/virtiofs.html)
for the read-only boot inputs, read-only trial inputs and a new output
directory. Nothing mounts the host checkout, Docker socket or home
directory in the guest. The launch script creates owner-only temporary
hard links to the existing certificate and key and removes them on exit.
Use private scratch on the same filesystem as the two owner-owned regular
files. The key must be owner-only. Do not archive scratch, command
environments or console logs.

Prepare two clean standalone worktrees. Use
`64def966cc8713f5c184800d708fe3ef4a3ade53` to build and run the six
matched trials. Use the result revision to replay the observations.
The matched lab needs local Go 1.27.2 and its cached modules including
quic-go v0.67.0, Python 3.12, Swift, the local Rancher Desktop Alpine
Lima v0.2.47.rd13 image for 3.24.1 and the already available Debian
image pinned in `prepare.sh`. Boot inputs are checked by digest.
Export `iso` as the absolute path of the ISO, `certs` as the private
directory containing the authorized `fullchain.pem` and `privkey.pem`,
and `lab_host` as the matching DNS name. The only guest interface is
loopback. Only guest DNS overrides and kernel settings are used.

From the clean measurement worktree, set `python` to the absolute
path of the lab Python interpreter. Run the following in a private shell.

```sh
set -eu
umask 077
export scratch="$(mktemp -d /private/tmp/app-engine-isolated.XXXXXXXX)"
lab=scripts/http3-buffer-lab
sh "$lab/isolated/prepare.sh"
group="$scratch/series"
mkdir -p "$group/tools"
overlay=$("$python" "$lab/build_overlay.py" "$group/overlay" --queues --joint --dispatch)
(
    cd scripts/http3-edge
    export GOPROXY=off GOSUMDB=off CGO_ENABLED=0 GOOS=linux GOARCH=arm64
    go build -trimpath -mod=readonly -modfile "$group/overlay/lab.mod" \
        -overlay "$overlay" -o "$group/tools/edge" .
    go build -trimpath -mod=readonly -modfile "$group/overlay/lab.mod" \
        -overlay "$overlay" -o "$group/tools/resource-client" ./cmd/resource-client
)
run_isolated_trial() {
    caffeinate -i "$python" "$lab/isolated/run.py" "$group" "$@"
}
run_isolated_trial cancel-control private-control --smoke --cancel-repetitions 32
run_isolated_trial cancel-on private --smoke --cancel-repetitions 32
```

Replay each new directory via `trial(Path(...))` in
`scripts/summarize_http3_private_tcp.py` on the result revision before
continuing. Preserve failures and inspect the named failed checks. Keep
external work off the guest. Each of the next commands includes five
minutes of warm-up and 30 minutes of measurement.

```sh
run_isolated_trial control-1 private-control
run_isolated_trial on-1 private
run_isolated_trial on-2 private
run_isolated_trial control-2 private-control
```

Keep only those six result directories together in a fresh directory
next to a copy of the prior `2026-12-27-http3-dispatch` observations
and JSON report. The replayer accepts plain JSONL or deterministic
`gzip -n` records. Pass the fresh directory and `--fresh` to the result
replayer. It checks matching executables, workload, source, trust chain,
guest settings, sequence and individual runs. The comparison with
the saved public chain requires the same still-valid leaf. Revisit that
reference explicitly after renewal.

## Managed P04 qualification

See [the decision, upload comparison and replay commands](../../../docs/transport/http3-p04-upload.md).
Use the same isolated preparation as above with a **fresh** group and the
[queue mutation overlay](#queue-mutation-study) including `--changes`.
Use clean measurement revision `738de4f567f8e64eb0887b96cf10dc0181cbd292`
for the saved series. Build both tools, define `run_isolated_trial` and
record their digests separately **before** starting a guest.

```sh
"$python" "$lab/queue_build.py" "$group/tools" "$(git rev-parse HEAD)" > "$scratch/queue-build.json"
run_isolated_trial a-optimized-smoke private --p04-control --smoke
run_isolated_trial b-fixed-smoke private --p04 --smoke
```

Inspect each preflight. Keep both and stop on a failed check. Run the
two sustained guests separately, verifying each before continuing.

```sh
run_isolated_trial b-fixed private --p04
run_isolated_trial a-optimized private --p04-control
```

In the result worktree use the replay command below for each complete
guest. Supply the independent preflight receipt for a new clean build.
The reader and duration are derived from the guest receipt. The saved
series uses canonical archive paths and its own pinned build. Smoke and
control replays deliberately return 1 even when their checks are clean.
Check `blocking`, `managed_p04` and the underlying observations before
continuing. Exit 2 signals malformed or unmatched evidence.

```sh
.venv/bin/python scripts/summarize_http3_p04.py --guest "$group/b-fixed" \
    --trusted-build "$scratch/queue-build.json"
```

Use the [same export precautions](#fixed-periodic-p04-measurement).
Archive to `qualification/a/optimized-smoke`, `qualification/b/fixed-smoke`,
`qualification/b/fixed` and `qualification/a/optimized` respectively.
For separate MCP coverage add `--mcp-discovery` to `--p04`, with
`--mcp-padded` for the mixed-size workload. Synchronous callback
measurements stay separate. To roll back the observer use
`--p04-control`. To return to the conventional server leave the Go
transport profile unset. None of these commands starts a host listener.

## Negative controls

Use a separate clean checkout of
`f35a0998eaa0ffac1640d54f16f459319651b69d`. Build both binaries again in a
new group with the same options. Run `private-control --smoke` with
`--pause before` and `--pause after` under separate trial names.
Each deliberately stalls the enrolled fixture once during HTTP/2
cancellation. Expect a failed client and incomplete clock exchange.
The ordinary launcher and all six matched runs lack this pause.
Keep these failures separate from qualification. Every guest, including
one with a failed preflight, terminates after the single verifier process.
Check `guest.json`, `run.json` and the independent release and terminal
records before deleting the owned scratch directory.


## Shorter kernel observation

The kernel timing diagnostic has its [own acceptance criteria](../../../docs/superpowers/specs/2026-12-27-http3-queue-observer.md).
Use another group from the diagnostic revision listed in the report.
Rebuild both tools and run the enabled `private --smoke --direct-scan`
profile. The guest must prove exact equality between two ss snapshots
and one intervening in-process read on nonempty TCP and UDP queues.
Discard a run with a missing field, interrupted dump or failed calibration.
Continue with `private --direct-scan` only if calibration and the smoke
checks pass and the median bracket gets shorter.

The diagnostic replaces only the kernel portion between the two
measurement fences. It uses the Linux [sock_diag interface](https://man7.org/linux/man-pages/man7/sock_diag.7.html),
the [IPv4 diagnostic layout](https://github.com/torvalds/linux/blob/v6.18/include/uapi/linux/inet_diag.h),
the [socket memory fields](https://github.com/torvalds/linux/blob/v6.18/include/uapi/linux/sock_diag.h)
and the [TCP_INFO counters](https://github.com/torvalds/linux/blob/v6.18/include/uapi/linux/tcp.h).
The original independent ss resource scans continue during this trial.
Keep separate output directories and the same packet loss, capacity and
timing requirements. Failed or missing observations remain failed.

## Replay the interrupted run and extended cancellation tests

Keep the first failed reader run as `direct-incomplete` alongside
`direct-smoke`. The traceback repair is at
`a084644eb6d98229528ff08540b944bb367ad294`. In a separate clean
worktree at that revision, rebuild the same tools. Repeat the two
reader commands as `retry-smoke` and `retry-long`, keeping the same
calibration check. In the diagnostics directory, include both
`timeout-before` and `timeout-after` from the fault controls. The
diagnostic script requires the matched JSON report next to its inputs.

Use the original measurement revision, group and shell function for
the extra cancellations. Start one guest at a time. Replay each
guest before the next. Keep these results separate from the six
matched trials. Each invocation includes a pair of standard pressure
probes and 56 additional pairs.

```sh
run_isolated_trial probe-on-2 private --smoke --cancel-repetitions 56
run_isolated_trial probe-off-2 private-control --smoke --cancel-repetitions 56
run_isolated_trial probe-off-3 private-control --smoke --cancel-repetitions 56
run_isolated_trial probe-on-3 private --smoke --cancel-repetitions 56
run_isolated_trial probe-on-4 private --smoke --cancel-repetitions 56
run_isolated_trial probe-off-4 private-control --smoke --cancel-repetitions 56
```

The cancellation replayer accepts `--pack /absolute/path/to/probe-on-2`
after a fresh destination directory. Each compressed JSONL record is a
pair containing a basename and the exact UTF-8 text of one JSON or JSONL
file. The writer round-trips and compares each file before returning.
Only package the approved output directory after checking its contents.

To replay the saved observations from the result revision run

```sh
results=benchmarks/results/2026-12-27-http3-private-tcp
.venv/bin/python scripts/summarize_http3_private_cancellation.py "$results-cancellation"
.venv/bin/python scripts/summarize_http3_private_diagnostics.py "$results-diagnostics"
```

Both commands write JSON to stdout. A failing check returns status 1.
Check the individual trial and timing fields, including deliberate
failure controls, before interpreting either report.

## Queue mutation study

Use the [queue study](../../../docs/transport/http3-queue-changes.md) for
the results and scope. Keep experimental Go off on ordinary installations.
The VM has no external network interface. Follow the prerequisites and
scratch preparation above. Collect from clean standalone worktrees.
Use the final result revision for replay. The archived receipt covers
the build identity and hashes of the executables, helper files and raw
artifacts. Keep the same pinned dependencies and compare the trust
chain, workload and placement before interpreting the results.

For the matched study use `7d5a369b70bcf7a5d0e4a5119023c2b0be2587c4`.
Build with the following overlay command in place of the earlier one.
Run the same two Go builds and define `run_isolated_trial` as above.

```sh
overlay=$("$python" "$lab/build_overlay.py" "$group/overlay" \
    --queues --joint --dispatch --changes)
```

For each new folder, only export the JSON and JSONL measurement
files from that folder. Never export the guest table, input tree,
console logs, credentials, socket paths or command environment.
Replay both smoke runs before the sustained pair. Both arms use
the same binaries and TCP_NODELAY policy. The missing flag in the
control leaves the shared table absent.

```sh
run_isolated_trial events-smoke private --smoke --queue-changes
run_isolated_trial control-smoke private --smoke
```

From the result revision, use `replay(Path(...), changed=True, full=False)`
in `scripts/summarize_http3_queue_changes.py` for the enabled short run,
and `changed=False` for the control. Inspect `failed_checks`. Then use
the same clean measurement worktree and scratch group for the long pair.

```sh
run_isolated_trial control private
run_isolated_trial events private --queue-changes
```

Put only those four folders together next to the reference
`2026-12-27-http3-private-tcp.json`. The following command uses the
checked-in observations. It accepts original JSONL or `gzip -n` files,
prints the full report and returns a nonzero status on a failed gate.

```sh
.venv/bin/python scripts/summarize_http3_queue_changes.py \
    benchmarks/results/2026-12-27-http3-queue-changes
```

For a rollback, omit `--queue-changes` and `--queue-survey` or remove
the temporary overlay entirely. Neither option is available on the
ordinary server. The comparison does not authorize a rollout.

### Independent full kernel survey

This diagnostic has its own [plan](../../../docs/superpowers/specs/2026-12-27-http3-queue-survey.md).
Use a new group and rebuild the same overlay on
`bab949aed9c3c6b0b1e255b96e16fb3524aa0049`. The survey reads from a separate
file description on the sampler CPU. Its compact observations are
written directly to `queue-survey.jsonl.gz`. Retain that gzip file
byte-for-byte. All other trial records use the preceding archive rules.

```sh
run_isolated_trial smoke private --smoke --queue-changes --queue-survey
```

Check `check_run(Path(...), full=False)` from
`scripts/summarize_http3_queue_survey.py` in the result revision.
Inspect both `failed_checks` and `survey.failed_checks`.
Collect the long run only after the short guest validates the workload,
nonempty calibration, timing, counter comparisons and cleanup.

```sh
run_isolated_trial sustained private --queue-changes --queue-survey
```

Keep just these two result directories together. Replay with the
following command. Independent survey coverage and the original verdict
are separate fields. A failure in either returns a nonzero exit status.

```sh
.venv/bin/python scripts/summarize_http3_queue_survey.py \
    benchmarks/results/2026-12-27-http3-queue-survey
```

### Fixed periodic P04 measurement

See the [study design](../../../docs/superpowers/specs/2026-12-28-http3-periodic-p04.md) and
[results](../../../docs/transport/http3-periodic-p04.md). From the result revision, replay the
archive with the pinned Python environment.

```sh
.venv/bin/python scripts/summarize_http3_periodic.py \
    benchmarks/results/2026-12-28-http3-periodic-p04
```

The report keeps the original periodic gate, new full-namespace gate,
all other sustained checks and every failed preflight. A failed check
gives status 1 even when the new periodic measurement passes.
Use an empty results directory for a fresh study. Its parent must also
hold the referenced private TCP report, queue change and survey reports,
and their original sustained joint observations. Preserve each run as
above. Keep the fixed reader's `queue-survey.jsonl.gz` byte-for-byte.

For each run, export the metadata to a fresh archive destination
from the result worktree, keeping the original with the private guest
materials. Set `raw` to that run's source directory and `archive` to
its output directory. The command refuses to replace a file.

```sh
.venv/bin/python scripts/http3_periodic_receipt.py "$raw/run.json" "$archive/run.json"
```

This removes the literal certificate name and includes the SHA-256
digests of that name and the complete original receipt. The replay
checks both against the already pinned reference identity, reconstructs
the canonical bytes in memory and verifies the original digest.
All observed counters, times, outcomes and certificate fingerprints
stay unchanged. A fresh run must still match the reference identity.

Recollect from a clean, detached `cec97f74080861470d6b31b02e16371392a8306a`
worktree. Use the same preparation, `--queues --joint --dispatch --changes`
overlay, two binaries and private guest launcher as the queue mutation
study. The original observer is available with `--queue-changes`.
The faster path uses `--queue-fast`. The independent fixed schedule
uses `--queue-periodic` in place of `--queue-survey`. Run one guest
at a time, in the order shown.

```sh
run_isolated_trial control-smoke private --smoke
run_isolated_trial original-smoke private --smoke --queue-changes
run_isolated_trial optimized-smoke private --smoke --queue-changes --queue-fast
run_isolated_trial fixed-smoke private --smoke --queue-changes --queue-fast --queue-periodic
run_isolated_trial original-fixed-smoke private --smoke --queue-changes --queue-periodic
```

After each guest, run `replay(Path(...))` from
`scripts/summarize_http3_periodic.py` in the result worktree. Inspect
`failed_checks` and, if present, `periodic.failed_checks`. Diagnose a
failed preflight before proceeding. Retain the original and number
immediate repeats with a suffix starting at `-2`. The archive contains
the unsuccessful `original-smoke` and its identical repeat. Proceed
to the sustained series after confirming the short profiles.

```sh
run_isolated_trial control private
run_isolated_trial original private --queue-changes
run_isolated_trial optimized private --queue-changes --queue-fast
run_isolated_trial fixed private --queue-changes --queue-fast --queue-periodic
run_isolated_trial original-fixed private --queue-changes --queue-periodic
```

If a pre-dispatch failure occurs, preserve the original and repeat
that same arm immediately with a numbered suffix. The archived
control required `run_isolated_trial control-2 private` before the
original tracking arm. The replay keeps the first comparisons and
separate confirmation comparisons. It includes missed offers during
warm-up and reports the service phase of overlapping successful calls.

The [maintenance checkpoint](https://github.com/yongk802/app-engine/commit/20e672f76e2b62454ed6d019bdfa6d8ea8fb3d92)
also retained a failed `original-fixed`. To reproduce the December 29
confirmation, keep every earlier directory and reuse the identical
boot inputs and measurement build. Check the image digest in
`isolation.json` and the executable digests in `queue-build.json`
before comparing results. Run these two guests sequentially.

```sh
run_isolated_trial original-fixed-2 private --queue-changes --queue-periodic
run_isolated_trial fixed-return private --queue-changes --queue-fast --queue-periodic
```

The return uses the same optimized profile as `fixed`. If it has a
pre-dispatch miss, retain it and run one identical `fixed-return-2`.
Replay the entire archive. The top-level `observer_comparison` uses the
first attempts. The nested `confirmation.profiles` identifies the runs
used in `confirmation.observer_comparison`. Check the `matched` values
before interpreting either comparison. The program checks the declared
order against the guest intervals and gives each trial its own verdict.

Omit both new options to restore the original observer. Omit all
queue study options to run the control. Remove the measurement overlay
to return to the ordinary build. No lab flag changes the normal launch
profile.

#### Observer microbenchmarks

Use the same clean measurement worktree and local Debian image. These
tests require no certificates. The Python experiment alternates the
order of the two configurations, counting a final state digest after
each trial. The Go benchmark counts a pair of updates to a single
provider gauge per operation, with all original samples first.

```sh
image=$(sed -n 's/^image=//p' "$lab/isolated/prepare.sh")
docker run --pull=never --rm --network none --read-only --cap-drop ALL \
    --tmpfs /tmp:size=16m -v "$PWD/scripts:/scripts:ro" \
    -e PYTHONPATH=/scripts:/scripts/http3-buffer-lab:/scripts/http3-buffer-lab/isolated \
    -e APP_ENGINE_HTTP3_MCP_BACKHAUL_PORT=7777 \
    --entrypoint /opt/hybrid-python/bin/python "$image" -B \
    /scripts/http3-buffer-lab/profile_queue_changes.py --cycles 20000 --pairs 6
(
    cd scripts/http3-edge
    export GOPROXY=off GOSUMDB=off CGO_ENABLED=0 GOOS=linux GOARCH=arm64
    go test -c -trimpath -mod=readonly -modfile "$group/overlay/lab.mod" \
        -overlay "$overlay" -o "$group/bench-go" .
)
docker run --pull=never --rm --network none --read-only --cap-drop ALL \
    --tmpfs /tmp:size=16m --mount "type=bind,src=$group/bench-go,dst=/bench,readonly" \
    --entrypoint /bench "$image" -test.run '^TestLabQueue' \
    -test.bench '^BenchmarkLabQueueProvider$' -test.benchtime=400ms -test.benchmem -test.count=4
```

## Independent observer cost diagnostic

From the standalone repository, run the offline profile with the lab dependencies.

```sh
.venv/bin/python -B scripts/http3-buffer-lab/profile_instrument_cost.py --cycles 5 --pairs 2
```

The profiler alternates order and checks state digests for each case. Compare
`cpu_ns` within pairs. Allocation measurements use one separate cycle with
cyclic collection deferred. They report traced peak and retained memory.
The endpoint replies come from the benchmark app in memory. TLS samples are
synthetic and use the fast ledger. The measurements cannot establish latency,
real callback frequency, GC pauses or sustained delivery.

For a separate five-CPU guest diagnostic, add `--instrument-cost control`,
`--instrument-cost stream`, `--instrument-cost tls` or `--instrument-cost both`
to the private `--upload-study control --isolate-client` workload. The same
choices work with the fixed reader. Keep the reader constant within a pair.
The stream option reuses the timing class. The TLS option avoids rebuilding
an already empty gauge row after checking all provider fields.

Check `instrument_cost` in both `isolation.json` and `run.json`, including
the latter's engine confirmation. Even the explicit control belongs to this
separate comparison. It cannot count toward the registered upload study
or P04. Omit the flag to restore the original observers and receipts.

## MCP gateway buffer measurements

The [measurement design](../../../docs/superpowers/specs/2026-12-29-http3-mcp-queues.md)
and [observations](../../../docs/transport/http3-mcp-queues.md) cover a
separate networkless workload on the dedicated mTLS MCP gateway. These
options apply only to the lab. Do not load the observer into a service.
For offline replay in the results worktree run

```sh
archive=benchmarks/results/2026-12-29-http3-mcp-queues
.venv/bin/python scripts/summarize_http3_mcp_queues.py "$archive" --smoke-only
.venv/bin/python scripts/summarize_http3_mcp_queues.py "$archive"
.venv/bin/python scripts/http3_periodic_cadence.py "$archive/observed/fixed"
```

Both study commands print JSON and exit 1 when a failed attempt is
retained. The cadence diagnostic consumes a single long capture. It
keeps every offset and reports the original and fixed readers separately.

### Build the observer

Use the same pinned boot inputs and a new read-only guest image export
as [above](#recollect), or verified byte-identical inputs. For each
measurement revision use its own private scratch, two freshly built Go
binaries from the [queue overlay](#queue-mutation-study), and a clean
detached checkout. Do not copy binaries from a different revision.

Build the [dynamic module](nginx/ngx_http_p04_module.c) offline on
Linux arm64 against the [pinned toolchain](../../../benchmarks/results/2026-12-29-http3-mcp-queues-inputs.json).
The guest keeps its packaged nginx and libssl. The builder has no
certificate or guest mount. The recorded build used a disposable
Debian trixie-slim container, no network, all capabilities dropped,
no new privileges and a writable temporary container layer. The input
receipt lists the exact Debian archive packages, their SHA-256 values
and the signed indexes used to verify them. In that container, mount
the matching checked packages read-only at `/packages`, the current
`isolated/nginx` directory read-only at `/p04`, and a fresh empty
output directory at `/out`. Run the following under Bash in the
disposable builder only.

```bash
set -euo pipefail
for deb in /packages/*.deb; do
    dpkg-deb --fsys-tarfile "$deb" | tar --no-same-owner -x -C /
done
for tool in ld as ar nm readelf strip; do
    ln -s "/usr/bin/aarch64-linux-gnu-$tool" "/usr/local/bin/$tool"
done
bash /p04/build.sh /out
```

Check that the printed SHA-256 matches `MODULE_SHA256` in
[mcp_gateway.py](mcp_gateway.py). The launcher verifies it before
linking credentials and the guest checks it again. The recorded build
also passed `nginx -t` against the installed guest executable. Put
only the verified `ngx_http_p04_module.so` next to the two Go tools in
`$group/tools`. The control guests receive only the two Go binaries.

### Collect one series

Set the same private environment as [above](#recollect). Use measurement
revision `c083d3a9188dcbe2259b74eac29bfee816ea240a` for the corrected study. The first,
failed pilot used `3bf327c4221b8ba2d12fae150680652f8e8e6ef4` and stopped after the
third short profile. Keep its three directories under `pilot/` when
replaying the historical series. A fresh guest can be checked separately
with the result replayer's `check_run` before advancing.

```sh
run_mcp_queues() {
    arm=$1
    label=$2
    shift 2
    caffeinate -i "$python" "$lab/isolated/run.py" "$group" "$arm-$label" private \
        --queue-changes --queue-fast --queue-periodic --mcp-discovery "$@"
}
run_mcp_queues ordinary fixed-smoke --smoke
run_mcp_queues observed fixed-smoke --smoke --mcp-queues
run_mcp_queues padded-observed fixed-smoke --smoke --mcp-queues --mcp-padded
run_mcp_queues padded fixed-smoke --smoke --mcp-padded
```

After each successful collection, review the numeric records and follow
the [same export rules](#fixed-periodic-p04-measurement). Save as
`$archive/$arm/$label`. The observed arms also contain
`mcp-nginx.jsonl` and `mcp-engine.jsonl`. Compress these exactly like
the other plain JSONL files. Retain failed attempts. A missed offer
or absent exact-sample coverage warrants one immediate identical
repeat with a `-2` suffix on the label. Stop and diagnose any other
unexpected failure. After all valid short profiles, the long order is

```sh
run_mcp_queues ordinary fixed
run_mcp_queues observed fixed --mcp-queues
run_mcp_queues padded-observed fixed --mcp-queues --mcp-padded
run_mcp_queues padded fixed --mcp-padded
```

Omit both new flags for ordinary concurrent discovery. Omit
`--mcp-discovery` too for the previous managed-only profile. Stopping
the disposable VM removes the module, private tmpfs spool and all guest
state. Verify there are no remaining credential input links or owned
processes before removing private scratch.
