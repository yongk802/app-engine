"""Inventory overlays and bind pressure collections to externally pinned tools."""

import argparse
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

VERSION = "go1.27.5"
TARGETS = {"edge": "app-engine-http3-edge", "resource-client": "app-engine-http3-edge/cmd/resource-client"}
PENDING = "queue-build.pending.json"


def required_pins():
    """Snapshot the operator's independent pins, never derive them from the tools."""
    pins = {}
    for tool, key in (("edge", "LAB_EDGE_SHA256"), ("resource-client", "LAB_RESOURCE_CLIENT_SHA256")):
        value = os.environ.get(key, "")
        if not re.fullmatch("[0-9a-f]{64}", value):
            raise ValueError(f"set {key} from the trusted overlay build receipt")
        pins[tool] = value
    return pins


def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def verify_files(directory, pins):
    for tool in TARGETS:
        path = directory / tool
        if path.is_symlink() or not path.is_file() or not os.access(path, os.X_OK):
            raise ValueError(f"expected a regular executable for {tool}")
        if digest(path) != pins[tool]:
            raise ValueError(f"{tool} differs from the pinned build")


def expected(revision):
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("expected a full Git revision")
    return {
        "vcs": "git", "vcs.revision": revision, "vcs.modified": "false",
        "GOARCH": "arm64", "GOOS": "linux", "CGO_ENABLED": "0",
    }


def checked(output, revision):
    fields = expected(revision)
    header, *lines = output.splitlines()
    if not header.endswith(": " + VERSION):
        raise ValueError("unexpected Go version")
    observed = {}
    for line in lines:
        parts = line.split()
        if len(parts) < 2 or parts[0] != "build":
            continue
        key, _, value = parts[1].partition("=")
        if key in fields:
            if len(parts) != 2 or key in observed:
                raise ValueError("ambiguous Go build metadata")
            observed[key] = value
    if observed != fields:
        raise ValueError("rebuild both tools from the same clean lab revision")
    return observed


def go_version(*args):
    env = dict(os.environ, GOTOOLCHAIN="local", GOPROXY="off", GOWORK="off", GOENV="off", GOFLAGS="")
    return subprocess.check_output(["go", "version", *args], text=True, env=env, timeout=15).strip()


def inspect(path, revision):
    output = go_version("-m", str(path))
    fields = checked(output, revision)
    paths = [parts for line in output.splitlines()[1:] if (parts := line.split()) and parts[0] == "path"]
    if paths != [["path", TARGETS[path.name]]]:
        raise ValueError("unexpected lab executable")
    return {**fields, "version": VERSION, "sha256": digest(path)}


def inspect_pair(directory, revision, *, pins=None):
    if pins is not None:
        verify_files(directory, pins)
    compiler = go_version()
    if not re.fullmatch(r"go version " + re.escape(VERSION) + r" [a-z0-9]+/[a-z0-9]+", compiler):
        raise ValueError("unexpected host compiler")
    pair = {tool: inspect(directory / tool, revision) for tool in TARGETS}
    if pins is not None and {tool: fields["sha256"] for tool, fields in pair.items()} != pins:
        raise ValueError("tools changed during build inspection")
    return pair, compiler


def write_receipt(path, pair):
    with path.open("x") as out:
        print(json.dumps(pair, sort_keys=True, indent=2), file=out)


def read_receipt(path):
    def unique(items):
        fields = dict(items)
        if len(fields) != len(items):
            raise ValueError("ambiguous pressure receipt")
        return fields

    if path.is_symlink() or not path.is_file():
        raise ValueError(f"expected a regular {path.name}")
    data = json.loads(path.read_text(), object_pairs_hook=unique)
    if not isinstance(data, dict):
        raise ValueError("expected a pressure receipt")
    return data


def confirm_instrument(root, report, instrument):
    if instrument is None:
        if "instrument_cost" in report:
            raise ValueError("unexpected instrument comparison")
        return
    variant, reader = instrument
    selection = {"variant": variant, "reader": reader}
    engine = {"version": 1, "variant": variant, "stream": variant in ("stream", "both"),
              "tls": variant in ("tls", "both")}
    expected = {**selection, "engine": engine}
    if (read_receipt(root / "isolation.json").get("instrument_cost") != selection
            or json.dumps(report.get("instrument_cost"), sort_keys=True) != json.dumps(expected, sort_keys=True)
            or "upload_diagnostic" in report):
        raise ValueError("unconfirmed isolated instrument selection")


def recheck(root, directory, revision, compiler, pins, *, success, instrument=None):
    """Keep the pending receipt on failures, even if the guest reported success."""
    pair, current = inspect_pair(directory, revision, pins=pins)
    pending = root / PENDING
    if current != compiler or read_receipt(pending) != pair:
        raise ValueError("pressure build changed during collection")
    if not success:
        return
    report = read_receipt(root / "run.json")
    environment = report.get("environment")
    declared = environment.get("declared_vm") if isinstance(environment, dict) else None
    if (not isinstance(declared, dict) or report.get("status") != "collected"
            or report.get("edge_sha256") != pins["edge"]
            or report.get("client_sha256") != pins["resource-client"]
            or declared.get("LAB_REVISION") != revision or declared.get("LAB_GO_VERSION") != compiler):
        raise ValueError("unconfirmed guest tool or compiler identity")
    confirm_instrument(root, report, instrument)
    write_receipt(root / "queue-build.json", pair)
    pending.unlink()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("revision")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--receipt", type=Path, help="preflight both external pins and write a pending receipt")
    mode.add_argument("--recheck", type=Path, help="check the tools and collection in this result directory")
    parser.add_argument("--compiler")
    parser.add_argument("--collector-status", type=int)
    args = parser.parse_args()
    if args.recheck:
        if not args.compiler or args.collector_status is None:
            parser.error("--recheck needs --compiler and --collector-status")
        recheck(args.recheck, args.directory, args.revision, args.compiler, required_pins(),
                success=args.collector_status == 0)
        raise SystemExit(args.collector_status)
    else:
        pins = required_pins() if args.receipt else None
        pair, compiler = inspect_pair(args.directory, args.revision, pins=pins)
        if args.receipt:
            write_receipt(args.receipt, pair)
            print(compiler)
        else:
            print(json.dumps(pair, sort_keys=True, indent=2))
