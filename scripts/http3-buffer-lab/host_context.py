"""Optional macOS scheduling context for one networkless memory run, outside the VM."""
import argparse
import json
import re
import subprocess
import time
from pathlib import Path


def capture():
    start = time.time_ns()
    stats = subprocess.check_output(["vm_stat"], text=True)
    fields = dict(re.findall(r"^([^:]+):\s+(\d+)\.$", stats, re.MULTILINE))
    page = re.search(r"page size of (\d+) bytes", stats)
    load = subprocess.check_output(["sysctl", "-n", "vm.loadavg"], text=True)
    return {
        "start_ns": start, "end_ns": time.time_ns(),
        "page_bytes": int(page[1]), "one_minute_load": float(load.split()[1]),
        "swap_ins": int(fields["Swapins"]), "swap_outs": int(fields["Swapouts"]),
        "compressed_pages": int(fields["Pages occupied by compressor"]),
        "free_pages": int(fields["Pages free"]),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result_directory", type=Path)
    args = parser.parse_args()
    if not args.result_directory.is_dir():
        parser.error("expected a new output directory for the current trial")
    stop = time.monotonic() + 2250
    while not (args.result_directory / "run.json").exists() and time.monotonic() < stop:
        print(json.dumps(capture(), separators=(",", ":")), flush=True)
        time.sleep(10)
