"""Configure only the disposable guest's prebuilt, loadable nginx observer."""
import hashlib
import os
import stat
from pathlib import Path

MODULE = "ngx_http_p04_module.so"
MODULE_SHA256 = "1256353fbd6d99792fbf303a735c3a5deb63b5513b20dd21d6160ff74f76f2bf"
GATEWAY = "mcp-nginx.jsonl"
ENGINE = "mcp-engine.jsonl"


def verify_module(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or not 0 < info.st_size < 1 << 20
            or hashlib.sha256(path.read_bytes()).hexdigest() != MODULE_SHA256):
        raise ValueError("unexpected guest nginx module")
    return MODULE_SHA256


def instrument(config, interfaces, boot):
    if interfaces != {"lo"} or "rdinit=/lab-init" not in boot.split():
        raise ValueError("dedicated loopback guest required")
    if config.count("\nhttp {\n") != 1 or "load_module" in config or "p04_queues" in config:
        raise ValueError("unexpected nginx configuration")
    # nginx resolves the relative filename against its private -p prefix.
    directive = f"\nhttp {{\n    p04_queues {GATEWAY};\n"
    return f"load_module /tools/{MODULE};\n" + config.replace("\nhttp {\n", directive)


def configure(args, report, config, env):
    if not (args.dispatch == "private" and args.queue_fast and args.queue_periodic and args.mcp_discovery):
        raise ValueError("unexpected gateway profile")
    receipt = report["mcp_queue_profile"] = {
        "version": 1, "observed": args.mcp_queues, "padded": args.mcp_padded,
    }
    if args.mcp_queues:
        text = instrument(config.read_text(), set(os.listdir("/sys/class/net")), Path("/proc/cmdline").read_text())
        receipt["module_sha256"] = verify_module(Path("/tools") / MODULE)
        env["LAB_MCP_QUEUES"] = "1"
        config.write_text(text)


def collect(root, out):
    for source in (root / GATEWAY, root / "dispatch" / ENGINE):
        info = source.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or not 0 < info.st_size <= 64 * 1024**2 or (out / source.name).exists()):
            raise ValueError("missing or invalid queue capture")
        source.replace(out / source.name)
