#!/bin/bash
# Run inside a disposable offline arm64 Debian builder, never the serving host.
set -euo pipefail
[[ $(uname -sm) == 'Linux aarch64' && $# == 1 ]]
source_dir=$(cd -- "$(dirname -- "$0")" && pwd)
target=$(realpath "$1")
[[ -d "$target" && ! -e "$target/ngx_http_p04_module.so" ]]
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cp -R /usr/share/nginx/src "$work/src"
cd "$work/src"
source conf_flags
./configure "${NGX_CONF_FLAGS[@]}" --with-cc=aarch64-linux-gnu-gcc-14 \
    --with-cc-opt="-O2 -g0 -fstack-protector-strong -D_FORTIFY_SOURCE=2 -mbranch-protection=standard" \
    --with-ld-opt="-Wl,-z,relro,-z,now" --add-dynamic-module="$source_dir"
make -s -f objs/Makefile modules
module=ngx_http_p04_module.so
strip --strip-unneeded "objs/$module"
sha256sum "objs/$module"
cp "objs/$module" "$target/"
