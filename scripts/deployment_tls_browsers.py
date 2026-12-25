"""Desktop browser parity probes with an isolated browser trust store."""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import time
from pathlib import Path

from playwright.sync_api import sync_playwright
from websocket import create_connection


def install_ca(profile: Path, ca: Path) -> None:
    profile.mkdir(parents=True)
    database = f"sql:{profile}"
    subprocess.run(["certutil", "-N", "-d", database, "--empty-password"], check=True, capture_output=True)
    subprocess.run(
        ["certutil", "-A", "-d", database, "-n", "App Engine TLS lab", "-t", "C,,", "-i", ca],
        check=True, capture_output=True,
    )


def quic_errors(netlog: Path) -> list[int]:
    data = json.loads(netlog.read_text())
    quic_sources = {
        key for name, key in data["constants"]["logSourceType"].items() if name.startswith("QUIC_SESSION")
    }
    return sorted({
        event["params"]["net_error"] for event in data["events"]
        if event["source"]["type"] in quic_sources
        and isinstance(event.get("params", {}).get("net_error"), int)
    })


def chromium(root, url, ca, *, h3):
    home = root / "chromium-home"
    install_ca(home / ".pki/nssdb", ca)
    env = {**os.environ, "HOME": str(home)}
    netlog = root / "chromium-netlog.json"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path="/usr/bin/chromium", env=env,
            args=["--no-proxy-server", f"--log-net-log={netlog}"],
        )
        try:
            page = browser.new_page()
            session = page.context.new_cdp_session(page)
            session.send("Network.enable")
            session.send("Network.setCacheDisabled", {"cacheDisabled": True})
            received = {}
            session.on("Network.responseReceived", lambda event: received.update({
                event["response"]["url"]: event["response"],
            }))
            paths = []
            for attempt in range(12 if h3 else 1):
                address = f"{url}?chromium={attempt}"
                response = page.goto(address, timeout=5000)
                assert response.status == 200 and response.json()["name"] == "app-engine"
                metadata = received[address]
                if not paths or metadata["protocol"] != paths[-1]["http"]:
                    security = metadata["securityDetails"]
                    paths.append({
                        "http": metadata["protocol"], "tls": security["protocol"],
                        "group": security.get("keyExchangeGroup"), "cipher": security["cipher"],
                        "alt_svc": response.headers.get("alt-svc"),
                    })
                if metadata["protocol"] == "h3":
                    break
                page.wait_for_timeout(350)
            version = browser.version
        finally:
            browser.close()
    assert paths[0]["http"] == "h2" and paths[0]["tls"] == "TLS 1.3"
    return {
        "version": version, "navigations": paths, "quic_net_errors": quic_errors(netlog),
        "http3_status": ("PASS" if paths[-1]["http"] == "h3" else "BLOCKED") if h3 else "NOT EXPECTED",
    }


class Bidi:
    def __init__(self, url):
        self.connection = create_connection(url, timeout=8, suppress_origin=True)
        self.sequence = 0

    def call(self, method, **params):
        self.sequence += 1
        self.connection.send(json.dumps({"id": self.sequence, "method": method, "params": params}))
        while True:
            result = json.loads(self.connection.recv())
            if result.get("id") == self.sequence:
                if result.get("type") == "error":
                    raise RuntimeError(f"Firefox BiDi {method} failed: {result.get('error')}")
                return result["result"]


def firefox(root, url, ca, *, h3):
    profile = root / "firefox-profile"
    install_ca(profile, ca)
    (profile / "user.js").write_text('user_pref("devtools.jsonview.enabled", false);\n')
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    log_path = root / "firefox.log"
    env = {**os.environ, "HOME": str(profile)}
    with log_path.open("w+") as log:
        browser = subprocess.Popen(
            ["/usr/bin/firefox-esr", "--headless", "--no-remote", "--profile", profile,
             "--remote-debugging-port", str(port), "about:blank"],
            env=env, stdout=log, stderr=subprocess.STDOUT,
        )
        bidi = None
        try:
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline and browser.poll() is None:
                log.seek(0)
                match = re.search(r"WebDriver BiDi listening on (ws://127\.0\.0\.1:\d+)", log.read())
                if match:
                    bidi = Bidi(match[1] + "/session")
                    break
                time.sleep(.1)
            if bidi is None:
                raise RuntimeError("Firefox did not expose its disposable BiDi session")
            version = bidi.call("session.new", capabilities={})["capabilities"]["browserVersion"]
            tab = bidi.call("browsingContext.getTree")["contexts"][0]["context"]
            paths = []
            for attempt in range(12 if h3 else 1):
                bidi.call("browsingContext.navigate", context=tab, url=f"{url}?firefox={attempt}", wait="complete")
                result = bidi.call(
                    "script.evaluate", target={"context": tab}, awaitPromise=False,
                    expression="""JSON.stringify({
                        name: JSON.parse(document.body.textContent).name,
                        http: performance.getEntriesByType('navigation')[0].nextHopProtocol
                    })""",
                )
                phase = json.loads(result["result"]["value"])
                assert phase["name"] == "app-engine" and phase["http"]
                if not paths or phase["http"] != paths[-1]:
                    paths.append(phase["http"])
                if phase["http"] == "h3":
                    break
                time.sleep(.35)
            assert paths[0] == "h2"
            return {
                "version": version, "navigation_protocols": paths,
                "http3_status": ("PASS" if paths[-1] == "h3" else "BLOCKED") if h3 else "NOT EXPECTED",
            }
        finally:
            if bidi is not None:
                bidi.connection.close()
            if browser.poll() is None:
                browser.terminate()
                try:
                    browser.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    browser.kill()
                    browser.wait(timeout=3)


def browser_probe(root, url, ca, *, h3):
    return {
        "chromium": chromium(root, url, ca, h3=h3),
        "firefox_esr": firefox(root, url, ca, h3=h3),
    }
