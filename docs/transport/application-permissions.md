# Managed application permissions

Bead `atrium-yzhv0r.13` adds an opt-in `manifest_version: 3`. It gives a prebuilt
service a small set of permissions that the existing isolated runner can
enforce. The app requests them. The operator approves the exact package and
scope. The host still decides who may launch code. There is no transport
switch, new public listener, default change or required migration.

## Supported contract

| Contract and trust level | Support | Limits |
|---|---|---|
| v1 and v2 | Existing static content, external bindings and managed targets keep their existing rules and approval serialization. | External `entry_point` services are outside process isolation. `audit` and `legacy` run trusted code with host account privileges. |
| v3 managed web | Linux x86-64 or AArch64, working systemd namespaces, cgroup v2 IP filtering and accounting, seccomp, and Landlock ABI 4 or later. | Requires effective `enforce`, the authenticated root broker, provisioned bounded data and build volumes, and a current operator grant. Missing support refuses launch. |
| Other platforms | v3 manifests can be inspected. Existing platform support for v1/v2 is unchanged. | macOS and Windows cannot run this profile. No Python sandbox or container fallback. |

See the [complete fixture](../../tests/fixtures/managed-v3/app.json), the
[editor schema](../../app.schema.json) and the [existing isolation boundary](../process-isolation.md).
The authoritative validator is `python -m app_engine.manifest --strict APP_DIRECTORY`.
A valid manifest can appear in the catalog before it has permission to run.
The v3 package has no static file fallback, even if it contains `index.html`.

* Declare an explicit app ID, version, label and icon. The single named web
  target is the default. The driver is `process`, scope `per_user`, and the only
  phase is `start`. Use a preinstalled `/usr/bin` executable with an argument
  array. No shell field, install, build, autostart, implicit environment,
  shared scopes, browser grants, multiplayer, direct QUIC or MCP declarations.
  Unsupported fields and duplicate v3 keys fail validation.
* A loopback HTTP 2xx on the declared health path is startup readiness.
  Its timeout is 1–120 seconds and strictly below the launch deadline.
  Each probe and retry uses the remaining budget. A response at or after
  expiry or an exited service cannot satisfy readiness.
  `streaming: http` describes the existing HTTP proxy's streaming response
  support. It grants no additional protocol. There is no ongoing health poll.
* `workspace: read-only` mounts the package at `/workspace`. `data: none`
  exposes no persistent data. `read-write` exposes only the current v3 scope
  at `/app-data`. No build mount is exposed. The broker still requires both
  bounded app volumes. State uses a new digest of app, target and subject in
  the v3 namespace. The engine creates only the scope directories. Use
  canonical Linux paths containing letters, digits, `_`, `-`, `.` and `/`.
* `loopback_tcp` lists at most 32 distinct ports in 1024–65535. Each must
  also be in the root runner's `service_ports` for this app. Empty denies all
  outbound connects. The assigned TCP listener is independent. Port grants
  identify a local service by port only. Authenticate the service separately.
  No legacy Package Tracker service, credential or mTLS mount is inherited.
* `secrets` lists up to 16 distinct uppercase identifiers. Each requires a
  nonempty, secret-marked UTF-8 value in this subject's app configuration
  (no NUL, at most 16,384 characters). Studio omits unchanged fields on save.
  It validates and persists the merged set of declared keys and their flags,
  serializing rotations per subject and app within the Studio instance.
  Local writes use a private temporary file and an atomic replacement.
  Cancelling the request after submission can still commit the rotation.
  The handler finishes checking affected launches before returning cancellation.
  Query configured fields and check launch state before another change.
  The runner injects only `APP_SECRET_<key>` at start. The remaining environment is
  `APP_ID`, `PORT`, `APP_BASE_URL`, `APP_PROXY_TOKEN`, fixed `PATH`, `HOME`,
  and `APP_DATA_DIR` when authorized. Each service must check the proxy token
  on every request, including readiness. Omit credentials from source and
  arguments. Raw process output is drained and discarded. Stopped v3 records
  discard resolved secrets. The existing host store still needs OS protection.
  A service can disclose any data deliberately entrusted to it.
