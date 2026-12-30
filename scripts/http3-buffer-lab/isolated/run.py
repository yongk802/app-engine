"""Start one fresh, networkless Apple Silicon VM with no external runtime access."""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import private_vm as vm

sys.path.insert(0, str(vm.HERE.parent))
import dispatch_host
import queue_build

IMAGE = "sha256:4da625807bec5fe28978962a107789ed36ae17e6f5baf65171a361c227f35dff"
SOURCES = ("scripts", "app_engine", "knowledge", "engine.py", "app.schema.json", "model-registry.json",
           "pyproject.toml", "launcher.html", "requirements.txt")


def capture(*args):
    return subprocess.check_output(args, text=True).strip()


def inputs(trial, group, root, flags, pause, pins):
    if capture("git", "status", "--porcelain"):
        raise ValueError("use a clean standalone worktree")
    revision = capture("git", "rev-parse", "HEAD")
    tools = trial / "tools"
    tools.mkdir()
    for name in ("edge", "resource-client"):
        vm.link_input(group / "tools" / name, tools / name)
    if "--mcp-queues" in flags:
        import mcp_gateway

        vm.link_input(group / "tools" / mcp_gateway.MODULE, tools / mcp_gateway.MODULE)
        mcp_gateway.verify_module(tools / mcp_gateway.MODULE)
    stamps, compiler = queue_build.inspect_pair(tools, revision, pins=pins)
    queue_build.write_receipt(root / queue_build.PENDING, stamps)
    subprocess.run(["git", "archive", "--format=tar", "-o", trial / "repo.tar", revision, *SOURCES], check=True)
    host = os.environ["lab_host"]
    if not re.fullmatch("[a-zA-Z0-9.-]{1,253}", host):
        raise ValueError("expected a lab hostname")
    env = {"LAB_HOST_HARDWARE": capture("sysctl", "-n", "machdep.cpu.brand_string"),
           "LAB_IMAGE": IMAGE, "LAB_GO_VERSION": compiler, "LAB_REVISION": revision}
    (trial / "hosts").write_text(f"127.0.0.1 localhost {host} mcp.deployment.test\n")
    (trial / "settings.json").write_text(json.dumps({"host": host, "env": env, "flags": flags, "pause": pause}))
    certs = Path(os.environ["certs"])
    (trial / "lab-cert").mkdir()
    for name in ("fullchain.pem", "privkey.pem"):
        vm.link_input(certs / name, trial / "lab-cert" / name, secret=name == "privkey.pem")
    return revision, compiler


def cpu_count(flags):
    return 5 if "--isolate-client" in flags else 4


def boot(scratch, trial, root, timeout, flags):
    args = [scratch / "runner", scratch / "boot", scratch / "source", trial, root]
    if cpu_count(flags) == 5:
        args.append("--isolate-client")
    with subprocess.Popen(args) as child:
        watchdog = threading.Timer(timeout, child.kill)
        watchdog.start()
        try:
            dispatch_host.observe(child, root)
        finally:
            watchdog.cancel()
            if child.poll() is None:
                child.kill()
    if json.loads((root / "guest.json").read_text()) != {"status": 0}:
        raise RuntimeError("guest rejected the trial")


def guest_flags(args):
    times = ("2", "20", "0.5") if args.smoke else ("300", "1800", "5")
    if getattr(args, "upload_study", None) and not args.smoke:
        times = ("300", "1200", "5")
    flags = ["--dispatch", args.mode, "--warmup", times[0], "--measure", times[1], "--sample", times[2]]
    for name in ("queue_changes", "queue_survey", "queue_periodic", "queue_fast", "mcp_discovery",
                 "mcp_queues", "mcp_padded", "direct_scan"):
        if getattr(args, name, False):
            flags.append("--" + name.replace("_", "-"))
    if args.cancel_repetitions:
        flags.extend(("--cancel-repetitions", str(args.cancel_repetitions)))
    if getattr(args, "upload_study", None):
        flags.append("--upload-study")
    if getattr(args, "isolate_client", False):
        flags.append("--isolate-client")
    if variant := getattr(args, "instrument_cost", None):
        flags.extend(("--instrument-cost", variant))
    return flags


