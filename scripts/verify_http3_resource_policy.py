#!/usr/bin/env python3
"""Run the sustained resource workload and bounded identity checks in a networkless lab."""

import argparse
import asyncio
import hashlib
import json
import os
import platform
import secrets
import shlex
import socket
import ssl
import sys
import time
from contextlib import AsyncExitStack, ExitStack
from itertools import chain
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from urllib.parse import urlsplit

import benchmark_managed_transport as managed
import http3_execution_capacity as execution_capacity
import http3_socket_memory
import httpx
import verify_http3_deployment_tls as deployment
from summarize_http3_resource_policy import CAPACITY_MODES, capacity, read_jsonl


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def digest(file):
    value = hashlib.sha256()
    with Path(file).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


async def wait_ready(host, engine, nginx):
    deadline = time.monotonic() + 90
    async with httpx.AsyncClient(
        verify=deployment.tls_context(deployment.DEBIAN_CA_BUNDLE),
        trust_env=False,
        timeout=1,
    ) as client:
        while (
            time.monotonic() < deadline
            and engine.poll() is None
            and nginx.poll() is None
        ):
            try:
                reply = await client.get(f"https://{host}/api/engine")
                if reply.status_code == 200 and reply.json()["name"] == "app-engine":
                    return
            except httpx.TransportError:
                pass
            await asyncio.sleep(0.2)
    raise RuntimeError("strict App Engine and Nginx did not both reach readiness")


def isolated(host):
    if {path.name for path in Path("/sys/class/net").iterdir()} != {"lo"}:
        raise ValueError("run in a network namespace whose only interface is lo")
    answers = {entry[4][0] for entry in socket.getaddrinfo(host, 443)}
    if answers != {"127.0.0.1"}:
        raise ValueError("the lab hostname must resolve only to IPv4 loopback")


def children(pid):
    return [
        int(item)
        for item in Path(f"/proc/{pid}/task/{pid}/children").read_text().split()
    ]


def children_running_binary(pid, executable):
    return [
        child
        for child in children(pid)
        if Path(f"/proc/{child}/exe").resolve() == executable
    ]


def processes_remaining(pids):
    return sum(Path(f"/proc/{pid}").exists() for pid in pids)


def tcp_queues():
    queues = {}
    for table in ("tcp", "tcp6"):
        for line in Path("/proc/net", table).read_text().splitlines()[1:]:
            fields = line.split()
            if fields[9] != "0":
                tx, rx = fields[4].split(":")
                queues[fields[9]] = (int(tx, 16), int(rx, 16))
    return queues


def process_sample(pid, queues):
    base = Path(f"/proc/{pid}")
    stat = (base / "stat").read_text().rsplit(")", 1)[1].split()
    descriptors = list((base / "fd").iterdir())
    sockets = 0
    socket_inodes = set()
    for descriptor in descriptors:
        try:
            target = os.readlink(descriptor)
            if target.startswith("socket:["):
                sockets += 1
                socket_inodes.add(target[8:-1])
        except FileNotFoundError:
            pass  # The process closed this descriptor while it was sampled.
        except PermissionError:
            sockets = None  # The unprivileged Nginx worker's symlinks are protected.
            break
    visible_queues = [queues[inode] for inode in socket_inodes if inode in queues]
    return {
        "tcp_tx_queue_bytes": sum(tx for tx, _ in visible_queues)
        if sockets is not None
        else None,
        "tcp_rx_queue_bytes": sum(rx for _, rx in visible_queues)
        if sockets is not None
        else None,
        "cpu_ticks": int(stat[11]) + int(stat[12]),
        "threads": int(stat[17]),
        "rss_bytes": int(stat[21]) * os.sysconf("SC_PAGE_SIZE"),
        "fds": len(descriptors),
        "socket_fds": sockets,
    }


def host_environment():
    cpuinfo = Path("/proc/cpuinfo").read_text().splitlines()
    return {
        "platform": platform.platform(),
        "cpu_model": next(
            (
                line.partition(":")[2].strip()
                for line in cpuinfo
                if line.startswith(("model name", "CPU part"))
            ),
            None,
        ),
        "logical_cpus_in_affinity": len(os.sched_getaffinity(0)),
        "python": platform.python_version(),
        "openssl": ssl.OPENSSL_VERSION,
        "nginx": deployment.command("sh", "-c", "nginx -v 2>&1"),
        "clock_ticks_per_second": os.sysconf("SC_CLK_TCK"),
        "kernel_socket_bounds": {
            name: Path("/proc/sys/net", name).read_text().strip()
            for name in (
                "core/rmem_default",
                "core/rmem_max",
                "core/wmem_default",
                "core/wmem_max",
                "ipv4/tcp_rmem",
                "ipv4/tcp_wmem",
            )
        },
        "declared_vm": {
            name: os.environ[name]
            for name in (
                "LAB_REVISION",
                "LAB_IMAGE",
                "LAB_GO_VERSION",
                "LAB_HOST_HARDWARE",
            )
        },
        "cgroup": {
            name: Path("/sys/fs/cgroup", name).read_text().strip()
            for name in ("cpu.max", "memory.max")
        },
    }


