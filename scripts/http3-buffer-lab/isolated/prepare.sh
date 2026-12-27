#!/bin/sh
# Prepare local, offline VM inputs. Both source artifacts must already exist.
set -eu
umask 077
: "${scratch:?new private directory}" "${iso:?local Alpine Lima ISO}"
case "$scratch" in /*) ;; *) exit 2 ;; esac
here=$(dirname "$0")
mkdir "$scratch/source" "$scratch/boot"
bsdtar -xOf "$iso" boot/vmlinuz-virt > "$scratch/kernel"
bsdtar -xOf "$iso" boot/modloop-virt > "$scratch/source/modloop"
bsdtar -xOf "$iso" boot/initramfs-virt > "$scratch/initrd"
swiftc -swift-version 5 -framework Virtualization "$here/guest.swift" -o "$scratch/runner"
codesign --force -s - --entitlements "$here/virtualization.plist" "$scratch/runner"
codesign --verify "$scratch/runner"
image=sha256:4da625807bec5fe28978962a107789ed36ae17e6f5baf65171a361c227f35dff
container=$(docker create --network none --read-only --pull=never "$image" /bin/false)
trap 'docker rm "$container" >/dev/null' EXIT
docker export -o "$scratch/source/root.tar" "$container"
shasum -a 256 "$scratch/source/root.tar"
