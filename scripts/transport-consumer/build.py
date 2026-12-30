"""Build the Q-L02 fixture offline. No installer, runtime or service needed."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo

HERE = Path(__file__).resolve().parent


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New path for the Python zip application")
    output = parser.parse_args().output
    helper = (HERE.parents[1] / "app_engine/transport.py").read_bytes()
    consumer = (HERE / "consumer.py").read_bytes()
    # Preserve the public import path without shipping App Engine's package
    # initializer, which re-exports the separate application contracts.
    files = (("__main__.py", consumer), ("app_engine/__init__.py", b""), ("app_engine/transport.py", helper))
    for name, source in files:
        compile(source, name, "exec")
    # Link a complete file exclusively. No partial output or destructive
    # replacement, even if a second build claims the name during assembly.
    with TemporaryDirectory(dir=output.parent) as temporary:
        archive_path = Path(temporary) / "standalone.pyz"
        with ZipFile(archive_path, "x") as archive:
            for name, source in files:
                entry = ZipInfo(name)  # Fixed epoch, stored bytes, no host timestamps.
                entry.create_system = 3
                entry.external_attr = 0o100644 << 16
                archive.writestr(entry, source)
        digest = sha256(archive_path.read_bytes()).hexdigest()
        os.link(archive_path, output)
    print(json.dumps({
        "test_id": "Q-L02", "status": "BUILT",
        "builder_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "consumer_sha256": sha256(consumer).hexdigest(),
        "transport_sha256": sha256(helper).hexdigest(),
        "artifact_sha256": digest,
    }, sort_keys=True))


if __name__ == "__main__":
    main()