async def invite_player(owner, player, origin, harness, username):
    created = await owner.post(
        "/admin/players",
        json={"username": username, "apps": [managed.APP]},
        headers=harness.admin_headers,
    )
    invite = urlsplit(
        managed.checked(created, 201, "create disposable player").json()["invite"]
    )
    expected = urlsplit(origin)
    managed.require(
        (invite.scheme, invite.netloc) == (expected.scheme, expected.netloc)
        and invite.path.startswith("/join/"),
        "invalid local invitation",
    )
    password = secrets.token_urlsafe(24)
    joined = await player.post(
        invite.path, data={"password": password, "confirm": password}
    )
    managed.checked(joined, 303, "activate disposable player")


async def authorize(stack, origin, env, lanes_by_identity):
    async def client():
        return await stack.enter_async_context(
            httpx.AsyncClient(
                base_url=origin,
                verify=deployment.tls_context(deployment.DEBIAN_CA_BUNDLE),
                trust_env=False,
                timeout=10,
                headers={"Origin": origin},
            )
        )

    owner, player = await client(), await client()
    signed_in = await owner.post(
        "/admin/sign-in", data={"secret": env["APP_ENGINE_ADMIN_SECRET"]}
    )
    managed.checked(signed_in, 303, "sign in disposable owner")
    harness = managed.ManagedBenchmark(owner, 443, argparse.Namespace())
    harness.app_headers = {"Accept-Encoding": "identity"}
    approval = await harness.setup_approval()
    await invite_player(owner, player, origin, harness, "sustained-player")
    first, _ = await harness.open_session()
    second_response = await player.post(managed.OPEN, json={})
    second = managed.checked(second_response, 200, "open player session").json()
    first_pid = await harness.child_pid(first)
    player_harness = managed.ManagedBenchmark(player, 443, argparse.Namespace())
    player_harness.app_headers = harness.app_headers
    second_pid = await player_harness.child_pid(second)
    managed.require(
        first["launch_id"] == second["launch_id"] and first_pid == second_pid,
        "identities did not share the same application execution",
    )
    lanes = []
    for (name, proto), account, session in zip(
        lanes_by_identity, (owner, player), (first, second), strict=True
    ):
        token = account.cookies.get("app_engine_session")
        managed.require(bool(token), "missing signed session cookie")
        lanes.append(
            {
                "name": name,
                "protocol": proto,
                "cookie": token,
                "path": managed.session_path(session, ""),
            }
        )
    unauthorized = await player.get(managed.session_path(first, "short"))
    return {
        "harness": harness,
        "clients": (owner, player),
        "sessions": (first, second),
        "extra_leases": [],
        "pid": first_pid,
        "config": {"origin": origin, "lanes": lanes},
        "evidence": {
            "approval": approval,
            "shared_execution": True,
            "authorized_leases": 2,
            "player_using_owner_lease_status": unauthorized.status_code,
        },
    }


async def saturate_credits(args, auth, pids, report, hops):
    # Extra identities are created after the matched workload, in disposable
    # state. Credentials only pass over the same private stdin as the two lanes.
    extra = []
    origin = auth["config"]["origin"]
    async with AsyncExitStack() as stack:
        try:
            for i in range(2):
                player = await stack.enter_async_context(httpx.AsyncClient(
                    base_url=origin, headers={"Origin": origin}, trust_env=False, timeout=10,
                    verify=deployment.tls_context(deployment.DEBIAN_CA_BUNDLE),
                ))
                await invite_player(auth["clients"][0], player, origin, auth["harness"], f"capacity-{i}")
                session = managed.checked(await player.post(managed.OPEN, json={}), 200, "open capacity lease").json()
                auth["extra_leases"].append((player, session))
                managed.require(session["launch_id"] == auth["sessions"][0]["launch_id"],
                                "capacity probe changed app process")
                extra.append({"path": managed.session_path(session, ""),
                              "cookie": player.cookies.get("app_engine_session")})
            enriched = {"config": {**auth["config"], "extra": extra}}
            mode = "pressure-saturation"
            report["elapsed"][mode] = await load(args, enriched, pids, mode=mode, hops=hops)
        finally:
            releases = []
            while auth["extra_leases"]:
                player, session = auth["extra_leases"].pop()
                releases.append(await close_lease(player, session))
            report["credit_lease_release"] = releases
            managed.require(all(pair == (204, 404) for pair in releases), "capacity lease cleanup failed")


async def cancellation_series(args, auth, pids, report, hops):
    # Fresh client per probe, same signed leases and unmodified budgets.
    for attempt in range(1, getattr(args, "cancel_repetitions", 0) + 1):
        local = {**auth, "config": {**auth["config"], "Repetition": attempt}}
        for protocol in ("h2", "h3"):
            label = f"repeat-{attempt:02}-{protocol}"
            report["elapsed"][label] = await load(
                args, local, pids, mode="pressure-" + protocol, hops=hops, label=label,
            )


async def pressure_and_sustained(args, auth, pids, report, hops, *, discovery=None):
    modes = ["pressure-h2"]
    if not args.incumbent:
        modes.append("pressure-h3")
    if args.live_buffers:
        modes.append("pressure-aggregate")
    if args.backpressure:
        modes.append("pressure-duplex")
    if args.producer_queues:
        pair = ["pressure-inline", "pressure-pipe"]
        modes.extend(reversed(pair) if args.producer_queues == "pipe-first" else pair)
    modes.append("sustained")
    for mode in modes:
        async with AsyncExitStack() as phase:
            if mode == "sustained" and discovery is not None:
                import mcp_discovery

                await phase.enter_async_context(mcp_discovery.observe(discovery, args.warmup + args.measure, report))
            report["elapsed"][mode] = await load(args, auth, pids, mode=mode, hops=hops)
        if mode == "pressure-h3":
            await cancellation_series(args, auth, pids, report, hops)
    if args.saturate_credits:
        await saturate_credits(args, auth, pids, report, hops)


