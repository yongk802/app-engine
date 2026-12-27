"""Validate pinned Linux build metadata before opening the local lab."""

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

VERSION = "go1.27.2"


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


def inspect(path, revision):
    output = subprocess.check_output(["go", "version", "-m", str(path)], text=True)
    fields = checked(output, revision)
    return {**fields, "version": VERSION, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


if __name__ == "__main__":
    directory, commit = Path(sys.argv[1]), sys.argv[2]
    print(json.dumps({tool: inspect(directory / tool, commit) for tool in ("edge", "resource-client")},
                     sort_keys=True, indent=2))
