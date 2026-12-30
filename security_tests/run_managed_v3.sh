#!/bin/bash
# Single-use, offline ARM permissions guest only. Discard the VM after every run.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C SYSTEMD_COLORS=0
umask 077
exec 3>&1 >/dev/null 2>&1

lab=/var/lib/app-engine-v3-audit
marker=/run/app-engine-v3-disposable
policy=/etc/app-engine-grants.json
phase=guard
probe_pid=
socket_started=
own_policy=
volumes=()
finish() {
    local code=$? status=FAIL
    trap - EXIT
    set +e
    if [[ $phase == complete && $code == 0 ]]; then
        printf '%s\n' 'AE_V3_RESULT {"status":"PASS","phase":"complete","no_grant":true,"approval_required":true,"approved":true,"proxied":true,"active_units":1,"systemd":true,"cgroup":true,"revoked":true,"prior_session":true,"remaining_units":0}' >&3
        exit 0
    fi
    # Only undo resources created here. Never stop units by pattern.
    if [[ $own_policy ]]; then rm -f -- "$policy.new" "$policy"; fi
    if [[ $probe_pid ]]; then
        kill -TERM "$probe_pid"
        wait "$probe_pid"
    fi
    if [[ $socket_started ]]; then timeout 10 systemctl stop app-engine-runner.socket; fi
    for volume in "${volumes[@]}"; do umount "$volume"; done
    if [[ $phase == guard ]]; then status=BLOCKED; fi
    printf 'AE_V3_RESULT {"status":"%s","phase":"%s"}\n' "$status" "$phase" >&3
    exit 1
}
trap finish EXIT
trap 'exit 1' HUP INT TERM

# No guest mutations above or inside these checks. Require both independent
# boot selections, PID 1, private storage, loopback only and a fresh release.
[[ $# == 0 && $EUID == 0 && $(uname -s) == Linux && $(uname -m) == aarch64 ]]
[[ $(< /proc/1/comm) == systemd && -f /sys/fs/cgroup/cgroup.controllers ]]
awk '{ for (i=1;i<=NF;i++) {
    if ($i ~ /^rdinit=/) { if ($i!="rdinit=/lab-init") exit 1; init_count++ }
    if ($i ~ /^ae_disposable=/) { if ($i!="ae_disposable=permissions") exit 1; lab_count++ }
} } END { if (init_count!=1 || lab_count!=1) exit 1 }' /proc/cmdline
[[ $(ls -1 /sys/class/net) == lo ]]
(( $(< /sys/class/net/lo/flags) & 1 ))
awk '/ - (virtiofs|9p|nfs|nfs4|cifs|fuse.sshfs) / {exit 1}' /proc/self/mountinfo
[[ -f $marker && ! -L $marker && $(stat -c %u:%g:%a:%h:%s "$marker") == 0:0:600:1:0 ]]
app_uid=$(id -u appengine)
app_gid=$(id -g appengine)
[[ $app_uid =~ ^[1-9][0-9]*$ && $app_gid =~ ^[1-9][0-9]*$ && $(id -gn appengine) == appengine ]]
cd /opt/ae-v3
[[ $(pwd -P) == /opt/ae-v3 && $(readlink -f .venv) == /opt/hybrid-python ]]
[[ -x .venv/bin/python && -f scripts/install-isolated-runner.py ]]
unsafe=$(find /opt /opt/ae-v3 /opt/hybrid-python -maxdepth 0 \( ! -uid 0 -o -perm /022 -o -type l \) -print)
[[ -z $unsafe ]]
unsafe=$(find scripts app_engine tests/fixtures/managed-v3 security_tests \( ! -uid 0 -o -perm /022 -o -type l \) -print -quit)
[[ -z $unsafe ]]
for item in "$lab" /etc/app-engine-runner.json "$policy" "$policy.new" \
    /run/app-engine-runner.sock /usr/local/libexec/app-engine /var/lib/app-engine-runner \
    /etc/systemd/system/app-engine-runner.socket /etc/systemd/system/app-engine-runner@.service
do
    [[ ! -e $item && ! -L $item ]]
done
units() {
    timeout 10 systemctl list-units --no-legend --no-pager --plain "$@" | awk '{print $1}'
}
existing=$(units --all 'app-engine-runner*' 'ae-*-start-*.service' app-engine.service)
[[ -z $existing ]]

phase=staging
umask 022
install -d -m 0755 "$lab" "$lab/apps"
install -d -m 0755 -o appengine -g appengine "$lab/apps/demo" \
    "$lab/state" "$lab/state/runtime" "$lab/state/multiplayer"