def save_provider_rows(lines, destination):
    prefixes = {
        "app-engine buffers ": "buffer",
        "app-engine impairment ": "impairment",
    }
    invalid = 0
    with destination.open("w") as target:
        for line in lines:
            for prefix, kind in prefixes.items():
                if line.startswith(prefix):
                    try:
                        value = json.loads(line[len(prefix):])
                    except json.JSONDecodeError:
                        invalid += 1
                        continue
                    target.write(json.dumps({"kind": kind, **value}) + "\n")
    if invalid:
        raise ValueError(f"{invalid} malformed provider records, remaining observations saved")


async def resource_row(args, elapsed, mode, pids, hops, observer):
    queues = tcp_queues()
    sample = {
        role: [process_sample(pid, queues) for pid in ids]
        for role, ids in pids.items()
    }
    row = {"elapsed_s": elapsed, "roles": sample}
    if mode in ("pressure-h2", "pressure-h3") and getattr(args, "dispatch", "") in ("private", "private-control"):
        import dispatch_vm

        row["observer_ns"] = time.monotonic_ns()
        row["activity"] = {k: dispatch_vm.activity(pids[k][0]) for k in ("engine", "app")}
    if observer is not None:
        import joint_probe

        if observer.done():
            observer.result()
        if mode == "sustained":
            row["resident"] = joint_probe.resident(pids)
    if hops is not None:
        row["sample_time_ns"] = time.time_ns()
        row["socket_memory"] = await asyncio.to_thread(
            http3_socket_memory.snapshot,
            hops,
            incumbent=args.incumbent,
            tcp_unsent=args.tcp_unsent,
        )
    return row


async def finish_observer(observer, phase, primary):
    """Keep a failed client as the primary cause when a final fence also fails."""
    def record(exc):
        from joint_probe import SampleTimeout

        phase["observer_failure"] = type(exc).__name__
        if isinstance(exc, SampleTimeout):
            phase["missing_sources"] = exc.missing

    # resource_row has already raised this task's error. A second await
    # would replace its traceback before the guest can save the source line.
    if (primary is not None and isinstance(observer, asyncio.Future) and observer.done()
            and not observer.cancelled() and observer.exception() is primary):
        record(primary)
        return
    try:
        await observer
    except Exception as exc:
        record(exc)
        if primary is None:
            raise


async def finish_load(args, mode, process, diagnostics, observer, primary):
    if process.returncode is None:
        process.kill()
        await process.wait()
    if args.live_buffers:
        args.phases[mode]["end_ns"] = time.time_ns()
        if process.returncode:
            args.phases[mode]["client_exit"] = process.returncode
        diagnostics.seek(0)
        save_provider_rows(diagnostics, args.out / f"{mode}-provider.jsonl")
    if observer is not None:
        await finish_observer(observer, args.phases[mode], primary)


def client_command(args):
    if getattr(args, "isolate_client", False):
        return ("/usr/bin/taskset", "-c", "4", args.client)
    return (args.client,)


async def load(args, auth, pids, *, mode, hops=None, label=None):
    label = label or mode
    flags = ("-incumbent",) if args.incumbent else ()
    if args.loss_every and mode in ("sustained", "pressure-h3", "pressure-aggregate", "pressure-duplex",
                                    "pressure-saturation", "pressure-inline", "pressure-pipe"):
        flags += ("-loss-every", str(args.loss_every))
    duration = args.warmup + args.measure if mode == "sustained" else 28
    started = time.monotonic()
    if args.live_buffers:
        args.phases[label] = {"start_ns": time.time_ns()}
    observer = None
    timing = getattr(args, "dispatch", None) and mode == "sustained"
    with (
        ExitStack() as monitoring,
        (args.out / f"{label}.jsonl").open("w") as events,
        (args.out / f"{label}-resources.jsonl").open("w", buffering=1) as samples,
        TemporaryFile(mode="w+t") as diagnostics,
    ):
        process = await asyncio.create_subprocess_exec(
            *client_command(args),
            "-mode",
            mode,
            "-duration",
            f"{duration}s",
            *flags,
            stdin=asyncio.subprocess.PIPE,
            stdout=events,
            stderr=diagnostics if args.live_buffers else None,
            env={**os.environ, "LAB_SCHEDULE": "1"} if timing else None,
        )
        try:
            if getattr(args, "isolate_client", False):
                import dispatch_vm

                args.client_start_masks[label] = await dispatch_vm.client_ready(process, args.client)
            if timing:
                import dispatch_vm

                monitoring.callback(dispatch_vm.Monitor(args, pids, process.pid).start().close)
            config = auth["config"]
            if args.wide_receiver and mode in ("pressure-inline", "pressure-pipe"):
                config = {**config, "WideReceiver": True}
            process.stdin.write(json.dumps(config).encode())
            await process.stdin.drain()
            process.stdin.close()
            next_progress = 60
            waiter = asyncio.create_task(process.wait())
            if args.joint and hops is not None:
                import joint_probe

                observer = asyncio.create_task(joint_probe.observe(args.joint_reader, hops, waiter, started, label, args.out))
            while True:
                elapsed = time.monotonic() - started
                row = await resource_row(args, elapsed, mode, pids, hops, observer)
                samples.write(json.dumps(row) + "\n")
                if process.returncode is not None:
                    break
                if elapsed > duration + 30:
                    raise RuntimeError(
                        f"{mode} did not complete within its lab deadline"
                    )
                if elapsed >= next_progress:
                    print(
                        f"{mode}: {int(elapsed)} seconds elapsed",
                        file=sys.stderr,
                        flush=True,
                    )
                    next_progress += 60
                if mode == "sustained":
                    interval = args.sample
                else:
                    interval = 0.025 if hops is not None else 0.25
                await asyncio.wait({waiter}, timeout=interval)
            if process.returncode:
                raise RuntimeError(
                    f"{mode} client exited with status {process.returncode}"
                )
        finally:
            primary = sys.exc_info()[1]
            await finish_load(args, label, process, diagnostics, observer, primary)
    return time.monotonic() - started


