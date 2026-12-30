# Transfer one qualified lab artifact to isolated ARM64 Linux

Exercise the staged source and Linux binary from the instrumented macOS
package build against the Q-O01 exercise on a pinned Debian image. Bind
the receipt digest externally. Recompute every source byte from the
reviewed commit and verify Go build metadata against that commit.
Use a private tar stream. Include no repository metadata, host libraries,
cache, secrets, devices, mounts or network access. Reuse the existing
offline container runner with the pinned Debian and client image IDs.
Extract only the independently inventoried client and shared libraries
and identify the adapter separately. Verify distribution locks in situ.

Use one non-root process in the read-only container with temporary storage,
zero effective capabilities and loopback only. The same package may be
staged on a read-only input disk for a fresh no-share ARM64 Linux VM,
with unprivileged execution there. Never count a container as a bare guest
or a cross-build as execution. Reject any unknown platform or evidence
field, reordered or late event, absent result, missing coverage or digest
mismatch. Export only the verified fixed-schema receipt and tool identities.
On failure retain a classification and output digest without publishing
diagnostics. No retries within the exercise, no gate or default changes.
Rollback of this lab procedure is disposal of its private files and guest.
