"""Inspect a freshly installed wheel in isolated mode without importing engine.py."""
from __future__ import annotations

import base64
import hashlib
import importlib.metadata as metadata
import importlib.util
import json
from pathlib import Path
import re
import sys


def check_library(lib, recorded):
    for path in lib.rglob("*"):
        if path.is_symlink() or (not path.is_dir() and path not in recorded):
            raise ValueError("unrecorded library content")


def app_member(path, lib, prefix):
    if path == lib / "engine.py" or path.is_relative_to(lib / "app_engine"):
        return path.relative_to(lib).as_posix()
    relative = path.relative_to(prefix).as_posix()
    if relative in {"launcher.html", "app.schema.json", "model-registry.json", "knowledge/tutors.json"}:
        return relative
    if relative in {"bin/app-engine", "bin/app-engine-manifest", "bin/app-engine-players", "bin/app-engine-review"}:
        return None
    if path.is_relative_to(lib / "app_engine-0.3.6.dist-info"):
        return None
    raise ValueError("unexpected app distribution member")


def check():
    from app_engine.__main__ import _engine_paths

    prefix = Path(sys.prefix).resolve()
    if not sys.flags.isolated or prefix == Path(sys.base_prefix).resolve():
        raise ValueError("isolated virtual environment required")
    engine, assets = _engine_paths()
    if assets.resolve() != prefix or not engine.is_relative_to(prefix):
        raise ValueError("launcher does not resolve data files in the fresh environment")
    installed = Path(importlib.util.find_spec("app_engine").origin).resolve()
    if installed != engine.parent / "app_engine/__init__.py":
        raise ValueError("different package roots")
    checked, files = {}, {}
    recorded = set()
    for dist in metadata.distributions():
        name = dist.metadata["Name"].lower().replace("_", "-")
        if (not re.fullmatch("[a-z0-9.-]{1,64}", name) or name in checked or not dist.files
                or not re.fullmatch(r"[a-zA-Z0-9.+-]{1,64}", dist.version)):
            raise ValueError("unexpected distribution")
        count = 0
        for entry in dist.files:
            path = Path(entry.locate()).resolve(strict=True)
            if not path.is_relative_to(prefix) or not path.is_file():
                raise ValueError("RECORD path outside install")
            if path in recorded:
                raise ValueError("duplicate package ownership")
            recorded.add(path)
            member = app_member(path, engine.parent, prefix) if name == "app-engine" else None
            if entry.hash is None:
                if path.name == "RECORD" and path.parent.name.endswith(".dist-info"):
                    continue
                raise ValueError("unhashed package file")
            raw = path.read_bytes()
            digest = hashlib.sha256(raw)
            stamp = base64.urlsafe_b64encode(digest.digest()).decode().rstrip("=")
            if entry.hash.mode != "sha256" or entry.hash.value != stamp or entry.size != len(raw):
                raise ValueError("installed bytes differ from RECORD")
            count += 1
            if member:
                files[member] = digest.hexdigest()
        if not count:
            raise ValueError("empty RECORD")
        checked[name] = {"version": dist.version, "hashed_files": count}
    check_library(engine.parent, recorded)
    return {"distributions": checked, "installed": files}


if __name__ == "__main__":
    print(json.dumps(check(), sort_keys=True))
