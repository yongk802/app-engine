#!/bin/bash
# Run only as the unprivileged account in an isolated qualification environment.
set -euo pipefail
printf 'AE_SWITCH guard\n' >&2
[[ $# == 1 && $(pwd -P) == /tmp && $(id -u) == 65534 && $(uname -m) == aarch64 ]]
[[ $(ls /sys/class/net) == lo && $(awk '/^CapEff:/ {print $2}' /proc/self/status) == 0000000000000000 ]]
[[ $(awk '/^NoNewPrivs:/ {print $2}' /proc/self/status) == 1 && $(findmnt -no FSTYPE -T /tmp) == tmpfs ]]
if [[ $1 == container ]]; then
    [[ -f /.dockerenv && ,$(findmnt -no OPTIONS /), == *,ro,* ]]
elif [[ $1 == guest ]]; then
    grep -qw rdinit=/lab-init /proc/cmdline
    grep -qw ae_disposable=switch /proc/cmdline
    [[ $(findmnt -no FSTYPE /) == tmpfs && $(cat /sys/class/block/vda/ro) == 1 ]]
    [[ $(cat /sys/class/block/vdb/ro) == 1 && $(cat /proc/1/comm) == systemd ]]
    if grep -Eq ' (virtiofs|9p) ' /proc/mounts; then exit 2; fi
else
    exit 2
fi
umask 077
mkdir /tmp/{scratch,owner}
export HOME=/tmp/owner TMPDIR=/tmp/scratch LC_ALL=C PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
export PATH=/opt/hybrid-python/bin:/usr/sbin:/usr/bin:/sbin:/bin GOMAXPROCS=1
unset SSLKEYLOGFILE PYTHONPATH
printf 'AE_SWITCH locks\n' >&2
sha256sum -c tools.sha256 >/dev/null
cd ae
cmp requirements.txt /lab/requirements.txt
python -I -B - <<'PY'
from importlib.metadata import version
from pathlib import Path
from pip._vendor.packaging.requirements import Requirement
import ssl
import sys
assert sys.version_info[:3] == (3, 15, 2)
assert ssl.OPENSSL_VERSION.startswith("OpenSSL 3.5.10 ")
for line in Path("requirements.txt").read_text().splitlines():
    if line and not line.startswith(("#", " ", "\t")):
        req = Requirement(line.removesuffix("\\").strip())
        if not req.marker or req.marker.evaluate():
            assert str(req.specifier) == "==" + version(req.name)
PY
python -I -B -m pip check >/dev/null
printf 'AE_SWITCH inputs\n' >&2
[[ -x /usr/sbin/nginx && -x /tmp/edge && -x /tmp/wrapper ]]
printf 'AE_NGINX %s\n' "$(sha256sum /usr/sbin/nginx | cut -c1-64)" >&2
printf 'AE_SWITCH exercise\n' >&2
python -B scripts/verify_transport_switch.py --source /tmp/ae --edge /tmp/edge \
    --manifest /tmp/manifest.json --curl /tmp/wrapper
cd /tmp
sha256sum -c tools.sha256 >/dev/null
printf 'AE_SWITCH finished\n' >&2
