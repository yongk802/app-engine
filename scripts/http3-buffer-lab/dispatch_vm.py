"""Independent timer and scheduler accounting in the private verifier."""
import asyncio
import contextlib
import json
import os
import threading
import time
from pathlib import Path

STEP = 20_000_000
CLOCK_ROUNDS = 6
DEDICATED = ("private", "private-control")
PLACEMENTS = ("shared", "split", "wire", "paired", *DEDICATED)


def masks(profile, available, *, isolate_client=False):
    if isolate_client:
        if available != set(range(5)) or profile != "private":
            raise ValueError("expected the private five-CPU diagnostic")
        return {3}, {0}
    if available != set(range(4)) or profile not in PLACEMENTS:
        raise ValueError("expected the four-CPU deployment VM and a scheduling profile")
    if profile in DEDICATED:
        return {3}, {0}
    return ({3}, {0, 1, 2}) if profile == "split" else (available, available)


async def client_ready(child, executable):
    """Wait for taskset to exec the intended binary before sending any input."""
    link = Path(f"/proc/{child.pid}/exe")
    deadline = time.monotonic() + 2
    while child.returncode is None and time.monotonic() < deadline:
        if await asyncio.to_thread(link.samefile, executable):
            masks = cpu_masks({"client": child.pid})["client"]
            if set(masks) != {1 << 4}:
                raise RuntimeError("unexpected client CPU affinity")
            return masks
        await asyncio.sleep(0.001)
    raise RuntimeError("client never reached isolated startup")