async def close_lease(client, session):
    path = f"{managed.API}/sessions/{session['session_id']}"
    released = (await client.delete(path)).status_code
    unavailable = (
        await client.get(managed.session_path(session, "health"))
    ).status_code
    return released, unavailable


async def verify_capacity(args, auth, pids, report):
    for client, lease, lane in zip(
        auth["clients"], auth["sessions"], auth["config"]["lanes"], strict=True
    ):
        response = await client.post(managed.OPEN, json={})
        extra = managed.checked(response, 200, "open alternate lease").json()
        auth["extra_leases"].append((client, extra))
        managed.require(
            extra["session_id"] != lease["session_id"]
            and extra["launch_id"] == lease["launch_id"],
            "expected an independent lease on the same launch",
        )
        lane["alternatepath"] = managed.session_path(extra, "")
    verdicts = {}
    for mode in CAPACITY_MODES:
        report["elapsed"][mode] = await load(args, auth, pids, mode=mode)
        verdicts[mode] = capacity(read_jsonl(args.out / f"{mode}.jsonl"), mode)[
            "verdict"
        ]
        write_json(args.out / "run.json", report)
    report["capacity_verdicts"] = verdicts
    release = [
        await close_lease(client, extra) for client, extra in auth["extra_leases"]
    ]
    report["alternate_lease_release_status"] = release
    managed.require(
        release == [(204, 404), (204, 404)], "alternate lease cleanup failed"
    )
    auth["extra_leases"].clear()
    for lane in auth["config"]["lanes"]:
        del lane["alternatepath"]
    return all(verdict == "PASS" for verdict in verdicts.values())


async def release(auth):
    start = time.monotonic()
    for client, extra in auth["extra_leases"]:
        await close_lease(client, extra)
    released, unavailable = zip(
        *[
            await close_lease(client, session)
            for client, session in zip(auth["clients"], auth["sessions"], strict=True)
        ],
        strict=True,
    )
    active, child_running = None, True
    while time.monotonic() - start < 8:
        active = await auth["harness"].active_launches()
        child_running = bool(
            await asyncio.to_thread(processes_remaining, [auth["pid"]])
        )
        if active == 0 and not child_running:
            break
        await asyncio.sleep(0.05)
    return {
        "release_status": released,
        "lease_after_release_status": unavailable,
        "active_launches": active,
        "child_exited": not child_running,
        "elapsed_ms": (time.monotonic() - start) * 1000,
    }


def prepare_backpressure(root, *, queues=False, joint=False, private=None):
    """Enroll only the disposable fixture, including every approved startup input."""
    credits = root / "credits"
    credits.mkdir(mode=0o700)
    folder = root / "apps" / managed.APP
    helpers = (
        Path(__file__).with_name("http3-buffer-lab") / "credited_app.py",
        deployment.ROOT / "app_engine" / "http3_backpressure.py",
    )
    if queues:
        lab = Path(__file__).with_name("http3-buffer-lab")
        helpers += (lab / "eager_worker.py", lab / "producer_queues.py")
    if joint:
        (root / "joint").mkdir(mode=0o700)
        helpers += (Path(__file__).with_name("http3-buffer-lab") / "joint_probe.py",)
    if private is not None:
        if not joint or queues or private not in ("private", "private-control"):
            raise ValueError("unexpected private TCP fixture")
        helpers += (deployment.ROOT / "app_engine" / "http3_private_tcp.py",
                    Path(__file__).with_name("http3-buffer-lab") / "private_tcp.py",
                    Path(__file__).with_name("http3-buffer-lab") / "queue_changes.py")
    manifest = folder / "app.json"
    data = json.loads(manifest.read_text())
    inputs = data["targets"]["web"]["runtime"]["start"]["inputs"]
    for helper in helpers:
        (folder / helper.name).write_bytes(helper.read_bytes())
        inputs.append(helper.name)
    write_json(manifest, data)
    # The managed process gets a clean environment. Do not write bytecode
    # for imported helpers into the fingerprinted, owner-approved source.
    launcher = "producer_queues.py" if queues else "credited_app.py"
    command = shlex.join([sys.executable, "-B", launcher, str(credits)])
    if joint:
        command += " --joint"
    if private is not None:
        command += " " + private
    (folder / "start.sh").write_text(f"#!/bin/sh\nexec {command}\n")
    return {helper.name: digest(helper) for helper in helpers}


