"""Configure only the disposable guest's prebuilt, loadable nginx observer."""
import hashlib
import logging
import os
import stat
from pathlib import Path

MODULE = "ngx_http_p04_module.so"
MODULE_SHA256 = "1256353fbd6d99792fbf303a735c3a5deb63b5513b20dd21d6160ff74f76f2bf"
GATEWAY = "mcp-nginx.jsonl"
ENGINE = "mcp-engine.jsonl"
SPOOL = Path("/var/lib/nginx/p04-body")


def verify_module(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or not 0 < info.st_size < 1 << 20
            or hashlib.sha256(path.read_bytes()).hexdigest() != MODULE_SHA256):
        raise ValueError("unexpected guest nginx module")
    return MODULE_SHA256


def guest(interfaces, boot):
    if interfaces != {"lo"} or "rdinit=/lab-init" not in boot.split():
        raise ValueError("dedicated loopback guest required")


def body_path(config, root, interfaces, boot):
    guest(interfaces, boot)
    old = f"client_body_temp_path {root}/body;"
    if config.count("client_body_temp_path ") != 1 or old not in config:
        raise ValueError("unexpected request body path")
    return config.replace(old, f"client_body_temp_path {SPOOL};")


def instrument(config, interfaces, boot):
    guest(interfaces, boot)
    if config.count("\nhttp {\n") != 1 or "load_module" in config or "p04_queues" in config:
        raise ValueError("unexpected nginx configuration")
    # nginx resolves the relative filename against its private -p prefix.
    directive = f"\nhttp {{\n    p04_queues {GATEWAY};\n"
    return f"load_module /tools/{MODULE};\n" + config.replace("\nhttp {\n", directive)


def configure(args, report, config, env):
    if not (args.dispatch == "private" and args.queue_fast and args.queue_periodic and args.mcp_discovery):
        raise ValueError("unexpected gateway profile")
    receipt = report["mcp_queue_profile"] = {
        "version": 2, "observed": args.mcp_queues, "padded": args.mcp_padded,
    }
    interfaces, boot = set(os.listdir("/sys/class/net")), Path("/proc/cmdline").read_text()
    text = config.read_text()
    if args.mcp_padded:
        text = body_path(text, config.parent, interfaces, boot)
        if (not SPOOL.parent.is_mount() or SPOOL.exists() or SPOOL.is_symlink()
                or stat.S_IMODE(config.parent.stat().st_mode) != 0o700):
            raise ValueError("expected isolated worker storage and private lab root")
    if args.mcp_queues:
        text = instrument(text, interfaces, boot)
        receipt["module_sha256"] = verify_module(Path("/tools") / MODULE)
        env["LAB_MCP_QUEUES"] = "1"
    if args.mcp_queues or args.mcp_padded:
        config.write_text(text)


def spool_state(root):
    info = SPOOL.lstat()
    return {"directory": stat.S_ISDIR(info.st_mode), "private": stat.S_IMODE(info.st_mode) == 0o700,
            "unprivileged": info.st_uid != 0, "empty": not any(SPOOL.iterdir()),
            "root_private": stat.S_IMODE(root.stat().st_mode) == 0o700}


def collect(root, out, *, complete=True):
    for source in (root / GATEWAY, root / "dispatch" / ENGINE):
        try:
            info = source.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or not 0 < info.st_size <= 64 * 1024**2 or (out / source.name).exists()):
                raise ValueError("invalid queue capture")
            source.replace(out / source.name)
        except (OSError, ValueError) as exc:
            if complete:
                raise ValueError("missing or invalid queue capture") from exc
            logging.getLogger(__name__).warning("Incomplete guest capture (%s)", type(exc).__name__)
