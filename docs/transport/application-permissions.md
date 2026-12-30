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

The example below is only for the pinned local fixture. For another package,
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
a socket pair for the handler. They did not qualify live systemd, Landlock,
network filtering or cgroup enforcement. The guest procedure below remains
a separate acceptance step.

Reproduce the new contract checks from the checkout with

```bash
nice -n 18 .venv/bin/python -m pytest -q tests/test_manifest_v3.py \
  tests/test_execution_grants.py tests/test_managed_permissions.py
nice -n 18 .venv/bin/python -m app_engine.manifest --strict tests/fixtures/managed-v3
```

Roll back by withdrawing the affected grant, stopping the service and
restoring the prior reviewed v1/v2 package and its original state. Preserve
the v3 data separately. Do not relabel an untrusted v3 package as v2 or
switch isolation to host mode. Upgrade the runner before enabling v3.
Restore any older runner only after retiring all v3 packages. Old brokers
reject v3's version-2 command wire. A new broker rejects legacy wire for v3.

## Offline check in a fresh guest

Use a **new disposable systemd Linux guest** with its own private disk, no
host mounts, no external network, no credentials, no existing App Engine
units or state, and working loopback. Leave the frozen transport guests and
their snapshots untouched. Provision a root-owned, non-writable-by-others
source tree at `/opt/ae-v3`, including the fixture with LF line endings,
an offline `.venv` with the project's locked dependencies, system
`/usr/bin/python3` 3.10 or newer, Bash, util-linux, and an unprivileged
`appengine` user and group. Require the kernel features listed above.
The guest owner must explicitly mark only this disposable guest with an empty
root-owned `/run/app-engine-v3-disposable`. Run the following blocks in order
in one root Bash shell **inside that guest only**. They never start the
standard price gateway or an engine HTTP server.

```bash
set -euo pipefail
cd /opt/ae-v3
LAB=/var/lib/app-engine-v3-audit
test "$(id -u)" = 0
test "$(cat /proc/1/comm)" = systemd
test -f /sys/fs/cgroup/cgroup.controllers
test -f /run/app-engine-v3-disposable
test ! -L /run/app-engine-v3-disposable
test "$(stat -c %u /run/app-engine-v3-disposable)" = 0
test "$(id -u appengine)" != 0
test "$(id -gn appengine)" = appengine
for item in "$LAB" /etc/app-engine-runner.json /etc/app-engine-grants.json \
    /etc/app-engine-grants.json.new /run/app-engine-runner.sock \
    /usr/local/libexec/app-engine /var/lib/app-engine-runner \
    /etc/systemd/system/app-engine-runner.socket /etc/systemd/system/app-engine-runner@.service
do
    test ! -e "$item" && test ! -L "$item" || exit 1
done
install -d -m 0755 "$LAB" "$LAB/apps"
install -d -m 0755 -o appengine -g appengine "$LAB/apps/demo" \
    "$LAB/state" "$LAB/state/runtime" "$LAB/state/multiplayer"
install -m 0644 -o appengine -g appengine tests/fixtures/managed-v3/{app.json,server.py} "$LAB/apps/demo/"
for kind in data build; do
    volume="$LAB/state/runtime/$kind/demo"
    install -d -m 0755 "$volume"
    mount -t tmpfs -o "size=16M,nr_inodes=4096,nodev,nosuid,uid=0,gid=$(id -g appengine),mode=0770" \
        tmpfs "$volume"
done
```

Stage only the runner modules, executor and socket units with the release
installer's file checks. The test uses temporary, root-owned, separate
bounded filesystems in place of persistent production volumes.