* CPU percentage, memory in 64 KiB multiples and task count are per-unit
  ceilings inside the existing aggregate per-app slice. Requested values
  above root policy fail. The monotonic execution deadline spans readiness,
  reuse and automatic restart. Lifecycle status withholds the endpoint as
  soon as the child exits or its deadline expires, including during cleanup.
  The unit has a separate `RuntimeMaxSec` bound.
  Shutdown grants 1–5 seconds before control-group termination. These limits
  bound a service lifetime, not each proxied request or an external side effect.

## Operator policy and access

Only `/etc/app-engine-grants.json` supplies v3 grants. It must be a regular
single-link root-owned file in a root-controlled directory. Use mode `0640`
with the engine group. Keep it outside package and user state. Install changes
by atomic replacement. The policy is limited to 256 KiB and one grant per
app, target and subject. Missing, malformed, ambiguous or stale policy denies
execution. No environment variable, HTTP approval, code trust or manifest can
grant these rights.

The [example grant](../../security_tests/run_managed_v3.sh) is only for the pinned local fixture. For another package,
independently review each requested field and the full immutable release.
Compute `package_sha256` with `app_engine.code_approval.tree_digest` on the
actual package, including file modes. Compute `subject_sha256` as SHA-256 of
the exact UTF-8 host subject ID. Any package change needs a new grant.
The engine checks the current catalog and package, the root broker compares
the declared target, exact grant, mounts, command and network policy, and the
unprivileged executor rehashes the mounted package before exec. Keep the
source immutable while active. These checks do not freeze host-side files.
The broker trusts the authenticated engine UID for the user identity.

The standalone dispatcher maps the owner to `local`. Players use their
individual subject IDs. Public app and player allowlists still apply. Only the
owner on the launcher origin can approve code. Players can open permitted apps
and use their own sessions. They cannot approve code or provision secrets
through the owner's configuration routes. Owner code approval binds the app ID,
target, canonical package root and verified package digest. Moving a release or
changing its content requires a fresh approval. App ID alone conveys no v3
code trust. Each user still needs an operator grant and required configuration.
The reusable router depends on its embedding
host for authentication, app visibility and session authorization.

**Revocation takes effect on admission.** Preview, approval, launch under the
scope lock, warm reuse, broker admission, readiness and restart recheck the
grant. A removed grant blocks new opens. Prior sessions and in-flight work can
continue until explicitly stopped or the deadline expires. To revoke promptly,
withdraw the grant and close affected sessions and stop their live launches.
A credential already received or a completed external action cannot be recalled.

## Evidence and rollback

