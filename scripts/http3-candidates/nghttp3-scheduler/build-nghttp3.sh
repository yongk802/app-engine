#!/bin/sh
set -eu

version=$1
digest=$2
variant=$3
expected=$4
archive="nghttp3-${version}.tar.gz"
prefix="/artifacts/nghttp3-${variant}"

wget -q "https://github.com/ngtcp2/nghttp3/releases/download/v${version}/${archive}"
printf '%s  %s\n' "$digest" "$archive" | sha256sum -c -
tar -xf "$archive"
cd "nghttp3-${version}"
CFLAGS="-O2" ./configure --quiet --prefix="$prefix" --enable-lib-only --disable-static
make -s -j2
make -s install

cc -Wall -Wextra -Werror -std=c11 -I"$prefix/include" ../scheduler-probe.c \
    -L"$prefix/lib" -lnghttp3 -o scheduler-probe
LD_LIBRARY_PATH="$prefix/lib" ./scheduler-probe "$version" "$expected" > "$prefix/scheduler-proof.txt"
cat "$prefix/scheduler-proof.txt"

# Keep the physical versioned library and its runtime SONAME symlink only.
rm -rf "$prefix/include" "$prefix/share" "$prefix/lib/pkgconfig"
rm -f "$prefix/lib/libnghttp3.la" "$prefix/lib/libnghttp3.so"