def next_tick(target, now, step):
    return target + (max(0, now - target) // step + 1) * step


def handshake(folder, stage):
    """Bound guest minus host monotonic offset by bracketing one file exchange."""
    rows = []
    for index in range(CLOCK_ROUNDS):
        path = folder / f"clock-{stage}-{index}"
        reply = path.with_suffix(".reply")
        start = time.monotonic_ns()
        path.touch(exist_ok=False)
        while not reply.is_file():
            if time.monotonic_ns() - start > 15_000_000_000:
                raise TimeoutError("start the isolated trial through dispatch_host.py")
            time.sleep(0.001)
        host = int(reply.read_text())
        stop = time.monotonic_ns()
        rows.append([start, host, stop])
        path.unlink()
        reply.unlink()
    return rows


def begin_changes(args, root, report):
    import queue_changes as changes

    if args.dispatch != "private":
        raise ValueError("expected isolated private dispatch")
    args.change_table = changes.Table(root, create=True, fast=getattr(args, "queue_fast", False))
    report["queue_changes"] = {"version": 1, "size": changes.SIZE, "gauges": list(changes.NAMES),
                               "fast": args.change_table.fast}


def end_changes(args, report, *, complete):
    import queue_changes as changes

    receipt = report["queue_changes"]
    table, args.change_table = args.change_table, None
    try:
        events = args.dispatch_root / "queue-kernel.jsonl"
        probe = args.dispatch_root / "queue-probe.json"
        if events.is_file():
            events.replace(args.out / events.name)
        if probe.is_file():
            receipt["probe"] = json.loads(probe.read_text())
        if complete and ("probe" not in receipt or not (args.out / events.name).is_file()):
            raise RuntimeError("missing kernel checks")
        image = table.capture()
        if image is not None:
            receipt["final"] = changes.describe(image)
        elif complete:
            raise RuntimeError("queue still publishing at teardown")
    finally:
        table.close()


def prepare(args, root, report):
    if ({p.name for p in Path("/sys/class/net").iterdir()} != {"lo"}
            or not Path("/results").is_dir() or not args.joint or not args.backpressure):
        raise RuntimeError("scheduling experiment requires the isolated lab and joint observer")
    isolated = getattr(args, "isolate_client", False)
    engine, rest = masks(args.dispatch, os.sched_getaffinity(0), isolate_client=isolated)
    if args.dispatch in DEDICATED:
        if "rdinit=/lab-init" not in Path("/proc/cmdline").read_text().split():
            raise RuntimeError("dedicated profile requires the single-use guest")
        args.heartbeat = int(os.environ["LAB_HEARTBEAT"])
    args.dispatch_root = root / "dispatch"
    args.dispatch_root.mkdir(mode=0o700)
    if getattr(args, "queue_changes", False):
        begin_changes(args, root, report)
    args.engine_mask = engine
    os.sched_setaffinity(0, rest)
    report["dispatch"] = {
        "placement": args.dispatch, "engine": sorted(engine), "other": sorted(rest),
        "timing_header": args.dispatch != "wire", "period_ns": STEP,
        "clock_start": handshake(Path("/results"), "start"),
        **({"edge": [1], "app": [2]} if args.dispatch in DEDICATED else {}),
    }
    if isolated:
        if "lab_client_cpu=4" not in Path("/proc/cmdline").read_text().split():
            raise RuntimeError("missing isolated diagnostic boot marker")
        args.client_start_masks = {}
        report["dispatch"].update(client=[4], client_start_masks=args.client_start_masks)


def pin_engine(threads, mask):
    for tid in threads:
        os.sched_setaffinity(tid, mask)
        if os.sched_getaffinity(tid) != mask:
            raise RuntimeError("lab thread placement failed")


def attach(args, pids):
    # Other actors inherit the worker mask before startup. Only move
    # threads after confirming that they belong to this lab's process tree.
    engine, = pids["engine"]
    if str(engine) not in Path(f"/proc/self/task/{os.getpid()}/children").read_text().split():
        raise RuntimeError("expected the owned lab engine child")
    pin_engine({int(p.name) for p in Path(f"/proc/{engine}/task").iterdir()}, args.engine_mask)
    if args.dispatch in DEDICATED:
        for role, cpu in (("edge", 1), ("app", 2)):
            pid, = pids[role]
            if not descendant(pid, engine):
                raise RuntimeError("expected an owned lab process")
            pin_engine({int(p.name) for p in Path(f"/proc/{pid}/task").iterdir()}, {cpu})


def descendant(pid, engine):
    while pid > 1:
        lines = Path(f"/proc/{pid}/status").read_text().splitlines()
        pid = int(next(line.split()[1] for line in lines if line.startswith("PPid:")))
        if pid == engine:
            return True
    return False


def finish(args, report):
    report["dispatch"]["clock_stop"] = handshake(Path("/results"), "stop")
    for name in ("dispatch-loop.jsonl", "dispatch-engine.jsonl", "dispatch-edge.jsonl"):
        (args.dispatch_root / name).replace(args.out / name)
    if args.dispatch in DEDICATED:
        save_private(args, report, complete=True)


def save_private(args, report, *, complete=False):
    if getattr(args, "change_table", None):
        end_changes(args, report, complete=complete)
    if args.dispatch in DEDICATED:
        for name in ("app-cancel.json", "edge-cancel.json"):
            path = args.dispatch_root / name
            if path.exists():
                path.replace(args.out / name)
            elif complete:
                raise RuntimeError("missing independent cancellation record")
        counts = report["tcp_nodelay"] = {}
        for role in ("app", "engine", "edge"):
            path = args.dispatch_root / f"{role}-tcp.json"
            if path.exists():
                counts[role] = json.loads(path.read_text())
        if complete and len(counts) != 3:
            raise RuntimeError("missing private TCP receipt")


def read_pair(path):
    fields = path.read_bytes().split()
    return int(fields[0]), int(fields[1])


def cpu_masks(processes):
    # No identifiers leave the container. A thread may disappear while
    # reading its mask. Keep the number of observed threads in each role.
    result = {}
    for name, pid in processes.items():
        group = []
        for thread in Path(f"/proc/{pid}/task").iterdir():
            with contextlib.suppress(ProcessLookupError):
                group.append(sum(1 << core for core in os.sched_getaffinity(int(thread.name))))
        result[name] = sorted(group)
    return result


class Monitor:
    def __init__(self, args, pids, client):
        self.destination = args.out
        self.actors = {name: pids[name][0] for name in ("engine", "app", "edge")}
        self.actors.update(client=client, sampler=os.getpid())
        self.extra = {}
        if args.dispatch in DEDICATED:
            self.extra = {"heartbeat": args.heartbeat, **{f"nginx{i}": pid for i, pid in enumerate(pids["nginx"])}}
        self.done = threading.Event()
        self.failure = None
        self.thread = threading.Thread(target=self.observe, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def close(self):
        self.done.set()
        self.thread.join(timeout=2)
        if self.failure or self.thread.is_alive():
            raise RuntimeError("scheduling observer did not drain") from self.failure

    def observe(self):
        try:
            with (self.destination / "dispatch-vm.jsonl").open("x") as output:
                self.measure(output)
        except (OSError, ValueError, RuntimeError) as exc:
            self.failure = exc

    def measure(self, output):
        engine, app = [Path(f"/proc/{self.actors[k]}/schedstat") for k in ("engine", "app")]
        due = audit = time.monotonic_ns()
        while not self.done.wait(max(0, due - time.monotonic_ns()) / 1e9):
            now = time.monotonic_ns()
            observed = [now, max(0, now - due), *read_pair(engine), *read_pair(app)]
            if now >= audit:
                try:
                    placement = cpu_masks(self.actors)
                    if self.extra:
                        more = cpu_masks(self.extra)
                        placement["heartbeat"] = more.pop("heartbeat")
                        placement["nginx"] = [v for group in more.values() for v in group]
                    observed.append(placement)
                except FileNotFoundError:
                    if Path(f"/proc/{self.actors['client']}").exists():
                        raise
                    return
                audit = next_tick(audit, now, 1_000_000_000)
            output.write(json.dumps(observed, separators=(",", ":")) + "\n")
            due = next_tick(due, now, STEP)


def activity(pid):
    """Classify waits in the two pressure probes without recording task names."""
    path = Path(f"/proc/{pid}")
    state = (path / "stat").read_text().rsplit(")", 1)[1].split()[0]
    where = (path / "wchan").read_text().strip()
    kind = next((part for part in ("ep_poll", "epoll", "pipe_write", "futex", "filemap", "folio", "sock", "poll")
                 if part in where), "unknown")
    return [state, kind, *read_pair(path / "schedstat")]