def prepare_producers(args, report, root):
    if not args.backpressure:
        return
    profile = getattr(args, "dispatch", None)
    report["credit_fixture_sha256"] = prepare_backpressure(
        root, queues=bool(args.producer_queues), joint=args.joint,
        private=profile if profile in ("private", "private-control") else None,
    )
    if args.producer_queues:
        report["queue_order"] = args.producer_queues
        if args.wide_receiver:
            report["queue_receiver"] = {"stream_bytes": 1 << 20, "connection_bytes": 8 << 20}


def collect_credit_receipt(root, report):
    with (root / "engine.log").open() as stream:
        for line in stream:
            for prefix, field in (
                ("app-engine private-requests ", "managed_transport_errors"),
                ("app-engine private-policy ", "managed_transport_policy"),
            ):
                if line.startswith(prefix):
                    if field in report:
                        raise RuntimeError("duplicate managed transport receipt")
                    report[field] = json.loads(line.removeprefix(prefix))
    if not {"managed_transport_errors", "managed_transport_policy"} <= report.keys():
        raise RuntimeError("missing managed transport receipt")
    credits = root / "credits"
    receipt = credits / "producer.json"
    producer = json.loads(receipt.read_text())
    if not isinstance(producer, dict) or not producer or any(type(v) is not int for v in producer.values()):
        raise RuntimeError("invalid producer receipt")
    report["producer_credits"] = producer
    artifacts = {receipt}
    if "queue_order" in report:
        queues = credits / "queues.json"
        report["queue_exit"] = json.loads(queues.read_text())
        artifacts.add(queues)
    report["remaining_credit_sockets"] = sum(path not in artifacts for path in credits.iterdir())
    if not report.get("edge_resources", {}).get("credits"):
        raise RuntimeError("missing cooperative edge receipt")


def joint_setup(args, stack, root, report):
    if args.joint:
        sys.path.insert(0, str(Path(__file__).with_name("http3-buffer-lab")))
        import joint_probe

        args.joint_reader = joint_probe.Reader(root / "joint")
        stack.callback(args.joint_reader.close)
        if getattr(args, "queue_changes", False):
            sys.path.insert(0, str(Path(joint_probe.__file__).parent / "isolated"))
            import queue_kernel

            if args.queue_survey or args.queue_periodic:
                receipt = {"profile": "periodic"} if args.queue_periodic else {}
                args.joint_reader.survey = report["queue_survey"] = receipt
            report["queue_changes"]["calibration"] = queue_kernel.calibrate(args.joint_reader.survey)
            args.joint_reader.changes = args.change_table
        if args.direct_scan:
            sys.path.insert(0, str(Path(joint_probe.__file__).parent / "isolated"))
            import live_queues

            report["direct_scan_calibration"] = live_queues.calibrate()
            args.joint_reader.direct_scan = live_queues.snapshot


def record_upload_profile(args, report):
    # A distinct diagnostic even for the explicit control. The registered
    # upload scorer requires upload_diagnostic and cannot consume these runs.
    if args.upload_study:
        reader = "fixed" if args.queue_periodic else "control"
        if args.instrument_cost:
            report["instrument_cost"] = {"variant": args.instrument_cost, "reader": reader}
        else:
            report["upload_diagnostic"] = reader