def options(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("group", type=Path)
    parser.add_argument("name")
    parser.add_argument("mode", choices=("private", "private-control"))
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--cancel-repetitions", type=int, default=0)
    parser.add_argument("--pause", choices=("before", "after"), help="intentional failed H2 control only")
    parser.add_argument("--direct-scan", action="store_true", help="separate enabled kernel timing diagnostic only")
    parser.add_argument("--queue-periodic", action="store_true", help="fixed-rate paired full-kernel measurements")
    parser.add_argument("--queue-fast", action="store_true", help="optimized private queue publications")
    parser.add_argument("--mcp-discovery", action="store_true", help="concurrent authenticated discovery")
    parser.add_argument("--mcp-queues", action="store_true", help="record gateway and engine queue callbacks")
    parser.add_argument("--mcp-padded", action="store_true", help="pad every fourth discovery to 144 KiB")
    parser.add_argument("--queue-survey", action="store_true", help="additional full kernel diagnostic")
    parser.add_argument("--queue-changes", action="store_true", help="private guest queue mutation study")
    profile = parser.add_mutually_exclusive_group()
    profile.add_argument("--p04", action="store_true", help="qualify the fixed reader with concurrent ss control")
    profile.add_argument("--p04-control", action="store_true", help="ss control only, cannot qualify P04")
    profile.add_argument("--upload-study", choices=("control", "fixed"),
                         help="separate 300+1200 second upload comparison, cannot qualify P04")
    parser.add_argument("--isolate-client", action="store_true",
                        help="give only the upload diagnostic generator a separate fifth vCPU")
    parser.add_argument("--instrument-cost", choices=("control", "stream", "tls", "both"),
                        help="separate observer diagnostic, excluded from the upload study and P04")
    args = parser.parse_args(argv)
    if args.instrument_cost and not args.isolate_client:
        parser.error("observer comparisons require the isolated upload workload")
    if args.isolate_client and not args.upload_study:
        parser.error("client isolation is exclusive to --upload-study")
    if args.p04 or args.p04_control or args.upload_study:
        if args.queue_periodic or args.queue_fast or args.queue_changes or args.queue_survey:
            parser.error("a named profile owns its queue settings")
        if args.upload_study and ((args.smoke and not args.isolate_client) or args.mcp_discovery):
            parser.error("upload comparisons require the fixed diagnostic schedule without MCP")
        if args.mcp_queues:
            parser.error("synchronous gateway observations need a separate diagnostic profile")
        args.queue_fast = args.queue_changes = True
        args.queue_periodic = args.p04 or args.upload_study == "fixed"
    if (args.mcp_queues or args.mcp_padded) and not args.mcp_discovery:
        parser.error("gateway trials require --mcp-discovery")
    if args.queue_survey and args.queue_periodic:
        parser.error("choose only one independent kernel reader")
    if args.mcp_discovery and not (args.queue_periodic and args.queue_fast):
        parser.error("MCP discovery requires optimized periodic tracking")
    if (args.queue_survey or args.queue_periodic or args.queue_fast) and not args.queue_changes:
        parser.error("the measurement options require the private queue observer")
    if args.queue_changes and (args.direct_scan or args.cancel_repetitions or args.pause or args.mode != "private"):
        parser.error("queue changes require a dedicated enabled guest")
    if args.direct_scan and (args.cancel_repetitions or args.pause or args.mode != "private"):
        parser.error("direct scans require the dedicated enabled guest in a separate test")
    if args.pause and (not args.smoke or args.cancel_repetitions or args.mode != "private-control"):
        parser.error("use private-control --smoke for a separate intentional H2 failure")
    if args.cancel_repetitions and (not args.smoke or not 1 <= args.cancel_repetitions <= 64):
        parser.error("extra paired cancellations are available only for short diagnostics")
    return args


def main():
    args = options()
    pins = queue_build.required_pins()
    group = args.group.resolve(strict=True)
    scratch = group.parent
    source = scratch / "source"
    if (sys.platform != "darwin" or scratch.stat().st_mode & 0o077 or scratch.stat().st_uid != os.getuid()
            or set(source.iterdir()) != {source / "root.tar", source / "modloop"}
            or any(path.is_symlink() for path in source.iterdir())):
        raise ValueError("expected private Apple Silicon scratch and exported Debian root only")
    root = vm.destination(group, args.name)
    os.umask(0o077)
    vm.prepare(scratch)
    root.mkdir()
    flags = guest_flags(args)
    with (source / "root.tar").open("rb") as image:
        receipt = {"kernel": vm.KERNEL, "initrd": vm.INITRD, "modules": vm.MODULES,
                   "root": hashlib.file_digest(image, "sha256").hexdigest(),
                   "profile": args.mode, "vcpus": cpu_count(flags), "memory_gib": 6, "network_devices": 0}
    if args.instrument_cost:
        receipt["instrument_cost"] = {"variant": args.instrument_cost, "reader": args.upload_study}
    (root / "isolation.json").write_text(json.dumps(receipt) + "\n")
    with tempfile.TemporaryDirectory(dir=scratch, prefix="input-") as path:
        trial = Path(path)
        revision, compiler = inputs(trial, group, root, flags, args.pause, pins)
        instrument = (args.instrument_cost, args.upload_study) if args.instrument_cost else None
        queue_build.verify_files(group / "tools", pins)
        success = False
        try:
            boot(scratch, trial, root, 200 + 8 * args.cancel_repetitions if args.smoke else 2400, flags)
            success = True
        finally:
            # Either name of a hard-linked input can be replaced independently.
            queue_build.verify_files(group / "tools", pins)
            queue_build.recheck(root, trial / "tools", revision, compiler, pins,
                                success=success, instrument=instrument)


if __name__ == "__main__":
    main()
