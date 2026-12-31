"""Build and pin a networkless Linux/ARM64 delivery study payload."""
from __future__ import annotations

import hashlib
import io
import secrets
import tarfile

import http3_delivery_counts as counts
import http3_delivery_protocols as study
import http3_mixed_containers as box
import http3_static_server as server
import run_http3_static_reference as ref
import stage_http3_artifacts as stage
from http3_static_cells import PAYLOADS, require
from run_linux_provider import IMAGES
from run_linux_switch import add

IMAGE = IMAGES["debian"]
MODULES = ("http3_delivery_protocols", "http3_delivery_guest", "http3_delivery_linux_cpu",
           "http3_delivery_counts", "http3_static_cells", "http3_static_cpu", "http3_static_driver",
           "http3_mixed_server", "benchmark_transport", "benchmark_managed_transport", "transport_benchmark_tls")
GO = stage.ROOT / "scripts/http3-edge"
DRIVER = "appengine_cellh3"
SCHEDULING = {"auto": "auto", "one": "1"}


def caddy(docker, root):
    cid = root / "caddy.cid"
    label = "app-engine.delivery-extract=" + secrets.token_hex(16)
    require(not box.find(docker, label))
    try:
        with (root / "caddy").open("xb") as dest:
            stage.run(*docker, *box.common(cid, label), "--network=none", "--user=65534:65534",
                      "--init", "--memory=512m", "--cpus=2", "--entrypoint", "/bin/cat",
                      box.IMAGE, "/usr/local/bin/caddy", stdout=dest, seconds=30)
    finally:
        require(box.removed(docker, cid, label) == "absent")
    ref.pinned(root / "caddy", study.CADDY)


def tags(name, probe):
    if name == "driver":
        return [DRIVER]
    if name in SCHEDULING:
        require(not probe)
        return [*study.build_tags(study.WORKER), "appengine_schedtrial"]
    return [*study.build_tags(name), *([counts.PROFILE] if probe else [])]


def build(root, name, revision, probe):
    flags = tags(name, probe)
    args = ["-tags=" + ",".join(flags)] if flags else []
    options = ["-ldflags=-X=main.studyProcs=" + SCHEDULING[name]] if name in SCHEDULING else []
    binary = root / "bin" / name
    target = "./cmd/cell-client" if name == "driver" else "."
    require(not binary.exists())
    stage.run("go", "build", "-p", "1", "-mod=readonly", "-trimpath", *args, *options, "-o", binary, target,
              cwd=GO, directory=root, flags={"GOOS": "linux", "GOARCH": "arm64"}, seconds=240)
    lines = stage.run("go", "version", "-m", binary).splitlines()
    if name == "driver":
        require(lines[1].split() == ["path", "app-engine-http3-edge/cmd/cell-client"])
        lines[1] = "path app-engine-http3-edge"
    stage.build_info("\n".join(lines), revision, "linux", "arm64")
    fields = [line.split()[1] for line in lines[1:] if line.split()[0] == "build"]
    require("-trimpath=true" in fields and [s for s in fields if s.startswith("-tags=")] == args)
    build = {"tags": flags, "sha256": stage.sha(binary)}
    if name in SCHEDULING:
        build["option"] = SCHEDULING[name]
    return build


def inputs(docker, root, version, mode, design=study.BASE, *, scheduling=False):
    fields = '{{.Id}} {{.Os}} {{.Architecture}} {{if index .Config "Volumes"}}1{{else}}0{{end}}'
    require(stage.run(*docker, "image", "inspect", "--format", fields, IMAGE) == IMAGE + " linux arm64 0")
    revision = stage.identity()
    for filename, pin in ref.GATES.items():
        ref.pinned(stage.ROOT / "docs/transport" / filename, pin)
    stage.run("git", "merge-base", "--is-ancestor", server.REFERENCE, revision)
    require(stage.run("go", "mod", "verify", cwd=GO) == "all modules verified")
    caddy(docker, root)
    (root / "bin").mkdir(mode=0o700)
    require(not scheduling or (design == study.WORKER and mode == "timing"))
    names = SCHEDULING if scheduling else study.builds(design)
    builds = {name: build(root, name, revision, mode == "probe") for name in ("driver", *names)}
    archive = {}
    for role, commit in (("candidate", revision), ("reference", server.REFERENCE)):
        stage.archive(root / role, commit, server.FILES)
        archive[role] = ref.digest(stage.collect(root / role, server.FILES))
    scripts = stage.collect(stage.ROOT, ["scripts/" + name + ".py" for name in MODULES])
    require(stage.identity() == revision)
    return {"source": revision, "tree": stage.run("git", "rev-parse", "HEAD^{tree}"), "reference": server.REFERENCE,
            "archive": archive, "scripts": scripts, "host": ref._host(), "go": "go1.27.5", "quic_go": stage.QUIC[2],
            "docker": version, "image": IMAGE, "caddy_source": box.IMAGE, "caddy": study.CADDY, "nginx": study.NGINX,
            "tls": "hybrid-required", "loss": 0, "network": "loopback", "gates": ref.GATES,
            "payloads": {k: list(v) for k, v in PAYLOADS.items()}, "builds": builds}


def _file(bundle, path, name, pin, executable=False):
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 128 << 20)
    data = path.read_bytes()
    require(hashlib.sha256(data).hexdigest() == pin)
    add(bundle, name, data, executable)


def payload(root, config):
    keys = root / "identity"
    keys.mkdir(mode=0o700)
    server.identity(keys)
    return pack_payload(root, config, keys)


def pack_payload(root, config, keys, *, one=None):
    """Use one ephemeral authority for all builds in a paired study."""
    require(keys == root / "identity" and keys.is_dir() and not keys.is_symlink())
    if one is not None:
        require("one" in config["builds"] and one.parent == root)
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz", compresslevel=1) as bundle:
        for name in ("ca.pem", "server.key", "server.pem"):
            _file(bundle, keys / name, "identity/" + name, stage.sha(keys / name))
        _file(bundle, root / "caddy", "caddy", config["caddy"], True)
        for name, pin in config["builds"].items():
            binary = one if name == "one" and one is not None else root / "bin" / name
            _file(bundle, binary, "bin/" + name, pin["sha256"], True)
        for name, digest in config["scripts"].items():
            _file(bundle, stage.ROOT / name, name, digest)
        for label, digest in config["archive"].items():
            files = stage.collect(root / label, server.FILES)
            require(ref.digest(files) == digest)
            for name, pin in sorted(files.items()):
                _file(bundle, root / label / name, f"source/{label}/{name}", pin)
    require(0 < raw.tell() < 200 << 20)
    return raw.getvalue(), stage.sha(keys / "server.pem")
