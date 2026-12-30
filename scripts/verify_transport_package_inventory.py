"""Offline digest and public advisory input checks for a pinned lab package."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import run_linux_provider as linux
import stage_http3_artifacts as stage

require = stage.require
LINKED = {"github.com/quic-go/qpack", "github.com/quic-go/quic-go", "golang.org/x/crypto",
          "golang.org/x/net", "golang.org/x/sys", "golang.org/x/text"}


def read(path, limit=1 << 20):
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= limit)
    return json.loads(path.read_bytes(), object_pairs_hook=linux.unique)


def dependencies(lines):
    lock, found = linux.modules(), {}
    for line in lines:
        parts = line.split()
        require(parts[:1] != ["=>"])
        if parts[:1] != ["dep"]:
            continue
        require(len(parts) == 4)
        _, name, version, digest = parts
        require(name in LINKED and name not in found and lock.get(name) == (version, digest))
        found[name] = version
    require(found.keys() == LINKED)
    return found


def release(value):
    require(re.fullmatch(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)", value))
    return tuple(map(int, value.split(".")))


def screen(version, entries):
    """Screen only final pins. A fix in 1.2.3-rc.1 is included by 1.2.3."""
    current = release(version.removeprefix("v"))
    review, seen = set(), set()
    require(isinstance(entries, list))
    for item in entries:
        key = item["id"]
        # Multiple branches or packages can contribute fixes under one ID.
        # Keep every row, and require review if any row is unresolved.
        require(re.fullmatch(r"GO-[0-9]{4}-[0-9]{4,}", key))
        seen.add(key)
        fix = item.get("fixed")
        if fix is None:
            review.add(key)
            continue
        base, separator, suffix = fix.partition("-")
        require(not separator or re.fullmatch(r"[0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*", suffix))
        if current < release(base):
            review.add(key)
    return {"version": version, "entries": len(entries), "advisories": len(seen), "review": sorted(review)}


def python_audit(installed, data):
    require(not data["fixes"] and "app-engine" in installed)
    expected = {k: v["version"] for k, v in installed.items() if k != "app-engine"}
    rows = data["dependencies"]
    require(expected and len(rows) == len(expected) and {r["name"]: r["version"] for r in rows} == expected)
    review = []
    for row in rows:
        require("skip_reason" not in row and isinstance(row["vulns"], list))
        for finding in row["vulns"]:
            require(re.fullmatch(r"[A-Z0-9][A-Za-z0-9-]{1,79}", finding["id"]))
            review.append(finding["id"])
    return {"dependencies": len(rows), "review": sorted(review)}


def inventory(options):
    sources = {k: getattr(options, k) for k in ("proof", "db", "modules", "audit")}
    pins = {k: stage.sha(path) for k, path in sources.items()}
    require(pins["proof"] == options.sha256)
    package = read(options.proof)
    require(package["status"] == "PASS" and package["schema"] == "app-engine.artifacts.v1"
            and package["go_default"] is False and package["release"] == "BLOCKED"
            and package["tools"]["go"] == "go" + linux.COMPILER)
    require(stage.run("go", "env", "GOVERSION") == package["tools"]["go"])
    for name in ("scripts/http3-edge/go.mod", "scripts/http3-edge/go.sum", "requirements.txt", "uv.lock"):
        require(stage.sha(stage.ROOT / name) == package["pins"][name])
    targets, modules = {}, {}
    for system, arch in stage.TARGETS:
        key = f"{system}-{arch}"
        binary = options.root / (key + (".exe" if system == "windows" else ""))
        require(not binary.is_symlink() and package["edges"][key]["sha256"] == stage.sha(binary))
        metadata = stage.run("go", "version", "-m", binary)
        stage.build_info(metadata, package["source"], system, arch)
        linked = dependencies(metadata.splitlines())
        require(not modules or linked == modules)
        modules = linked
        targets[key] = stage.sha(binary)
        require(targets[key] == package["edges"][key]["sha256"])
    require(set(targets) == set(package["edges"]))
    modules.update(stdlib=linux.COMPILER, toolchain=linux.COMPILER)
    changed = read(options.db)["modified"]
    require(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z", changed))
    index = linux.unique([(row["path"], row["vulns"]) for row in read(options.modules, 16 << 20)])
    require(all(index.get(key) for key in ("stdlib", "toolchain", "github.com/quic-go/quic-go")))
    go = {key: screen(version, index.get(key, [])) for key, version in modules.items()}
    python = python_audit(package["install"]["distributions"], read(options.audit))
    require(pins == {k: stage.sha(path) for k, path in sources.items()})
    pending = any(value["review"] for value in [*go.values(), python])
    return {"schema": "app-engine.package-inventory.v1", "release": "BLOCKED", "go_default": False,
            "scope": "version screening only", "source": package["source"], "targets": targets,
            "sha256": pins, "index_modified": changed, "go": go, "python": python,
            "status": "REVIEW" if pending else "MEASURED"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "proof", "modules", "db", "audit"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    options = parser.parse_args()
    os.umask(0o077)
    try:
        data = inventory(options)
    except (ValueError, OSError, KeyError, TypeError, AttributeError, RecursionError, subprocess.SubprocessError):
        print("Package or advisory input verification failed", file=sys.stderr)
        return 2
    print(json.dumps(data, indent=2, sort_keys=True))
    return int(data["status"] != "MEASURED")


if __name__ == "__main__":
    sys.exit(main())
