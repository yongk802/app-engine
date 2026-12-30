#!/bin/bash
# Disposable, non-root Debian container only. Read-only root and private tmpfs.
set -euo pipefail
printf 'AE_STEP environment\n' >&2
[[ $# == 2 && ($1 == provider || $1 == policy) && $2 =~ ^[0-9a-f]{40}$ ]]
[[ $(uname -m) == aarch64 && $(id -u) == 65534 && $(pwd -P) == /tmp/ae ]]
[[ $(ls /sys/class/net) == lo && -f /.dockerenv ]]
[[ $(findmnt -no FSTYPE /tmp) == tmpfs && ,$(findmnt -no OPTIONS /), == *,ro,* ]]
[[ $(awk '/^CapEff:/ {print $2}' /proc/self/status) == 0000000000000000 ]]
umask 077
mkdir /tmp/{scratch,owner,cache,tool}
export HOME=/tmp/owner TMPDIR=/tmp/scratch GOROOT=/tmp/usr/local/go
export PATH=/tmp/tool:$GOROOT/bin:/opt/hybrid-python/bin:/usr/sbin:/usr/bin:/sbin:/bin
export GOTOOLCHAIN=local GOWORK=off GOPROXY=off GOENV=off GOMAXPROCS=1 GOFLAGS=
export GONOPROXY=none GOPRIVATE='' GOVCS='*:off'
export GOMODCACHE=/tmp/gomod GOCACHE=/tmp/cache CGO_ENABLED=0 PYTHONNOUSERSITE=1
export LC_ALL=C PYTHONDONTWRITEBYTECODE=1
unset SSLKEYLOGFILE
printf 'AE_STEP locks\n' >&2
cmp requirements.txt /lab/requirements.txt
python -I -B - <<'PY'
from importlib.metadata import version
from pathlib import Path
from pip._vendor.packaging.requirements import Requirement
import ssl
import sys
assert sys.version_info[:3] == (3, 15, 2)
assert ssl.OPENSSL_VERSION.startswith('OpenSSL 3.5.10 ')
for line in Path("requirements.txt").read_text().splitlines():
    if line and not line.startswith(("#", " ", "\t")):
        req = Requirement(line.removesuffix("\\").strip())
        if not req.marker or req.marker.evaluate():
            assert str(req.specifier) == "==" + version(req.name)
PY
if [[ $1 == provider ]]; then
    printf 'AE_STEP modules\n' >&2
    (cd scripts/http3-edge && go mod download && go mod verify) >&2
    printf 'AE_STEP provider\n' >&2
    exec python -B scripts/verify_http3_provider_policy.py
fi
cat > /tmp/tool/curl <<'CURL'
#!/bin/sh
exec /tmp/lib/ld-musl-aarch64.so.1 --library-path /tmp/usr/lib:/tmp/lib /tmp/usr/local/bin/curl "$@"
CURL
chmod 0700 /tmp/tool/curl
version=$(curl -q --version)
grep -qw HTTP3 <<< "$version"
printf 'AE_STEP policy\n' >&2
exec python -B scripts/verify_http3_private_policy.py --edge /tmp/edge --h3-client /tmp/h3_probe \
    --curl /tmp/tool/curl --expected-revision "$2"
