#!/bin/sh
# Run from the clean standalone checkout on an Apple Silicon lab host.
# Export LAB_EDGE_SHA256 and LAB_RESOURCE_CLIENT_SHA256 from the trusted build.
set -eu
umask 077

test "$#" = 1 || { echo 'select one lab profile' >&2; exit 2; }
profile=$1
case "${1-}" in
  dispatch-full-paired|dispatch-paired|dispatch-shared|dispatch-split|dispatch-wire|dispatch-smoke-shared|dispatch-smoke-split|dispatch-smoke-wire)
    placement=${profile##*-}
    set -- --dispatch "$placement" --joint --backpressure
    case "$profile" in
      dispatch-paired) set -- "$@" --warmup 5 --measure 120 --sample 5 ;;
      dispatch-smoke-*) set -- "$@" --warmup 2 --measure 20 --sample 0.5 ;;
      *) set -- "$@" --warmup 300 --measure 1800 --sample 5 ;;
    esac ;;
  joint-pressure) set -- --joint --backpressure --producer-queues inline-first --wide-receiver --warmup 2 --measure 12 --sample 0.5 ;;
  joint-smoke) set -- --joint --backpressure --warmup 2 --measure 12 --sample 0.5 ;;
  joint-full) set -- --joint --backpressure --warmup 300 --measure 1800 --sample 5 ;;
  queues|queues-reversed|queues-off|queues-wide)
    order=inline-first
    case "$1" in queues-reversed) order=pipe-first ;; esac
    set -- --backpressure --warmup 2 --measure 12 --sample 0.5
    if [ "$profile" != queues-off ]; then
      set -- "$@" --producer-queues "$order"
    fi
    if [ "$profile" = queues-wide ]; then
      set -- "$@" --wide-receiver
    fi ;;
  equal-expiry) set -- --backpressure --equal-expiry-control --warmup 300 --measure 1800 --sample 5 ;;
  candidate) set -- --backpressure --warmup 300 --measure 1800 --sample 5 ;;
  saturation) set -- --backpressure --saturate-credits --warmup 2 --measure 12 --sample 0.5 ;;
  rollback) set -- --warmup 2 --measure 8 --sample 0.5 ;;
  *) echo 'select dispatch-full-paired, dispatch-paired, dispatch-shared, dispatch-split, dispatch-wire, joint-pressure, joint-smoke, joint-full, queues, queues-reversed, queues-off, queues-wide, candidate, equal-expiry, saturation or rollback' >&2; exit 2 ;;
esac
: "${scratch:?set scratch}" "${lab_host:?set lab_host}" "${certs:?set certs}" "${name:?set name}"
case "$name" in [!a-z]*|*[!a-z0-9-]*) echo 'invalid run name' >&2; exit 2 ;; esac
case "$lab_host" in *[!a-zA-Z0-9.-]*) echo 'invalid lab host' >&2; exit 2 ;; esac
case "$scratch:$certs" in /*:/*) ;; *) echo 'use absolute paths' >&2; exit 2 ;; esac
test -x "$scratch/tools/edge" && test -x "$scratch/tools/resource-client" || exit 2
test -f "$certs/fullchain.pem" && test -f "$certs/privkey.pem" || exit 2
test -f scripts/verify_http3_resource_policy.py || exit 2
if test -n "$(git status --porcelain --untracked-files=normal)"; then
  echo 'use a clean lab revision' >&2
  exit 2
fi
revision=$(git rev-parse HEAD)
observer=$(cd "$(dirname "$0")" && pwd)/pressure_heartbeat.py
mkdir "$scratch/$name"
compiler=$(python3 scripts/http3-buffer-lab/queue_build.py "$scratch/tools" "$revision" \
    --receipt "$scratch/$name/queue-build.pending.json")
readonly LAB_EDGE_SHA256 LAB_RESOURCE_CLIENT_SHA256 compiler revision
export LAB_EDGE_SHA256 LAB_RESOURCE_CLIENT_SHA256
verify_pressure_collection() {
    status=$?
    trap - EXIT
    if ! python3 scripts/http3-buffer-lab/queue_build.py "$scratch/tools" "$revision" \
        --recheck "$scratch/$name" --compiler "$compiler" --collector-status "$status"; then
        if [ "$status" -eq 0 ]; then status=1; fi
    fi
    exit "$status"
}
trap verify_pressure_collection EXIT
image=app-engine-http3-debian-deployment:local
# The observer variables and command arguments expand inside the container.
# shellcheck disable=SC2016
caffeinate -i docker run --pull=never --rm --init --network none --read-only --name "app-engine-credit-$name" \
  --tmpfs /tmp:rw,exec,nosuid,nodev,size=512m \
  --tmpfs /var/lib/nginx:rw,nosuid,nodev,size=16m \
  --tmpfs /var/log/nginx:rw,nosuid,nodev,size=16m \
  --cap-drop ALL --cap-add NET_BIND_SERVICE --cap-add SETUID --cap-add SETGID \
  --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER --cap-add KILL \
  --add-host "$lab_host:127.0.0.1" --add-host mcp.deployment.test:127.0.0.1 \
  --mount "type=bind,src=$PWD,dst=/repo,readonly" \
  --mount "type=bind,src=$observer,dst=/observer.py,readonly" \
  --mount "type=bind,src=$scratch/tools,dst=/tools,readonly" \
  --mount "type=bind,src=$scratch/$name,dst=/results" \
  --mount "type=bind,src=$certs/fullchain.pem,dst=/lab-cert/fullchain.pem,readonly" \
  --mount "type=bind,src=$certs/privkey.pem,dst=/lab-cert/privkey.pem,readonly" \
  --workdir /repo --env HOME=/tmp --env PYTHONDONTWRITEBYTECODE=1 \
  --env "LAB_REVISION=$revision" \
  --env "LAB_IMAGE=$(docker image inspect -f '{{.Id}}' "$image")" \
  --env "LAB_GO_VERSION=$compiler" \
  --env "LAB_HOST_HARDWARE=$(sysctl -n machdep.cpu.brand_string)" \
  "$image" sh -c '
    set -eu
    mkdir /tmp/observations
    /opt/hybrid-python/bin/python /observer.py > /tmp/observer-heartbeat.jsonl &
    observer=$!
    save() {
       kill "$observer" 2>/dev/null || :
       wait "$observer" 2>/dev/null || :
       cp /tmp/observations/* /tmp/observer-heartbeat.jsonl /results/
    }
    trap save EXIT
    "$@" --out /tmp/observations
  ' sh /opt/hybrid-python/bin/python scripts/verify_http3_resource_policy.py \
    --hostname "$lab_host" --certs /lab-cert --edge /tools/edge \
    --client /tools/resource-client --live-buffers --loss-every 200 --tcp-unsent "$@"