At `85c54a6` the focused offline suite passed 227 checks, including the
two fixed v1/v2 fingerprints from `15d3c107`, real legacy loopback launches,
the v3 dispatcher, two principals, stale approvals, restart, shutdown,
mount and network policy, quota generation, package changes and installer
imports. One Starlette TestClient deprecation warning remained. The strict
manifest CLI passed. The v3 tests simulated Linux process startup and used
a socket pair for the handler. The [subsequent integration run](../../benchmarks/results/2026-12-30-readiness/manifest-tests-7234bec.json)
passed 255 tests, including the legacy manifests and registry, approval,
permission, state and guest checks. The [live guest](#measured-systemd-smoke)
separately tested the broker, process identity, dispatch and quota settings.

Reproduce the new contract checks from the checkout with

```bash
nice -n 18 .venv/bin/python -m pytest -q tests/test_manifest_v3.py \
  tests/test_execution_grants.py tests/test_managed_permissions.py tests/test_managed_guest.py
nice -n 18 .venv/bin/python -m app_engine.manifest --strict tests/fixtures/managed-v3
```

Roll back by withdrawing the affected grant, stopping the service and
restoring the prior reviewed v1/v2 package and its original state. Preserve
the v3 data separately. Do not relabel an untrusted v3 package as v2 or
switch isolation to host mode. Upgrade the runner before enabling v3.
Restore any older runner only after retiring all v3 packages. Old brokers
reject v3's version-2 command wire. A new broker rejects legacy wire for v3.

## Offline check in a fresh guest

Run [the guest script](../../security_tests/run_managed_v3.sh) only in a **new
single-use AArch64 systemd VM**. Use private storage, no host shares, no NIC,
no credentials, no existing App Engine units or state and only working
loopback. Leave the frozen transport guests and snapshots untouched. The
kernel needs the facilities in the supported contract above. Have the guest
launcher supply both `rdinit=/lab-init` and `ae_disposable=permissions` at boot.
The init handoff must leave systemd as PID 1 with cgroup v2 available.

Stage a root-controlled checkout at `/opt/ae-v3` with `app_engine/`, `scripts/`,
`security_tests/` and the unchanged LF files in `tests/fixtures/managed-v3/`.
Link its `.venv` to a root-controlled offline `/opt/hybrid-python` with the
project dependencies. Provision system `/usr/bin/python3` 3.10 or later,
Bash, coreutils, findutils, util-linux, awk, grep and an unprivileged
`appengine` account with primary group `appengine`. The account needs read and
traverse access to the release and Python environment. The guest owner
must create an empty regular file `/run/app-engine-v3-disposable`, owned by
`root:root`, mode `0600`, with one link. Never create this marker on a host.

Have a root oneshot service **inside that guest** execute

```bash
/bin/bash /opt/ae-v3/security_tests/run_managed_v3.sh
```

The script checks the boot, marker, interfaces, mounts and fresh state before
writing. It stages only the broker, executor and socket units with
`_install_release`. It uses separate bounded 16 MiB tmpfs mounts for the
fixture's data and build volumes. The [unprivileged probe](../../security_tests/managed_v3.py)
uses the ordinary ASGI router with a synthetic local owner and isolation set
to `enforce`. No engine HTTP listener or price gateway starts.

1. Without a grant, opening the fixture must return `execution_denied`.
2. Root atomically installs the reviewed literal fixture grant. A new open
   must still return `approval_required` for the previewed fingerprint. After
   approval, token-checked readiness and a proxied GET must succeed.
3. While the session remains open, root checks one running fixture unit,
   dynamic credentials, no new privileges, a ten-minute runtime, three-second
   stop timeout and the declared resource settings. The main PID must belong
   to the unit's cgroup, have a distinct non-root effective UID and report
   no new privileges with seccomp filtering. Its live CPU quota must be 25%, memory limit
   134217728 bytes and task limit 16.
4. Root withdraws the grant. A new open must fail while the existing session
   still proxies successfully. The probe closes that session and explicitly
   stops its launch. A fresh probe checks refusal again. The script verifies
   zero running fixture units, stops the socket and unmounts both volumes.

Keep only the single `AE_V3_RESULT ` JSON line and the exit status. Success
requires exit zero, `status=PASS`, `phase=complete` and all checks above.
`BLOCKED` identifies a refused preflight. `FAIL` gives the failed phase.
Missing output or a timeout is inconclusive. Discard the guest on every
outcome. This check covers live dispatch and quota settings. Browser login,
public traffic, TLS and independent kernel filesystem and egress checks
remain separate.

## Measured systemd smoke

Revision `3a409935113338d6bea64b7758a81449bfe4e351` ran on an Apple Silicon
host with one fresh offline Linux AArch64 guest at a time. Each had four
vCPUs, 6 GiB RAM, two read-only block devices, no network device and no
host directory shares. Debian systemd 257 booted Linux 6.18.60-0-virt.
CPython 3.15.2 matched the active dependency pins. The kernel reported
Landlock ABI 7. These availability checks alone cannot establish policy
enforcement.

The [first inventory](../../benchmarks/results/2026-12-30-readiness/linux-inventory-1.json)
stopped at the systemd marker even though environment data arrived. The
host correctly rejected that incomplete sequence. We added explicit line
boundaries around boot records, retained only allowlisted marker names
and verified the [parser tests](../../benchmarks/results/2026-12-30-readiness/guest-tests-3a40993.json).
The [second inventory](../../benchmarks/results/2026-12-30-readiness/linux-inventory-2.json)
passed with all required markers. A new [permissions guest](../../benchmarks/results/2026-12-30-readiness/linux-permissions-1.json)
then verified refusal without a grant, independent approval, token-checked
dispatch, a distinct dynamic UID, seccomp, live control group membership,
25% CPU, 128 MiB and 16 tasks. Revocation blocked new opens. The prior
session remained usable until explicit closure. Cleanup left zero fixture
units. This is one application with one synthetic principal. The separate
two-app isolation and public-role requirements still apply.

To reproduce, use an unprivileged Apple Silicon lab account, Swift with
Virtualization.framework and a private directory with no credential inputs.
Use the cached kernel, initrd and exported `source/root.tar` matching the
digests in the receipt. The [preparation recipe](../../scripts/http3-buffer-lab/isolated/prepare.sh)
describes the local assets. A new tar export might have a different digest.
Treat that as a new input requiring review. The [launcher](../../scripts/transport-guest/run.py)
checks ownership, permissions and the digests of staged private copies.
Only files from the verified checkout enter the payload. Use a clean tree
and record output outside it. Stop on a nonzero exit.

```sh
set -eu
umask 077
nice -n 17 .venv/bin/python -B scripts/transport-guest/run.py "$SCRATCH" inventory > "$OUT/inventory.json"
nice -n 17 .venv/bin/python -B scripts/transport-guest/run.py "$SCRATCH" permissions > "$OUT/permissions.json"
```

The guest launcher creates the account and marker inside each disposable
permissions guest, discards writable state and reports only approved fields.
Do not run the guest provisioning scripts directly on an installed host.

## Separation between applications and principals

The [Q-S04 receipt](../../benchmarks/results/2026-12-30-readiness/linux-separation-1.json)
uses standalone revision `8f91e7cd1dbc488d8334170792d3eb776d558594` and the
same Linux ARM64 image, kernel and initial ramdisk as the permissions
trial. The [offline checks](../../benchmarks/results/2026-12-30-readiness/separation-tests-8f91e7c.json)
passed 39 cases. In a clean checkout of that revision, repeat the guest
with the same inputs and a fresh output file.

```sh
nice -n 17 .venv/bin/python -B scripts/transport-guest/run.py "$SCRATCH" separation > "$OUT/separation.json"
```

Two synthetic apps and two principals held three distinct live execution
identities and three separate state scopes. Five cross-scope approvals
and four cross-session attempts were refused. The fixtures verified
read-only source, scoped secrets, separation of state even for the same
app with a different principal, and six allowed and six denied service
requests. Quotas were checked twice. Rotating one principal's
[application secret](../../security_tests/separation.py) invalidated
the old session. Only that scope started a replacement service unit. The
[operator grants](../../scripts/transport-guest/separation.py) stayed
unchanged. The unavailable broker refused launch before starting any
unit. No managed units remained after cleanup.

This evidence applies to the enforced Linux broker in a disposable guest
without external network access or host shares. It does not qualify
arbitrary code in legacy mode or cover other kernels and architectures.

### Staged transport revision

Fresh [permissions](../../benchmarks/results/2026-12-30-readiness/linux-permissions-e9502dd.json)
and [separation](../../benchmarks/results/2026-12-30-readiness/linux-separation-e9502dd.json)
guests at `e9502dd0d6167bb3336f3373a328b7415c17e69c` reproduced
the entire original assertion sets. Each used the same kernel, initial
ramdisk and root image, no network device and no directory shares.
All five cross-approval and four cross-session attempts were refused.
Missing broker support permitted zero starts. No execution units remained.

Run the two guest commands above sequentially with fresh output paths
at this revision. The repeat used nice level 18 for both. Compare the
measured outcomes, environment, boot digests and stage markers with
`python -m pytest -q tests/test_guest_evidence.py`. These isolated
enforcement results apply to Q-S04. The transport performance and
execution recovery scenarios use separate fixtures.