install -m 0644 -o appengine -g appengine tests/fixtures/managed-v3/{app.json,server.py} "$lab/apps/demo/"
for kind in data build; do
    volume="$lab/state/runtime/$kind/demo"
    install -d -m 0755 "$volume"
    mount -t tmpfs -o "size=16M,nr_inodes=4096,nodev,nosuid,uid=0,gid=$app_gid,mode=0770" tmpfs "$volume"
    volumes+=("$volume")
done

# Stage only the broker and executor. The full installer starts unrelated services.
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
umask 077
phase=broker
timeout 15 systemctl daemon-reload
timeout 15 systemctl start app-engine-runner.socket
socket_started=yes
[[ -S /run/app-engine-runner.sock ]]

phase=no_grant
probe=(timeout -k 5 120 runuser -u appengine -- env -i HOME="$lab/state" PATH=/usr/bin:/bin
    APP_ENGINE_PROCESS_ISOLATION=enforce nice -n 18
    /opt/ae-v3/.venv/bin/python -B -m security_tests.managed_v3)
"${probe[@]}" denied 3>&-
running=$(units --state=running 'ae-demo-start-*.service')
[[ -z $running ]]

phase=grant
own_policy=yes
install -m 0640 -o root -g appengine /dev/null "$policy.new"
cat > "$policy.new" <<'JSON'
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
mv "$policy.new" "$policy"

phase=dispatch
"${probe[@]}" granted > "$lab/dispatch.log" 3>&- &
probe_pid=$!
for _ in {1..60}; do
    if grep -qx READY "$lab/dispatch.log"; then break; fi
    kill -0 "$probe_pid"
    sleep 1
done
grep -qx READY "$lab/dispatch.log"

phase=systemd
unit=$(units --state=running 'ae-demo-start-*.service')
[[ $unit =~ ^ae-demo-start-[a-f0-9]{16}\.service$ ]]
properties=$(timeout 10 systemctl show "$unit" --no-pager \
    -p DynamicUser -p NoNewPrivileges -p RuntimeMaxUSec -p TimeoutStopUSec \
    -p CPUQuotaPerSecUSec -p MemoryMax -p TasksMax -p ControlGroup -p MainPID)
for expected in DynamicUser=yes NoNewPrivileges=yes RuntimeMaxUSec=10min TimeoutStopUSec=3s \
    CPUQuotaPerSecUSec=250ms MemoryMax=134217728 TasksMax=16
do
    grep -Fxq "$expected" <<< "$properties"
done

phase=cgroup
cg=$(awk -F= '$1=="ControlGroup" {print $2}' <<< "$properties")
pid=$(awk -F= '$1=="MainPID" {print $2}' <<< "$properties")
digest=$(printf demo | sha256sum)
[[ $cg == "/ae.slice/ae-${digest:0:32}.slice/$unit" && $pid =~ ^[1-9][0-9]*$ ]]
grep -Fxq "0::$cg" "/proc/$pid/cgroup"
awk -v engine="$app_uid" '
    /^Uid:/ { isolated = ($3 != 0 && $3 != engine) }
    /^NoNewPrivs:/ { nnp = ($2 == 1) }
    /^Seccomp:/ { filtered = ($2 == 2) }
    END { if (!isolated || !nnp || !filtered) exit 1 }
' "/proc/$pid/status"
group=/sys/fs/cgroup$cg
[[ $(< "$group/memory.max") == 134217728 && $(< "$group/pids.max") == 16 ]]
read -r quota period < "$group/cpu.max"
[[ $quota =~ ^[1-9][0-9]*$ && $period =~ ^[1-9][0-9]*$ ]]
(( quota * 4 == period ))

phase=revocation
rm -- "$policy"
own_policy=
result=0
wait "$probe_pid" || result=$?
probe_pid=
(( result == 0 ))
"${probe[@]}" denied 3>&-

phase=cleanup
running=$(units --state=running 'ae-demo-start-*.service')
[[ -z $running && ! -e $policy ]]
if [[ -e $group/cgroup.procs ]]; then
    remaining=$(cat "$group/cgroup.procs")
    [[ -z $remaining ]]
fi
timeout 15 systemctl stop app-engine-runner.socket
socket_started=
[[ ! -e /run/app-engine-runner.sock ]]
for volume in "${volumes[@]}"; do umount "$volume"; done
volumes=()
phase=complete
