#!/bin/sh
# PID 1 of the single-use, offline Linux guest only. Never configure the host.
set -eu
[ "$$" = 1 ] && [ "$0" = /lab-init ] || exit 2
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
/bin/busybox --install -s
fail() {
    echo "private VM aborted during $phase"
    poweroff -f
}
phase=boot
trap fail EXIT
mount -t devtmpfs devtmpfs /dev
mount -t proc proc /proc
mount -t sysfs sysfs /sys
grep -qw 'rdinit=/lab-init' /proc/cmdline
[ "$(ls /sys/class/net)" = lo ]
cpus=0-3
if grep -qw 'lab_client_cpu=4' /proc/cmdline; then cpus=0-4; fi
[ "$(cat /sys/devices/system/cpu/online)" = "$cpus" ]
ip link set dev lo up
hostname isolated-app-engine
modprobe virtiofs
mkdir -p /source /trial /results /newroot
mount -t virtiofs -o ro source /source
mount -t virtiofs -o ro trial /trial
mount -t virtiofs results /results

phase=diagnostics
modprobe loop
modprobe squashfs
mkdir -p /extensions
cp /source/modloop /modloop
mount -t squashfs -o ro,loop /modloop /extensions
for module in inet_diag tcp_diag udp_diag; do
    insmod "/extensions/modules/$(uname -r)/kernel/net/ipv4/$module.ko"
done
umount /extensions
phase=limits
echo 4194304 > /proc/sys/net/core/rmem_max
echo 4194304 > /proc/sys/net/core/wmem_max
echo '4096 131072 33554432' > /proc/sys/net/ipv4/tcp_rmem
echo '4096 16384 4194304' > /proc/sys/net/ipv4/tcp_wmem
mount -t cgroup2 none /sys/fs/cgroup
cd /sys/fs/cgroup
echo '+memory +io +cpu +cpuset' > cgroup.subtree_control
mkdir lab
echo $$ > lab/cgroup.procs
cd /

phase=image
mount -t tmpfs -o size=3g,nosuid tmpfs /newroot
tar -xf /source/root.tar -C /newroot
cd /newroot
mkdir -p proc dev sys tmp var/lib/nginx var/log/nginx repo results lab-cert tools
mount -o bind /proc proc
mount -o bind /sys sys
mount -o bind /sys/fs/cgroup/lab sys/fs/cgroup
mount -o bind /dev dev
mount -t tmpfs -o size=512m,nosuid,nodev,mode=1777 tmpfs tmp
for path in var/lib/nginx var/log/nginx; do
    mount -t tmpfs -o size=16m,nosuid,nodev tmpfs "$path"
done
mount -o bind /results results

phase=trial
if [ ! -f /trial/repo.tar ]; then
    chroot . /bin/sh -ec '
      uname -r
      date -u
      cat /sys/devices/system/cpu/online /sys/fs/cgroup/cpu.max /sys/fs/cgroup/memory.max /proc/self/schedstat
      ls /sys/class/net
      if test -f /proc/sys/kernel/sched_schedstats; then cat /proc/sys/kernel/sched_schedstats; fi
      /opt/hybrid-python/bin/python -c "import time; sum(range(500000)); time.sleep(.01); print(open(\"/proc/self/schedstat\").read())"
      cat /proc/sys/net/core/rmem_default /proc/sys/net/core/wmem_default
      ss -V
      nginx -v
      /opt/hybrid-python/bin/python -c "import ssl, httpx, uvicorn; print(ssl.OPENSSL_VERSION)"
      echo ready > /results/probe
    '
else
    tar -xf /trial/repo.tar -C repo
    mount -o bind /trial/tools tools
    mount -o bind /trial/lab-cert lab-cert
    cp /trial/settings.json settings.json
    cp /trial/hosts etc/hosts
    cd /
    mount -o remount,ro,nosuid /newroot
    phase=workload
    chroot /newroot /usr/bin/setpriv --no-new-privs \
        --bounding-set=-all,+net_bind_service,+setuid,+setgid,+chown,+dac_override,+fowner,+kill \
        /opt/hybrid-python/bin/python -B /repo/scripts/http3-buffer-lab/isolated/workload.py
fi
sync
trap - EXIT
poweroff -f
