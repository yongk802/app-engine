"""Prepare the pinned local kernel for a single-use offline measurement VM."""
import gzip
import hashlib
import os
import re
import stat
import struct
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODULES = "66a1dd17098320aba89ede367b28cc053672876eb8297cb541847bae37ce4115"
KERNEL = "cd05fed9e617b5df93dc62ece9b78c422fd94e9b432a2f7c092714b139d5eef4"
INITRD = "a455c5759f95a0582aab90fffb8cf9be1e3e21036d740b53b76d93b1503ee0cd"


def image_from_kernel(blob):
    if len(blob) < 32 or blob[:8] != b"MZ\0\0zimg" or blob[24:28] != b"gzip":
        raise ValueError("expected the arm64 EFI gzip payload")
    start, length = struct.unpack_from("<II", blob, 8)
    if start < 32 or start + length > len(blob):
        raise ValueError("truncated kernel")
    data = gzip.decompress(blob[start:start+length])
    if data[56:60] != b"ARMd":
        raise ValueError("unexpected architecture")
    return data


def entrypoint(init):
    """Append a plain newc archive with just rdinit, leaving /init intact."""
    if not init.startswith(b"#!/bin/sh\n"):
        raise ValueError("unexpected bootstrap")
    buf = bytearray()
    for name, payload, mode in ((b"lab-init\0", init, 0o100755), (b"TRAILER!!!\0", b"", 0)):
        fields = (1, mode, 0, 0, 1, 0, len(payload), 0, 0, 0, 0, len(name), 0)
        buf.extend(b"070701" + b"".join(f"{n:08x}".encode() for n in fields) + name)
        buf.extend(bytes(-len(buf) % 4))
        buf.extend(payload)
        buf.extend(bytes(-len(buf) % 4))
    return bytes(buf) + bytes(-len(buf) % 512)


def prepare(scratch):
    boot = scratch / "boot"
    boot.mkdir(exist_ok=True)
    if hashlib.sha256((scratch / "source/modloop").read_bytes()).hexdigest() != MODULES:
        raise ValueError("unexpected diagnostics modules")
    kernel, init = ((scratch / name).read_bytes() for name in ("kernel", "initrd"))
    if hashlib.sha256(kernel).hexdigest() != KERNEL or hashlib.sha256(init).hexdigest() != INITRD:
        raise ValueError("unexpected boot artifacts")
    (boot / "Image").write_bytes(image_from_kernel(kernel))
    extra = entrypoint((HERE / "guest-init.sh").read_bytes())
    (boot / "initrd").write_bytes(init + bytes(-len(init) % 4) + extra)


def link_input(source, target, *, secret=False):
    info = source.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or (secret and info.st_mode & 0o077)):
        raise ValueError("expected an owned regular file and an owner-only key")
    os.link(source, target, follow_symlinks=False)
    if not os.path.samestat(info, target.lstat()):
        raise ValueError("input changed during setup")


def destination(group, name):
    path = group / name
    if not re.fullmatch("[a-z][a-z0-9-]{0,60}", name) or path.exists() or path.is_symlink():
        raise ValueError("expected a new named trial")
    return path
