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


def check():
    from app_engine.__main__ import _engine_paths

    prefix = Path(sys.prefix).resolve()
    if not sys.flags.isolated or prefix == Path(sys.base_prefix).resolve():
        raise ValueError("isolated virtual environment required")
    engine, assets = _engine_paths()
    if assets != prefix or not engine.is_relative_to(prefix):
        raise ValueError("launcher does not resolve data files in the fresh environment")
    installed = Path(importlib.util.find_spec("app_engine").origin).resolve()
    if installed != engine.parent / "app_engine/__init__.py":
        raise ValueError("different package roots")
    checked, files = {}, {}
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
            if entry.hash is None:
                if path.name == "RECORD" or path.suffix == ".pyc":
                    continue
                raise ValueError("unhashed package file")
            raw = path.read_bytes()
            digest = hashlib.sha256(raw)
            stamp = base64.urlsafe_b64encode(digest.digest()).decode().rstrip("=")
            if entry.hash.mode != "sha256" or entry.hash.value != stamp or entry.size != len(raw):
                raise ValueError("installed bytes differ from RECORD")
            count += 1
            if name == "app-engine":
                if path == engine or path.is_relative_to(installed.parent):
                    files[path.relative_to(engine.parent).as_posix()] = digest.hexdigest()
                elif path.name in {"launcher.html", "app.schema.json", "model-registry.json", "tutors.json"}:
                    files[path.relative_to(prefix).as_posix()] = digest.hexdigest()
        if not count:
            raise ValueError("empty RECORD")
        checked[name] = {"version": dist.version, "hashed_files": count}
    return {"distributions": checked, "installed": files}


if __name__ == "__main__":
    print(json.dumps(check(), sort_keys=True))