```bash
nice -n 18 /usr/bin/python3 -I -B - <<'PY'
from pathlib import Path
import importlib.util
import json

spec = importlib.util.spec_from_file_location("installer", "scripts/install-isolated-runner.py")
i = importlib.util.module_from_spec(spec)
spec.loader.exec_module(i)
lab = Path("/var/lib/app-engine-v3-audit")
files = {i.LIB / "app_engine" / n: i.REPO / "app_engine" / n for n in i.MODULES}
files[i.LIB / "isolated_exec.py"] = i.REPO / "app_engine/isolated_exec.py"
for name in ("app-engine-runner.socket", "app-engine-runner@.service"):
    files[i.SYSTEMD / name] = i.REPO / "scripts/systemd" / name
policy = {"engine_user": "appengine", "engine_group": "appengine",
          "apps_roots": [str(lab / "apps")], "state_root": str(lab / "state/runtime"),
          "multiplayer_root": str(lab / "state/multiplayer")}
i._install_release(files, json.dumps(policy).encode(), "appengine", "appengine")
PY
systemctl daemon-reload
systemctl start app-engine-runner.socket
probe_v3() {
    runuser -u appengine -- env -i HOME="$LAB/state" PATH=/usr/bin:/bin \
        APP_ENGINE_PROCESS_ISOLATION=enforce nice -n 18 \
        /opt/ae-v3/.venv/bin/python -B -m security_tests.managed_v3 "$1"
}
probe_v3 denied
```

The first probe must refuse the launch without a grant. Install the explicit
fixture-only grant below. Do not derive it from user-provided declarations.

```bash
install -m 0640 -o root -g appengine /dev/null /etc/app-engine-grants.json.new
cat > /etc/app-engine-grants.json.new <<'JSON'
{
  "version": 1,
  "grants": [{
    "app_id": "demo", "target_id": "web",
    "subject_sha256": "25bf8e1a2393f1108d37029b3df5593236c755742ec93465bbafa9b290bddcf6",
    "package_sha256": "64d1e3971b4569c2f8d2986af7316965801b15b08b8e05a8433ccbd3a0d1c8c5",
    "execution": {
      "isolation": "linux-systemd", "workspace": "read-only", "data": "none",
      "loopback_tcp": [], "secrets": [], "cpu_percent": 25,
      "memory_bytes": 134217728, "tasks": 16, "deadline_seconds": 600,
      "shutdown_seconds": 3, "readiness": "health", "streaming": "http"
    }
  }]
}
JSON
mv /etc/app-engine-grants.json.new /etc/app-engine-grants.json
probe_v3 granted > "$LAB/dispatch.log" &
probe_pid=$!
for attempt in {1..60}; do
    if grep -qx READY "$LAB/dispatch.log"; then break; fi
    kill -0 "$probe_pid"
    sleep 1
done
grep -qx READY "$LAB/dispatch.log"
unit=$(systemctl list-units 'ae-demo-start-*.service' --state=running --no-legend --no-pager \
    | awk 'NR==1 {print $1}')
test -n "$unit"
cg=$(systemctl show "$unit" -p ControlGroup --value)
test -n "$cg"
test "$(cat "/sys/fs/cgroup$cg/memory.max")" = 134217728
test "$(cat "/sys/fs/cgroup$cg/pids.max")" = 16
read -r quota period < "/sys/fs/cgroup$cg/cpu.max"
test "$((quota * 4))" = "$period"
systemctl show "$unit" -p CPUQuotaPerSecUSec -p TasksMax -p MemoryMax \
    -p RuntimeMaxUSec -p TimeoutStopUSec -p DynamicUser -p NoNewPrivileges
mv /etc/app-engine-grants.json "$LAB/revoked-grants.json"
wait "$probe_pid"
cat "$LAB/dispatch.log"
test -z "$(systemctl list-units 'ae-demo-start-*.service' --state=running --no-legend --no-pager)"
probe_v3 denied
```

Expected evidence is one managed unit with the stated quotas, a successful
token-checked readiness request and proxied GET, a denied new open after
withdrawal, the prior session still live until stop, and zero remaining
running fixture units. The probe uses an in-process ASGI dispatcher with a
synthetic local owner. It does not test browser login, public traffic or
TLS. Save only the non-secret results. On refusal or any failed assertion,
record the failure and discard the guest. This smoke test cannot substitute
for independent kernel-level filesystem and egress checks.
