"""Validate pinned Linux build metadata before opening the local lab."""

import argparse
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

VERSION = "go1.27.5"
TARGETS = {"edge": "app-engine-http3-edge", "resource-client": "app-engine-http3-edge/cmd/resource-client"}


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
    if not header.endswith(" " + VERSION):
        raise ValueError("unexpected Go version")
    observed = {}
    for line in lines:
        parts = line.split()
        if len(parts) != 2 or parts[0] != "build":
            continue
        key, _, value = parts[1].partition("=")
        if key in fields:
            if key in observed:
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
    if output.splitlines()[1].split() != ["path", TARGETS[path.name]]:
        raise ValueError("unexpected lab executable")
    return {**fields, "version": VERSION, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def inspect_pair(directory, revision):
    compiler = go_version()
    if not re.fullmatch(r"go version " + re.escape(VERSION) + r" [a-z0-9]+/[a-z0-9]+", compiler):
        raise ValueError("unexpected host compiler")
    return {tool: inspect(directory / tool, revision) for tool in TARGETS}, compiler


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("revision")
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    pair, compiler = inspect_pair(args.directory, args.revision)
    data = json.dumps(pair, sort_keys=True, indent=2)
    if args.receipt:
        with args.receipt.open("x") as out:
            print(data, file=out)
        print(compiler)
    else:
        print(data)
