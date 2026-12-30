#!/bin/bash
# Never install, provision or configure anything outside this disposable VM.
set -euo pipefail
[[ $EUID == 0 && $(cat /proc/1/comm) == systemd ]]
grep -qw rdinit=/lab-init /proc/cmdline
role=$(sed -nE 's/.* ae_disposable=(inventory|permissions|separation|switch)( |$).*/\1/p' /proc/cmdline)
[[ $role == inventory || $role == permissions || $role == separation || $role == switch ]]
[[ $(ls /sys/class/net) == lo && $(cat /sys/class/block/vda/ro) == 1 && $(cat /sys/class/block/vdb/ro) == 1 ]]
if grep -Eq ' (virtiofs|9p) ' /proc/mounts; then exit 2; fi
[[ $(findmnt -no FSTYPE /) == tmpfs ]]
exec 3>/dev/hvc0
# systemd can leave terminal escape sequences without a terminating LF.
printf '\nAE_GUEST_STAGE services\n' >&3
trap 'echo "AE_GUEST_EXIT $?" >&3' EXIT
umask 077
cd /opt/ae-v3
export LC_ALL=C PATH=/usr/sbin:/usr/bin:/sbin:/bin
ip link set dev lo up
.venv/bin/python -I -B scripts/transport-guest/platform_probe.py >&3
if [[ $role == inventory ]]; then exit 0; fi
if [[ $role == switch ]]; then
    echo 'AE_GUEST_STAGE switch' >&3
    cd /tmp
    /usr/bin/setpriv --reuid=65534 --regid=65534 --clear-groups --no-new-privs \
        --bounding-set=-all --inh-caps=-all --ambient-caps=-all \
        /usr/bin/env -i PATH="$PATH" LC_ALL=C HOME=/tmp \
        /opt/hybrid-python/bin/python -I -B /opt/ae-v3/scripts/transport-guest/switch_guest.py >&3 3>&-
    exit 0
fi
echo 'AE_GUEST_STAGE provision' >&3
if getent passwd appengine || getent group appengine; then exit 2; fi
groupadd --system appengine
useradd --system --gid appengine --no-create-home --home-dir /var/lib/app-engine-v3-audit/state \
    --shell /usr/sbin/nologin appengine
test ! -e /run/app-engine-v3-disposable
install -o root -g root -m 0600 /dev/null /run/app-engine-v3-disposable
printf 'AE_GUEST_STAGE %s\n' "$role" >&3
if [[ $role == separation ]]; then
    /usr/bin/python3 -I -B scripts/transport-guest/separation.py >&3
else
    /bin/bash security_tests/run_managed_v3.sh >&3
fi
