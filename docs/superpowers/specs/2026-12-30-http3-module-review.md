# Release input review for the standalone Go patch

Review the exact staged bytes before considering the Go 1.27.5 update.
Confirm the four binaries against a separate package digest, their build
identity, the six linked module versions and hashes against go.sum, and
the staged Python dependency versions against the existing CI advisory
checker. Use only public dependency metadata. No application data,
dependency uploads, services, executable downloads or application launch.

Use the official Go module index to screen final single-version library,
toolchain and standard library pins. Compare the latest fix version for
each published entry, including base-version prereleases. Missing fixes
or a version below a fix require review. A package with no index entry
must stay visible. Record data digests and the index's own change time.
Do not assert source reachability, signature provenance, browser safety,
system package coverage or release approval from this check. Keep a hold
on any mismatching input, omitted dependency or missing audit result.
Changing the compiler, dependency lock, advisory metadata or package
requires a fresh review. Continue on the conventional path for rollback.
