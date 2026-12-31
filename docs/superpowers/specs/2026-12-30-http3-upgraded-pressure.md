# Replay pressure measurements after the Go patch

The collection wrapper now checks Go 1.27.5. The historical producer check
expects 1.27.2 and the reference environment records that old compiler.
Feeding the verified new unmodified client build to the old identity check
returned false. This says nothing about delivery or memory.

Keep the original compiler, gates, observer sources, historical digests,
placement and control requirement for every registered comparison. Permit
one additional exact measurement build for a separate replay. Use a clean
`9589f65c40949a3ed2d305f96f1dba2dc4c067bd` checkout,
Go 1.27.5 on macOS ARM64, CGO-disabled Linux ARM64 binaries and the
[pre-recorded control build](../../../benchmarks/results/2026-12-30-readiness/slot-control-9589f65.json)
with SHA-256 `a38a8864c6acbca8ecc598806cfbe7a572697f73c795e2ca87cf487408364098`.
The logger must report this compiler and both exact digests. Never allow
the slot-wait client or a change to any other reference environment field
for this replay. Use a separate trusted file. Never compare timings across
the two toolchains.

Use the [four-CPU procedure](../../../scripts/http3-buffer-lab/isolated/README.md#managed-p04-qualification)
in a new group using the same verified tools. First collect the original
ss control with `private --p04-control --smoke`, then the fixed reader
with `private --p04 --smoke`. Recompute the checks on each before advancing.
Each has two seconds of warmup and 20 seconds of measurement. Preserve
every attempt. The only acceptable smoke result is a complete four-CPU
preflight with all applicable checks passed and no qualification credit.
For any future full comparison require a fresh fixed-reader guest followed
by its own same-build ss control, each with five minutes of warmup and
30 minutes of measurement. The [existing policy](../../transport/http3-p04-upload.md)
and every numerical threshold still apply. A full guest cannot borrow the
historical control or the upload diagnostic.

To roll back, keep the historical checkout and run its pinned replay.
The added compiler check runs only in offline analysis. Leave the Go edge
and advertisement off by default.

## Decisions and reproduction

Use the control build receipt linked above as a separate input, never the
guest's own copy. Record each original file digest and strip private names
with the [receipt exporter](../../../scripts/http3_periodic_receipt.py)
before retaining results. Verify both tool digests before and after every
guest. Place replays in a fresh directory with the four names below in
execution order. The first two are smoke checks. Never invent a file for
a missing observation.

```sh
proof=benchmarks/results/2026-12-30-readiness/slot-control-9589f65.json
check=scripts/summarize_http3_p04.py
# Apply to each complete guest as soon as it is collected.
.venv/bin/python -B "$check" --guest "$guest" --trusted-build "$proof"
# Only after a/optimized-smoke, b/fixed-smoke, b/fixed and a/optimized exist.
.venv/bin/python -B "$check" --series "$group" --trusted-build "$proof"
```

A clean smoke reports `PREFLIGHT_ONLY`. Single full upgraded guests report
`REQUIRES_CONTROL` for the fixed reader or `CONTROL_ONLY` for ss. Only a
complete verified series can return zero. Check the decision, blocking
checks and the raw evidence on exit 1. Exit 2 blocks the comparison.
Historical series retain their original labels for exact replay. Their
ss-only smoke rows had a misleading fixed reader label. The absence of
periodic measurements identifies those controls. Fresh control smoke
results report a null fixed reader.

## Historical replay

The [offline replay](../../../benchmarks/results/2026-12-30-readiness/p04-replay-b7d1761.json)
at `b7d1761` reproduced all 784,291 bytes of the original result. To
verify this separately, run the recorded command and compare its standard
output to the recorded historical file with `cmp`. This checks for a
change in the original verdict. It gives no new compiler or release credit.

## Preflights with both readers

The two separate networkless Linux ARM64 guests ran the verified
1.27.5 control binaries at `9589f65`, four vCPUs and 6 GiB of RAM.
Each checked 51 applicable conditions, passed 23 placement audits,
released both leases, refused both released sessions, removed the child
and returned zero active launches. Neither guest recorded a late failure,
an invalid success or an OOM kill.

| Reader | Measured successes / offers | Dropped toward server | Dropped toward client | Result |
| --- | ---: | ---: | ---: | --- |
| [ss only](../../../benchmarks/results/2026-12-30-readiness/gop-smoke-control-1-summary.json.gz) | 728 / 728 | 47 / 9,579 | 156 / 31,202 | PREFLIGHT_ONLY |
| [ss and fixed](../../../benchmarks/results/2026-12-30-readiness/gop-smoke-fixed-1-summary.json.gz) | 732 / 732 | 48 / 9,696 | 158 / 31,612 | PREFLIGHT_ONLY |

Request counts use the 20-second measured windows. The directional
datagram counters cover each full 22-second phase, including two
seconds of warmup. The
[retained checks](../../../tests/test_http3_pressure_replay_evidence.py)
validate the build pin, environment, order, drop counters, outcomes
and cleanup. The fixed reader completed its additional checks. Neither
preflight supplies a single sustained five-minute window. Both single
guest commands correctly exited with status 1 and an empty blocker list.
