# Packaged Linux ARM64 switch in a disposable VZ guest

This Q-L01 and Q-O01 rehearsal uses the [packaged operator sequence](2026-12-30-http3-switch.md)
and a passing [offline container control](2026-12-30-linux-switch.md).
Run once per attempt on an unprivileged Apple Silicon host with CPython 3.15,
the existing private guest scratch, local pinned client image and signing tools.
Use an idle, owner-only scratch directory outside the checkout. Supply the
independently recorded SHA-256 of each original JSON receipt. Keep each
attempt's stdout in a fresh private file outside the checkout.

```sh
umask 077
nice -n 18 .venv/bin/python -I -B scripts/transport-guest/run_switch.py "$SCRATCH" \
  --root "$PACKAGE_DIR" --proof "$PACKAGE_JSON" --sha256 "$PACKAGE_SHA" \
  --control "$DOCKER_JSON" --control-sha256 "$DOCKER_SHA"
```

## Control and transfer

Require a clean committed host runner, a valid package proof and a passing
Docker receipt for that exact proof. Check the control's identities, ordered
markers, stdout fingerprint and complete six-mode result. Reuse
`run_linux_switch.stage` to recreate the tar from the original source
revision, prebuilt ARM64 edge, Linux manifest, shell verifier, adapter,
curl and shared libraries. The only container invocation during staging
extracts the fixed file list from the pinned local client image with pulls,
mounts from the host and networking disabled. Require identical SHA-256 for
every tool and the complete inner tar before preparing the VM. The prebuilt
binary's Go metadata must match the source. Require the same nginx digest
in both results. The control runner, package revision and VZ runner can
differ and are recorded separately.

Keep the existing pinned kernel, initrd and Debian root, four CPUs, six GiB
of RAM, two read-only disks, no NICs or shares and a write-only console.
The second disk carries the trusted reporter, lock file, minimal validation
inputs and the inner tar as an opaque file. The receipt identifies the
second disk by `inputs.payload` and the inner tar by `tools.payload`.
The guest cannot write either disk or access a host directory.

## Execution and evidence

The existing systemd inventory runs before the switch role, which skips all
app-engine account and permission provisioning. Give this service a fresh
2 GiB executable, nosuid, nodev tmpfs at `/tmp`, mode 0700 and owner
65534. Drop all user and group identities to 65534, clear supplementary
groups and capabilities, and set no-new-privileges before opening the
inner tar. Check the guest role, systemd, loopback, isolation, credentials
and payload digest again. Unpack only into the private tmpfs and run
`/bin/bash /tmp/run-switch.sh guest` from there with private output streams.

Preserve the original 170-second systemd startup and 210-second VZ process
limits. Bound extraction at ten seconds and the verifier at 160 seconds,
both inside the systemd limit. Keep the original five-second drain,
ten-second cleanup, 60-second advertisement and 120-second rollback gates.
A host timeout, failed exit, changed checkout or failed scratch removal
cannot pass.

Validate the actual exit and both streams in the guest and again on the host
using `run_linux_switch.accepted`. Require at most 16,384 stdout bytes and
fewer than 1,024 stderr bytes with the exact marker order. Only a successful
allowlisted pair travels in numbered base64 frames, bound to the inner tar
and both stream digests. Reject reordered, partial, oversized, repeated or
foreign records and consoles over 256 KiB. Export the verified receipt and
fingerprints. Failures return only fixed stages, safe checkpoints and
available capture fingerprints. An oversized stream is rejected and its
capture flagged as over the limit. The failure digest covers only the bytes
captured, at most one byte past each limit. Never publish the console or
raw diagnostics.

This exercises one source-package launch on a native ARM64 Linux kernel
under Apple Virtualization. It supplies no bare-metal, wheel-launch, other
CPU, public deployment, policy-enforcement or resource-budget qualification.
Go remains default-off and release remains blocked.
