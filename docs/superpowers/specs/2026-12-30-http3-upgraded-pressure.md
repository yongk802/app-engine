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
