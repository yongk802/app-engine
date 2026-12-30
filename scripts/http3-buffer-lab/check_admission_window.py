"""Supplemental wall-clock short-offer test. No sockets, qualification or guest inputs.

Each repetition compares both real schedulers for seven original offers per case.
The first six responses are immediate or held. In held cases only the first
response is targeted for +40 or +140 ms relative to offer seven. Scheduler
emission and actual admission follow response availability. Keep every result.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

from build_short_slot_wait import CLIENT, EDGE, HERE, build

CALLS = {"control": 'r.schedule(l, duration, 100*time.Millisecond, "short", 6)',
         "wait": "r.scheduleShorts(l, duration)"}
CASES = ("open", "release_40ms", "release_140ms")
TEST = HERE / "admission_window_test.go.in"
RESULT = "ADMISSION_WINDOW "


def overlay(root, path, arm):
    """Only add two _test.go files. Leave all existing sources and overlays intact."""
    mapping = json.loads(path.read_text())["Replace"]
    source = Path(mapping[str(CLIENT / "main.go")]).read_text()
    call = CALLS[arm]
    if source.count("workers.Go(func() { " + call + " })") != 1:
        raise ValueError("scheduler call changed")
    entry = f'''package main

import "time"

const admissionArm = "{arm}"

func runAdmissionArm(r *run, l lane, duration time.Duration) {{
    {call}
}}
'''
    for name, content in (("admission_entry_test.go", entry), ("admission_window_test.go", TEST.read_text())):
        if str(CLIENT / name) in mapping or (CLIENT / name).exists():
            raise ValueError("test overlay already exists")
        target = root / (arm + "_" + name)
        target.write_text(content)
        mapping[str(CLIENT / name)] = str(target)
    result = root / (arm + "-window.json")
    result.write_text(json.dumps({"Replace": mapping}))
    return result


def trial(root, path, arm, repetition):
    result = subprocess.run([
        "go", "test", "-mod=readonly", "-p", "1", "-count=1", "-timeout=12s",
        "-run", "^TestAdmissionWindow$", "-v", "-modfile", root/"lab.mod", "-overlay", path,
        "./cmd/resource-client",
    ], cwd=EDGE, capture_output=True, text=True, timeout=75)
    rows = [json.loads(line.split(RESULT, 1)[1]) for line in result.stdout.splitlines() if RESULT in line]
    complete = [row["case"] for row in rows] == list(CASES) and all(
        row["arm"] == arm and len(row["relative_ns"]) == 7 for row in rows)
    passed = complete and result.returncode == 0 and not any(row["faults"] for row in rows)
    return {"repetition": repetition, "arm": arm, "cases": rows, "complete": complete, "passed": passed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repetitions", type=int, choices=range(1, 4), default=1)
    args = parser.parse_args()
    sdk = Path.home() / "sdk/go1.27.5/bin"
    os.umask(0o077)
    os.environ.update(PATH=f"{sdk}:{os.environ['PATH']}", GOENV="off", GOFLAGS="", GOMAXPROCS="1",
                      GOTOOLCHAIN="local", GOPROXY="off", GOSUMDB="off", GOWORK="off", CGO_ENABLED="0")
    report = {"schema": "app-engine.admission-window.v1", "scope": "in_memory_roundtripper",
              "live_h2_h3": False, "qualification": "INELIGIBLE", "release": "BLOCKED", "go_default": False,
              "period_ns": 100_000_000, "slots": 6, "repetitions": args.repetitions, "trials": [],
              "status": "BLOCKED", "phase": "build"}
    try:
        if not (sdk/"go").is_file() or not os.access(sdk/"go", os.X_OK):
            raise ValueError("expected local Go 1.27.5")
        report["revision"] = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=EDGE, text=True).strip()
        report["clean_source"] = not subprocess.check_output(
            ["git", "--no-optional-locks", "status", "--porcelain"], cwd=EDGE)
        report["test_sha256"] = hashlib.sha256(TEST.read_bytes()).hexdigest()
        report["runner_sha256"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory(prefix="admission-window-") as scratch:
            root = Path(scratch).resolve()/"lab"
            variant = build(root)  # verifies Go 1.27.5 and quic-go v0.67.0
            paths = {"control": overlay(root, root/"overlay.json", "control"),
                     "wait": overlay(root, variant, "wait")}
            report.update(go="go1.27.5", phase="run", status="FAIL")
            for i in range(args.repetitions):
                for arm in reversed(paths) if i % 2 else paths:
                    report["trials"].append(trial(root, paths[arm], arm, i+1))
        report.update(phase="complete", removed=not root.exists())
        if report["removed"] and all(row["passed"] for row in report["trials"]):
            report["status"] = "PASS"
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        report["incomplete"] = True
    print(json.dumps(report, separators=(",", ":")))
    return int(report["status"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
