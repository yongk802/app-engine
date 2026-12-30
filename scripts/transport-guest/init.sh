#!/bin/sh
# Used as rdinit only. Both disks are read-only. All writes go to guest memory.
set -eu
[ "$$" = 1 ] && [ "$0" = /lab-init ] || exit 2
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
/bin/busybox --install -s
fail() {
    echo "AE_GUEST_STAGE $phase"
    poweroff -f
}
phase=init
trap fail EXIT
printf '\nAE_GUEST_STAGE %s\n' "$phase"
mount -t devtmpfs devtmpfs /dev
mount -t proc proc /proc
mount -t sysfs sysfs /sys
grep -qw rdinit=/lab-init /proc/cmdline
grep -Eq '(^| )ae_disposable=(inventory|permissions|separation|switch)( |$)' /proc/cmdline
[ "$(ls /sys/class/net)" = lo ]
ip link set dev lo up
hostname app-engine-guest
phase=disks
echo "AE_GUEST_STAGE $phase"
modprobe virtio_blk
for disk in vda vdb; do
    tick=0
    until [ -b "/dev/$disk" ]; do
        tick=$((tick+1))
        [ "$tick" -lt 80 ]
        sleep 0.1
    done
    [ "$(cat "/sys/class/block/$disk/ro")" = 1 ]
done
phase=image
echo "AE_GUEST_STAGE $phase"
mkdir -p /newroot
mount -t tmpfs -o size=4g,mode=0755 tmpfs /newroot
tar -xf /dev/vda -C /newroot
phase=payload
echo "AE_GUEST_STAGE $phase"
mkdir /newroot/opt/ae-v3
tar -xf /dev/vdb -C /newroot/opt/ae-v3
cd /newroot
# The guest boots the userspace of a clean exported Debian container.
rm -f .dockerenv
mkdir -p proc dev sys run tmp etc/systemd/system
: > etc/machine-id
chmod 1777 tmp
chmod 0755 . opt opt/ae-v3
find opt/ae-v3 -type d -exec chmod 0755 '{}' +
find opt/ae-v3 -type f -exec chmod 0644 '{}' +
ln -s /opt/hybrid-python opt/ae-v3/.venv
[ -x usr/lib/systemd/systemd ]
[ ! -e etc/systemd/system/ae-qualification.service ]
cat > etc/systemd/system/ae-qualification.service <<'UNIT'
[Unit]
Description=One disposable App Engine qualification probe
After=basic.target
Wants=basic.target
SuccessAction=poweroff-force
FailureAction=poweroff-force
[Service]
Type=oneshot
TimeoutStartSec=170
ExecStart=/bin/bash /opt/ae-v3/scripts/transport-guest/service.sh
StandardOutput=null
StandardError=null
UNIT
if grep -qw ae_disposable=switch /proc/cmdline; then
    # Only the switch service sees this empty, executable, memory-backed /tmp.
    echo 'TemporaryFileSystem=/tmp:rw,exec,nosuid,nodev,size=2048m,mode=0700,uid=65534,gid=65534' >> etc/systemd/system/ae-qualification.service
fi
phase=systemd
echo "AE_GUEST_STAGE $phase"
mount -o move /sys sys
mount -o move /proc proc
mount -o move /dev dev
exec switch_root /newroot /usr/lib/systemd/systemd
