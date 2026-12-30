"""Build from three source files and run in a fresh isolated interpreter."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from zipfile import ZipFile

import pytest

ROOT = Path(__file__).resolve().parents[1]
SOURCES = Path("scripts/transport-consumer")
HELPER = Path("app_engine/transport.py")


def invoke(cwd: Path, *args, expected=0):
    command = [sys.executable, "-I", "-B", *args]
    child = subprocess.run(command, cwd=cwd, timeout=30, text=True, capture_output=True, check=False)
    assert child.returncode == expected and not child.stderr, child.stdout
    assert len(child.stdout.splitlines()) == 1
    return json.loads(child.stdout)


@pytest.fixture
def standalone(tmp_path):
    root = tmp_path / "source"
    for name in (SOURCES / "build.py", SOURCES / "consumer.py", HELPER):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, root / name)
    return root


def test_build_is_byte_reproducible_from_only_public_helper(standalone, tmp_path):
    first = tmp_path / "first.pyz"
    second = tmp_path / "second.pyz"
    receipt = invoke(tmp_path, ROOT / SOURCES / "build.py", first)
    assert invoke(tmp_path, standalone / SOURCES / "build.py", second) == receipt
    assert first.read_bytes() == second.read_bytes()
    assert receipt["status"] == "BUILT" and receipt["test_id"] == "Q-L02"
    for item, path in (("builder", SOURCES / "build.py"), ("consumer", SOURCES / "consumer.py"),
                       ("transport", HELPER), ("artifact", first)):
        assert receipt[item + "_sha256"] == sha256((ROOT / path).read_bytes()).hexdigest()
    with ZipFile(first) as archive:
        assert sorted(archive.namelist()) == ["__main__.py", "app_engine/__init__.py", "app_engine/transport.py"]
        assert archive.read("__main__.py") == (ROOT / SOURCES / "consumer.py").read_bytes()
        assert archive.read("app_engine/__init__.py") == b""
        assert archive.read(HELPER.as_posix()) == (ROOT / HELPER).read_bytes()


def test_incompatible_producer_is_refused_at_startup(standalone, tmp_path):
    with (standalone / HELPER).open("ab") as helper:
        # Even an unavailable platform event loop cannot obscure a version refusal.
        helper.write(b'\nVERSION = "2.0"\nimport asyncio\nasyncio.run = None\n')
    built = invoke(tmp_path, standalone / SOURCES / "build.py", "incompatible.pyz")
    result = invoke(tmp_path, "incompatible.pyz", expected=1)
    assert result == {"status": "FAIL", "check": "version", "test_id": "Q-L02",
                      "artifact_sha256": built["artifact_sha256"]}


def test_build_failure_leaves_no_archive_and_never_replaces_an_existing_one(standalone, tmp_path):
    target = tmp_path / "consumer.pyz"
    builder = standalone / SOURCES / "build.py"
    script = standalone / SOURCES / "consumer.py"
    good = script.read_bytes()
    script.write_text("def incomplete(")

    def fail_build():
        done = subprocess.run([sys.executable, "-I", "-B", builder, target], timeout=10, capture_output=True)
        assert done.returncode != 0

    fail_build()
    assert not target.exists()
    script.write_bytes(good)
    invoke(tmp_path, builder, target)
    previous = target.read_bytes()
    fail_build()
    assert target.read_bytes() == previous


@pytest.mark.skipif(os.name != "posix" or not hasattr(socket, "AF_UNIX"), reason="private Unix IPC required")
def test_private_http_consumer_round_trip_and_cancellation(standalone, tmp_path):
    work = tmp_path / ("long-checkout-" * 8)
    work.mkdir()
    built = invoke(work, standalone / SOURCES / "build.py", "consumer.pyz")
    shutil.rmtree(standalone)
    report = invoke(work, "consumer.pyz")
    assert list(work.iterdir()) == [work / "consumer.pyz"]
    assert report["status"] == "PASS" and report["test_id"] == "Q-L02"
    assert report["artifact_sha256"] == built["artifact_sha256"]
    assert report["interface"] == "1.0" and report["ipc"] == "unix"
    assert report["context"] == {
        "absent": "none", "additive": "accepted", "unknown_major": "UnsupportedContextVersion",
        "malformed": "InvalidTransportContext", "duplicate": "refused_before_dispatch",
    }
    assert report["distinct_correlated_ids"] == 5 and report["transport_identity"] == "absent"
    assert report["closed_after_first_event"]
    assert report["cancelled_producers"] == report["cleanups"] == 1
    assert report["lifespan"] == ["started", "closed"]
    assert report["remaining_connections"] == report["remaining_server_tasks"] == 0
    records = report["exchanges"]
    assert [(event["role"], event["status"], event["outcome"], event["active"]) for event in records] == [
        ("refusal", 403, "terminal_send_returned", 1),
        ("initial", 200, "terminal_send_returned", 1),
        ("sibling", 200, "terminal_send_returned", 2),
        ("stream", 200, "peer_lost", 1),
        ("followup", 200, "terminal_send_returned", 1),
    ]
    assert [event["request_bytes"] for event in records] == [0, 15, 15, 0, 15]
    assert [event["response_bytes"] for event in records[1:]] == [13, 13, 13, 13]
    assert all(key not in json.dumps(report) for key in ("Bearer", "request_id", "untrusted", "data: ready"))
