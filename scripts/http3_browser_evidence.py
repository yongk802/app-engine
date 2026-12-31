"""Check every browser lane and export only bounded public lab measurements."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys

LIMIT = 1 << 20
PUBLIC = "Debian public CA bundle and each browser's default trust store"
MODES = ("conventional", "compatibility", "hybrid-required")
BROWSERS = ("chromium", "firefox_esr")


def require(condition):
    if not condition:
        raise ValueError("incomplete browser evidence")


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def reject(_):
    raise ValueError("invalid number")


def decode(raw):
    require(0 < len(raw) <= LIMIT)
    result = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=reject)
    require(type(result) is dict)
    return result


def observation(browser, item, mode):
    conventional = mode == "conventional"
    expected = ["h2"] if conventional else ["h2", "h3"]
    status = "NOT EXPECTED" if conventional else "PASS"
    require(type(item) is dict and item.get("http3_status") == status)
    require("error_type" not in item and not item.get("navigation_errors"))
    version = item.get("version")
    require(isinstance(version, str) and re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6}){1,4}", version))
    navigation = item.get("navigations")
    require(type(navigation) is list and len(navigation) == len(expected))
    if browser == "firefox_esr":
        require(item.get("navigation_protocols") == expected)
    path = []
    for row, protocol in zip(navigation, expected):
        require(type(row) is dict and row.get("http") == protocol
                and type(row.get("status")) is int and row["status"] == 200)
        point = {"http": protocol, "status": 200}
        if browser == "chromium":
            tls = "TLS 1.3" if protocol == "h2" else "QUIC"
            group, cipher = row.get("group"), row.get("cipher")
            require(row.get("tls") == tls and cipher in ("AES_128_GCM", "AES_256_GCM", "CHACHA20_POLY1305"))
            require(group in ("X25519MLKEM768", "X25519", "P-256", "P-384", "P-521", None))
            if mode == "hybrid-required":
                require(group == "X25519MLKEM768")
            point.update(tls=tls, group=group, cipher=cipher)
        else:
            require(row.get("name") == "app-engine")
        path.append(point)
    return {"http3_status": status, "version": version, "path": path, "errors": [], "error_type": None}


def lanes(data):
    require(type(data) is dict and set(data) == set(MODES))
    safe = {}
    for mode in MODES:
        lane = data[mode]
        require(type(lane) is dict and "error_type" not in lane and lane.get("status", "PASS") == "PASS")
        require(lane.get("debian_curl") == ["200 1.1", "200 2"])
        clients = lane.get("browsers")
        require(type(clients) is dict and set(clients) == set(BROWSERS))
        safe[mode] = {"fallback_200": True, "error": None,
                      **{key: observation(key, clients[key], mode) for key in BROWSERS}}
    return safe


def valid_lanes(data):
    try:
        lanes(data)
    except ValueError:
        return False
    return True


def export(raw, host, package_bytes, pin):
    require(hashlib.sha256(package_bytes).hexdigest() == pin)
    package = decode(package_bytes)
    require(package.get("schema") == "app-engine.artifacts.v1" and package.get("status") == "PASS")
    require(package.get("release") == "BLOCKED" and package.get("go_default") is False)
    require(package.get("tools", {}).get("go") == "go1.27.5")
    source = package.get("source")
    require(isinstance(source, str) and re.fullmatch("[a-f0-9]{40}", source))
    binary = package["edges"]["linux-arm64"]
    require(binary["status"] == "BUILT" and re.fullmatch("[a-f0-9]{64}", binary["sha256"]))
    require(raw.get("edge_sha256") == binary["sha256"] and raw.get("architecture") == "aarch64")
    cert = raw.get("browser_certificate")
    require(host and type(cert) is dict and cert.get("hostname") == host and cert.get("trust") == PUBLIC)
    require(raw.get("public_chain_default_browser_http3") == "PASS")
    return {"schema": "app-engine.public-browser.v2", "status": "PASS", "go_default": False,
            "release": "BLOCKED", "architecture": "aarch64", "source": source,
            "package_receipt_sha256": pin, "edge_sha256": binary["sha256"], "go": "1.27.5",
            "default_browser_trust": True, "public_certificate_preflight": True,
            "lanes": lanes(raw.get("lanes"))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--proof", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    options = parser.parse_args()
    try:
        with options.proof.open("rb") as stream:
            package = stream.read(LIMIT + 1)
        data = decode(sys.stdin.buffer.read(LIMIT + 1))
        result = export(data, os.environ.get("LAB_BROWSER_HOST"), package, options.sha256)
    except (OSError, ValueError, TypeError, AttributeError, RecursionError, KeyError):
        result = {"status": "BLOCKED", "release": "BLOCKED", "go_default": False}
    print(json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False))
    return int(result["status"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