def check_instrument_receipt(root, report):
    settings = report["instrument_cost"]
    variant = settings["variant"]
    expected = {"version": 1, "variant": variant, "stream": variant in ("stream", "both"),
                "tls": variant in ("tls", "both")}
    actual = json.loads((root / "instrument-cost.json").read_text())
    if json.dumps(actual, sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise RuntimeError("wrong engine observer selection")
    settings["engine"] = actual


def configure_lab(env, args, root, report):
    env.update(
        {
            "APP_ENGINE_PUBLIC_APPS": managed.APP,
            "APP_ENGINE_APP_ORIGINS": "same",
            "APP_ENGINE_TRUST_SAME_ORIGIN_APPS": "1",
            "APP_ENGINE_PROCESS_ISOLATION": "legacy",
            "SSL_CERT_FILE": str(deployment.DEBIAN_CA_BUNDLE),
            "PYTHONUNBUFFERED": "1",
        }
    )
    if args.execution_capacity_only:
        env["APP_ENGINE_PUBLIC_APPS"] = ",".join(
            (managed.APP, *execution_capacity.APPS)
        )
    if args.live_buffers:
        env["LAB_ASYNCIO_TELEMETRY"] = str(root / "asyncio-provider.log")
    if args.equal_expiry_control:
        env["LAB_EQUAL_EXPIRY"] = "1"
    if args.joint:
        env["LAB_JOINT"] = "1"
        report["joint"] = {"version": 1, "sustained_interval_s": 0.487, "pressure_interval_s": 0.041}
    if args.dispatch:
        env["LAB_SCHEDULE"] = args.dispatch
    if variant := getattr(args, "instrument_cost", None):
        env["LAB_INSTRUMENT_COST"] = variant
    if args.backpressure:
        env["LAB_PRIVATE_CREDITS"] = str(root / "credits")


async def evaluate(args, report, root):
    state = root / "state"
    public_chain, certificate = deployment.public_browser_identity(
        args.hostname, args.certs
    )
    certificate["trust"] = (
        "Debian public CA bundle for launcher setup, Go platform trust for load"
    )
    report["certificate"] = certificate
    browser_cert, bundle, bearer = deployment.provision(
        root, state, browser_cert=public_chain
    )
    managed.seed_fixture(root)
    prepare_producers(args, report, root)
    if args.execution_capacity_only:
        execution_capacity.provision(root)
    ports = [443, *deployment.free_ports(3)]
    env = deployment.engine_env(
        root,
        state,
        ports,
        browser_cert,
        bundle,
        args.edge,
        browser_host=args.hostname,
        combined=not args.incumbent,
        strict=True,
    )
    configure_lab(env, args, root, report)
    nginx_config, _ = deployment.write_nginx(
        root,
        ports,
        browser_cert,
        bundle,
        browser_host=args.hostname,
        combined=not args.incumbent,
        strict=True,
        sustained_control=args.incumbent,
    )
    if args.mcp_discovery:
        from isolated import mcp_gateway

        mcp_gateway.configure(args, report, nginx_config, env)
    nginx_command = [
        "nginx",
        "-p",
        str(root),
        "-c",
        str(nginx_config),
        "-g",
        "daemon off;",
    ]
    engine_script = "scripts/http3-buffer-lab/observe_engine.py" if args.live_buffers else "engine.py"
    engine_command = [sys.executable, str(deployment.ROOT / engine_script)]
    owned = []
    async with AsyncExitStack() as stack:
        engine = stack.enter_context(
            deployment.service(engine_command, root / "engine.log", env=env)
        )
        nginx = stack.enter_context(
            deployment.service(nginx_command, root / "nginx.log")
        )
        await wait_ready(args.hostname, engine, nginx)
        if args.instrument_cost:
            check_instrument_receipt(root, report)
        report["mcp_gateway_preflight"] = deployment.check_gateway(
            ports[1], bundle, bearer
        )
        auth = await authorize(stack, f"https://{args.hostname}", env, args.lanes)
        report["authentication"] = auth["evidence"]
        managed.require(
            report["authentication"]["player_using_owner_lease_status"] == 404,
            "a player could address the owner's managed lease",
        )
        pids = {
            "engine": [engine.pid],
            "app": [auth["pid"]],
            "nginx": [nginx.pid, *children(nginx.pid)],
        }
        if args.incumbent:
            managed.require(
                "APP_ENGINE_TRANSPORT_PROFILE" not in env
                and "APP_ENGINE_NATIVE_HTTP3" not in env,
                "expected default conventional transport",
            )
        else:
            edge = await asyncio.to_thread(children_running_binary, engine.pid, args.edge)
            managed.require(len(edge) == 1, "could not identify the Go transport process")
            pids["edge"] = edge
        owned = [pid for group in pids.values() for pid in group]
        if args.dispatch:
            import dispatch_vm

            dispatch_vm.attach(args, pids)
        report["process_counts"] = {role: len(ids) for role, ids in pids.items()}
        write_json(args.out / "run.json", report)
        print(
            "Public-chain TLS, MCP gateway and two signed identities ready",
            file=sys.stderr,
            flush=True,
        )
        report["elapsed"] = {}
        hops = None
        try:
            if args.socket_memory:
                hops = http3_socket_memory.socket_hops(
                    ports, pids, incumbent=args.incumbent
                )
                report["socket_memory_observer"] = deployment.command("ss", "-V")
                if args.tcp_unsent:
                    report["socket_memory_tcp_unsent"] = True
            if args.execution_capacity_only:
                proof = report["execution_capacity"] = {}
                await execution_capacity.verify(auth["harness"], proof)
                report["capacity_verdicts"] = {}
            elif args.incumbent or (
                await verify_capacity(args, auth, pids, report) and not args.capacity_only
            ):
                joint_setup(args, stack, root, report)
                discovery = (ports[1], bundle, bearer, root / "tls.log") if args.mcp_discovery else None
                await pressure_and_sustained(args, auth, pids, report, hops, discovery=discovery)
        finally:
            report["release"] = await release(auth)
    if args.mcp_padded:
        report["mcp_queue_profile"]["spool"] = mcp_gateway.spool_state(root)
    # The child writes only fixed numeric resource metrics, once on exit.
    prefix = "app-engine edge resources "
    resource_rows = [
        json.loads(line.removeprefix(prefix))
        for line in (root / "engine.log").read_text().splitlines()
        if line.startswith(prefix)
    ]
    if resource_rows:
        managed.require(len(resource_rows) == 1, "expected one edge resource snapshot")
        report["edge_resources"] = resource_rows[0]
    if args.backpressure:
        collect_credit_receipt(root, report)
    if args.joint:
        report["joint"]["remaining_endpoints"] = len(list((root / "joint").iterdir()))
    report["processes_remaining_after_stop"] = await asyncio.to_thread(
        processes_remaining, owned
    )
    report["service_exit_codes"] = {
        "engine": engine.returncode,
        "nginx": nginx.returncode,
    }


def validate_joint_options(args, parser):
    if args.joint and (not args.backpressure or args.loss_every != 200 or args.equal_expiry_control):
        parser.error("--joint requires --backpressure at --loss-every 200 with early idle expiry")
    if args.wide_receiver and not args.producer_queues:
        parser.error("--wide-receiver requires --producer-queues")
    if args.producer_queues and (not args.backpressure or args.loss_every != 200 or args.equal_expiry_control):
        parser.error("--producer-queues requires --backpressure at --loss-every 200 with early idle expiry")


def upload_schedules(args):
    schedules = {(300, 1200, 5)}
    if getattr(args, "isolate_client", False):
        schedules.add((2, 20, 0.5))
    return schedules


def validate_dedicated_options(args, parser):
    periodic = getattr(args, "queue_periodic", False)
    survey = getattr(args, "queue_survey", False)
    isolated = getattr(args, "isolate_client", False)
    if getattr(args, "instrument_cost", None) and not isolated:
        parser.error("observer comparisons require the isolated upload workload")
    if isolated and not getattr(args, "upload_study", False):
        parser.error("the fifth CPU requires an upload diagnostic")
    if getattr(args, "upload_study", False) and (
        args.dispatch != "private" or not args.queue_changes or not args.queue_fast or args.mcp_discovery
        or survey or (args.warmup, args.measure, args.sample) not in upload_schedules(args)
    ):
        parser.error("upload comparison requires the diagnostic workload or isolated preflight")
    if (getattr(args, "mcp_queues", False) or getattr(args, "mcp_padded", False)) and not args.mcp_discovery:
        parser.error("gateway trials require --mcp-discovery")
    if getattr(args, "mcp_discovery", False) and not (periodic and args.queue_fast):
        parser.error("MCP discovery requires optimized periodic tracking")
    if periodic and survey:
        parser.error("choose only one independent kernel reader")
    if (periodic or survey or getattr(args, "queue_fast", False)) and not args.queue_changes:
        parser.error("the measurement options require the private queue observer")
    if getattr(args, "queue_changes", False) and (
        args.dispatch != "private" or args.direct_scan or args.cancel_repetitions or args.loss_every != 200
        or not (args.joint and args.backpressure and args.live_buffers and args.tcp_unsent)
    ):
        parser.error("queue changes require the dedicated private profile at 1 in 200 loss")
    if args.direct_scan and (args.dispatch != "private" or args.cancel_repetitions):
        parser.error("direct scans require a separate private measurement")
    if args.cancel_repetitions and (
        args.dispatch not in ("private-control", "private") or not 1 <= args.cancel_repetitions <= 64
        or (args.warmup, args.measure, args.sample) != (2, 20, 0.5)
    ):
        parser.error("extra cancellations require a dedicated short profile and 1 to 64 pairs")


def lab_options():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hostname", required=True)
    parser.add_argument("--certs", type=Path, required=True)
    parser.add_argument("--edge", type=Path)
    parser.add_argument("--client", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--warmup", type=int, default=300)
    parser.add_argument("--measure", type=int, default=1800)
    parser.add_argument("--sample", type=float, default=5)
    parser.add_argument(
        "--socket-memory", action="store_true",
        help="sample Linux socket memory by hop in a separate diagnostic run",
    )
    parser.add_argument("--saturate-credits", action="store_true",
                        help="after sustained load, hold 64 exchanges across four approved identities")
    parser.add_argument("--equal-expiry-control", action="store_true",
                        help="measure original HTTPX idle expiry with the identical credit profile")
    parser.add_argument("--backpressure", action="store_true",
                        help="enroll the cooperative producer and bounded private lab transports")
    parser.add_argument("--producer-queues", choices=("inline-first", "pipe-first"),
                        help="pair the eager producer with the process-limited pipe under signed lab traffic")
    parser.add_argument("--wide-receiver", action="store_true", help="1 MiB peer windows in the two eager arms only")
    parser.add_argument("--dispatch", choices=("shared", "split", "wire", "paired", "private", "private-control"),
                        help="use the scheduling observer")
    parser.add_argument("--queue-periodic", action="store_true", help="fixed-rate paired full-kernel measurements")
    parser.add_argument("--upload-study", action="store_true", help="isolated upload diagnostic only")
    parser.add_argument("--isolate-client", action="store_true", help="dedicated upload generator CPU")
    parser.add_argument("--instrument-cost", choices=("control", "stream", "tls", "both"),
                        help="disjoint private observer comparison only")
    parser.add_argument("--queue-fast", action="store_true", help="optimized private queue publications")
    parser.add_argument("--mcp-discovery", action="store_true", help="concurrent authenticated discovery")
    parser.add_argument("--mcp-queues", action="store_true", help="record private gateway queues")
    parser.add_argument("--mcp-padded", action="store_true", help="larger authenticated requests on the guest")
    parser.add_argument("--queue-survey", action="store_true", help="additional full kernel diagnostic")
    parser.add_argument("--queue-changes", action="store_true", help="record live private guest queue transitions")
    parser.add_argument("--direct-scan", action="store_true", help="diagnose joint kernel scan time in a dedicated guest")
    parser.add_argument("--cancel-repetitions", type=int, default=0,
                        help="extra paired independent pressure probes in private short diagnostics only")
    parser.add_argument("--joint", action="store_true", help="bracket socket reads with private live byte counts")
    parser.add_argument("--live-buffers", action="store_true", help="use the pinned provider-observer Go binaries")
    parser.add_argument("--tcp-unsent", action="store_true", help="record not-yet-sent TCP bytes")
    parser.add_argument("--loss-every", type=int, default=0, help="drop every Nth QUIC datagram per direction")
    path = parser.add_mutually_exclusive_group()
    path.add_argument("--incumbent", action="store_true")
    path.add_argument("--capacity-only", action="store_true")
    path.add_argument("--execution-capacity-only", action="store_true")
    args = parser.parse_args()
    isolated(args.hostname)
    validate_joint_options(args, parser)
    durations = {(300, 1800, 5), (5, 120, 5) if args.dispatch == "paired" else (2, 20, 0.5)}
    if args.upload_study:
        durations = upload_schedules(args)
    if args.dispatch and (not args.joint or args.producer_queues or args.saturate_credits
                          or args.incumbent or args.execution_capacity_only or args.capacity_only
                          or not args.live_buffers or not args.tcp_unsent
                          or (args.warmup, args.measure, args.sample) not in durations):
        parser.error("dispatch profiles require the fixed joint experiment")
    validate_dedicated_options(args, parser)
    if args.equal_expiry_control and not args.backpressure:
        parser.error("--equal-expiry-control requires --backpressure")
    if args.saturate_credits and not args.backpressure:
        parser.error("--saturate-credits requires --backpressure")
    if args.backpressure and not (args.live_buffers and args.tcp_unsent):
        parser.error("--backpressure requires --live-buffers and --tcp-unsent")
    if args.live_buffers:
        if args.incumbent or args.capacity_only or args.execution_capacity_only:
            parser.error("--live-buffers requires the Go sustained path")
        args.socket_memory = True
    if args.tcp_unsent and not args.socket_memory:
        parser.error("--tcp-unsent requires the socket observer")
    if args.loss_every and (not args.live_buffers or args.loss_every < 200):
        parser.error("--loss-every requires the Go provider observer and N >= 200")
    args.phases = {}
    if not (
        0 <= args.warmup <= 300
        and 0 < args.measure <= 1800
        and 0.1 <= args.sample <= 10
    ):
        parser.error("warm-up, measurement, or sampling interval outside lab bounds")
    if not args.out.is_dir() or any(args.out.iterdir()):
        parser.error("use an existing empty output directory")
    if args.incumbent:
        if args.edge is not None:
            parser.error("the incumbent runs without a Go edge binary")
        args.lanes = (("h2-owner", 2), ("h2-player", 2))
    else:
        if args.edge is None:
            parser.error("the Go lab requires --edge")
        args.edge = args.edge.resolve(strict=True)
        args.lanes = (("h3", 3), ("h2", 2))
    return args


def main():
    args = lab_options()
    report = {
        "profile": "nginx-h2-incumbent" if args.incumbent else "go-h3-h2-lab",
        "environment": host_environment(),
        "status": "in_progress",
        "edge_sha256": digest(args.edge) if args.edge else None,
        "client_sha256": digest(args.client),
        "fixture_sha256": digest(managed.FIXTURE),
        "workload": {
            "warmup_s": args.warmup,
            "measure_s": args.measure,
            "sample_s": args.sample,
            "sse_per_lane": 8,
            "sse_events": 24,
            "sse_interval_ms": 40,
            "sse_event_bytes": 8192,
            "shorts_per_lane_per_second": 10,
            "upload_interval_s": 5,
            "upload_bytes": 1048576,
            "lanes": dict(zip((name for name, _ in args.lanes), ("owner", "player"), strict=True)),
            "injected_packet_loss": 100 / args.loss_every if args.loss_every else 0,
        },
    }
    record_upload_profile(args, report)
    try:
        with TemporaryDirectory(prefix="http3-resource-") as directory:
            root = Path(directory)
            try:
                if args.dispatch:
                    sys.path.insert(0, str(Path(__file__).with_name("http3-buffer-lab")))
                    import dispatch_vm

                    dispatch_vm.prepare(args, root, report)
                try:
                    asyncio.run(evaluate(args, report, root))
                finally:
                    if args.mcp_queues:
                        from isolated import mcp_gateway

                        mcp_gateway.collect(root, args.out, complete=sys.exc_info()[0] is None)
                if args.dispatch:
                    dispatch_vm.finish(args, report)
            finally:
                if args.dispatch and hasattr(args, "dispatch_root") and "tcp_nodelay" not in report:
                    dispatch_vm.save_private(args, report)
                if args.live_buffers:
                    report["provider_phase_windows"] = args.phases
                    if (root / "engine.log").is_file():
                        # Both groups are timestamped and independently ordered
                        # by provider. Keep diagnostics away from the ASGI writer.
                        with (root / "engine.log").open() as log, (root / "asyncio-provider.log").open() as tls:
                            save_provider_rows(chain(log, tls), args.out / "engine-provider.jsonl")
        if args.incumbent or all(
            verdict == "PASS" for verdict in report["capacity_verdicts"].values()
        ):
            report["status"] = "collected"
        else:
            report["status"] = "capacity_failed"
            print(
                "Identity capacity verification failed; see saved observations",
                file=sys.stderr,
            )
            raise SystemExit(1)
    except Exception as exc:
        report["failure_type"] = type(exc).__name__
        report["status"] = "incomplete"
        raise
    finally:
        write_json(args.out / "run.json", report)


if __name__ == "__main__":
    main()
