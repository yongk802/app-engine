# Reproduce the dedicated CPU study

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
