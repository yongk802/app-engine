"""Continue one registered static run after its independently reviewed pre-arm CPU stop.

Invoke with -I -B from the original, clean measurement worktree. All workload
and grade code is imported from that worktree, including the measurement lock.
The reporting worktree contains only this coordinator and the pinned decision.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
from pathlib import Path
import subprocess
import sys

DRIVER = "4f448d0047cd76d6ec53e9a7f930f4c7dada0b84"
REVIEW = "56610aacdfecf61e436f403bbc8db4e231eae9eb68c7f51dc09a60bd58ccfd00"
DECISION = Path(__file__).resolve().parents[1] / "benchmarks/results/2026-12-30-readiness/static-instrument-12.json"
STOP = 12
END = 21


def require(value):
    if not value:
        raise ValueError("unreviewed static measurement history")


def digest(path):
    require(not path.is_symlink() and path.is_file())
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ruling():
    data = DECISION.read_bytes()
    require(not DECISION.is_symlink() and hashlib.sha256(data).hexdigest() == REVIEW)
    return json.loads(data)


def check_journal(root, decision):
    journal = root / "comparison-12.json.partial"
    require(list(root.glob("*.partial")) == [journal])
    require(journal.is_file() and not journal.is_symlink() and journal.stat().st_size == 0)
    require(digest(journal) == decision["instrument_stop"]["journal_sha256"])


def reviewed_row(row, number, sha, decision):
    """Preserve the on-disk record. Only the grader receives the documented fault view."""
    require(type(number) is int and 1 <= number <= END)
    require(row["schema"] == "app-engine.static-series.v1" and row["control"] is False)
    require(type(row["number"]) is int and row["number"] == number and row["requests"] == 1024)
    require(row["registration_sha256"] == decision["registration_sha256"])
    if number <= STOP:
        require(sha == decision["observed_sha256"][number - 1])
    if number != STOP:
        require(row["status"] == "complete" and "error" not in row and "fault_sha256" not in row)
        return row
    require(set(row) == {"arms", "control", "error", "number", "registration_sha256", "requests",
                         "schema", "started_utc", "status", "wall_ns"})
    require(row["status"] == "stopped" and row["error"] == "ValueError" and row["arms"] == [])
    require(row["wall_ns"] == decision["instrument_stop"]["elapsed_ns"])
    return {**row, "status": "fault", "fault_sha256": REVIEW}


def reviewed_history(lab, root, decision):
    check_journal(root, decision)
    paths = sorted(root.glob("comparison-*.json.gz"))
    require(STOP <= len(paths) <= END)
    rows = []
    for i, path in enumerate(paths, 1):
        require(path.name == f"comparison-{i:02d}.json.gz")
        rows.append(reviewed_row(lab.load(path), i, digest(path), decision))
    return rows


def exercise(lab, options, decision):
    root = options.output
    pin = options.registration_sha256
    require(pin == decision["registration_sha256"] and options.control_sha256 == decision["repeatability_sha256"])
    options.nginx = lab.NGINX.resolve(strict=True)
    options.frozen = lab.inputs(options)
    options.archives = options.frozen["archives"]
    require(options.frozen["runner"] == DRIVER)
    path = root / "registration.json.gz"
    lab.pinned(path, pin)
    plan = lab.load(path)
    require(plan == lab.registration(options.frozen) and len(plan["schedule"]["comparison"]) == 24)
    lab.prerequisite(root, pin, options.control_sha256)
    rows = reviewed_history(lab, root, decision)
    verdict = root / "verdict.json.gz"
    require(not verdict.exists() and not verdict.is_symlink())
    if options.action == "grade":
        require(len(rows) == END and options.attempt is None)
        result = lab._summary(root, pin, rows, False)
        stats = result["summary"]
        require(stats["attempts"] == END and stats["faults"] == [{"number": STOP, "fault_sha256": REVIEW}])
        require(stats["complete_blocks"] == lab.REQUIRED == 20 and not stats["partial"])
        lab.save(verdict, result)
        return {"status": "graded", "sha256": digest(verdict)}
    number = len(rows) + 1
    require(number <= END and number == options.attempt)
    entry = plan["schedule"]["comparison"][number - 1]
    require(entry["number"] == number and entry["seed"] == 20261222 + number)
    if options.action == "check":
        return {"status": "reviewed", "next": number, "review_sha256": REVIEW}
    require(options.action == "comparison")
    path = root / f"comparison-{number:02d}.json.gz"
    ok = lab.capture(path, pin, number, False, options)
    if ok:
        check_journal(root, decision)
    return {"status": "complete" if ok else "stopped", "number": number, "sha256": digest(path)}


def driver(decision):
    root = Path.cwd().resolve()
    require(sys.flags.isolated and sys.dont_write_bytecode and sys.flags.optimize == 0)
    require(subprocess.check_output(["git", "rev-parse", "HEAD"]).decode().strip() == DRIVER)
    require(not subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=all"]))
    scripts = root / "scripts"
    require(digest(scripts / "run_http3_static_reference.py") == decision["coordinator_sha256"])
    require(digest(scripts / "http3_static_cpu.py") == decision["counter_sha256"])
    sys.path.insert(0, str(scripts))
    import run_http3_static_reference as lab
    require(lab.stage.ROOT.resolve() == root and Path(lab.__file__).resolve().parent == scripts)
    return lab


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["check", "comparison", "grade"])
    parser.add_argument("--attempt", type=int)
    for name in ("edge", "proof", "client", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    for name in ("client", "proof", "registration", "control"):
        parser.add_argument("--" + name + "-sha256", required=True)
    options = parser.parse_args()
    os.umask(0o077)
    try:
        decision = ruling()
        lab = driver(decision)
        with lab.locked(options):
            result = exercise(lab, options, decision)
    except Exception as exc:
        logging.error("static review stopped (%s)", type(exc).__name__)
        result = {"status": "stopped", "error": type(exc).__name__}
    print(json.dumps(result, sort_keys=True))
    return int(result["status"] == "stopped")


if __name__ == "__main__":
    raise SystemExit(main())
