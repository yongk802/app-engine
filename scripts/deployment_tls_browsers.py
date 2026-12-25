"""Desktop browser parity probes with an isolated browser trust store."""

from __future__ import annotations

import json
import logging
import os
import re
import socket
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright
from websocket import create_connection


def prepare_trust(profile: Path, ca: Path | None) -> None:
    profile.mkdir(parents=True)
    if ca is None:
        return
    database = f"sql:{profile}"
    subprocess.run(["certutil", "-N", "-d", database, "--empty-password"], check=True, capture_output=True)
    subprocess.run(
        ["certutil", "-A", "-d", database, "-n", "App Engine TLS lab", "-t", "C,,", "-i", ca],
        check=True, capture_output=True,
    )


def quic_diagnostics(netlog: Path) -> dict:
    data = json.loads(netlog.read_text())
    quic_sources = {
        key for name, key in data["constants"]["logSourceType"].items() if name.startswith("QUIC_SESSION")
    }
    params = [
        event.get("params", {}) for event in data["events"] if event["source"]["type"] in quic_sources
    ]
    return {
        "quic_net_errors": sorted({
            item["net_error"] for item in params if isinstance(item.get("net_error"), int)
        }),
        "quic_certificate_unknown_alert": any(
            "certificate unknown" in str(item.get("details", "")).lower() for item in params
        ),
    }


@contextmanager
def chromium_browser(root, ca, *, quic_origin=None):
    home = root / "chromium-home"
    prepare_trust(home / ".pki/nssdb", ca)
    env = {**os.environ, "HOME": str(home)}
    netlog = root / "chromium-netlog.json"
    args = ["--no-proxy-server", f"--log-net-log={netlog}"]
    if quic_origin is not None:
        args.append(f"--origin-to-force-quic-on={quic_origin}")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path="/usr/bin/chromium", env=env, args=args)
        try:
            yield browser, netlog
        finally:
            browser.close()


def chromium(root, url, ca, *, h3, private_ca_quic=False):
    location = urlsplit(url)
    origin = f"{location.hostname}:{location.port or 443}" if private_ca_quic else None
    with chromium_browser(root, ca, quic_origin=origin) as (browser, netlog):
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
                    "http": metadata["protocol"], "status": response.status, "tls": security["protocol"],
                    "group": security.get("keyExchangeGroup"), "cipher": security["cipher"],
                    "alt_svc": response.headers.get("alt-svc"),
                })
            if metadata["protocol"] == "h3":
                break
            page.wait_for_timeout(350)
        version = browser.version
    if private_ca_quic:
        assert paths[0]["http"] == "h3"
    else:
        assert paths[0]["http"] == "h2" and paths[0]["tls"] == "TLS 1.3"
    return {
        "version": version, "navigations": paths, **quic_diagnostics(netlog),
        "http3_status": ("PASS" if paths[-1]["http"] == "h3" else "BLOCKED") if h3 else "NOT EXPECTED",
    }


class BidiError(RuntimeError):
    pass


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
                    raise BidiError(f"Firefox BiDi {method}: {result.get('error')}: {result.get('message')}")
                return result["result"]


@contextmanager
def firefox_browser(root, ca, *, private_ca_quic=False, quic_test_host=None):
    profile = root / "firefox-profile"
    prepare_trust(profile, ca)
    prefs = ['user_pref("devtools.jsonview.enabled", false);']
    if private_ca_quic:
        prefs.append('user_pref("network.http.http3.disable_when_third_party_roots_found", false);')
    if quic_test_host is not None:
        value = json.dumps(f'{quic_test_host};h3=":443"')
        prefs.append(f'user_pref("network.http.http3.alt-svc-mapping-for-testing", {value});')
    (profile / "user.js").write_text("\n".join(prefs) + "\n")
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
            yield bidi, tab, version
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


def firefox(root, url, ca, *, h3, private_ca_quic=False):
    with firefox_browser(root, ca, private_ca_quic=private_ca_quic) as (bidi, tab, version):
        paths = []
        for attempt in range(12 if h3 else 1):
            bidi.call("browsingContext.navigate", context=tab, url=f"{url}?firefox={attempt}", wait="complete")
            result = bidi.call(
                "script.evaluate", target={"context": tab}, awaitPromise=False,
                expression="""JSON.stringify({
                    name: JSON.parse(document.body.textContent).name,
                    http: performance.getEntriesByType('navigation')[0].nextHopProtocol,
                    status: performance.getEntriesByType('navigation')[0].responseStatus
                })""",
            )
            phase = json.loads(result["result"]["value"])
            assert phase["name"] == "app-engine" and phase["status"] == 200 and phase["http"]
            if not paths or phase != paths[-1]:
                paths.append(phase)
            if phase["http"] == "h3":
                break
            time.sleep(.35)
    assert paths[0]["http"] == "h2"
    return {
        "version": version, "navigation_protocols": [path["http"] for path in paths],
        "navigations": paths,
        "http3_status": ("PASS" if paths[-1]["http"] == "h3" else "BLOCKED") if h3 else "NOT EXPECTED",
    }


def browser_probe(root, url, ca, *, h3, private_ca_quic=False):
    return {
        "chromium": chromium(root, url, ca, h3=h3, private_ca_quic=private_ca_quic),
        "firefox_esr": firefox(root, url, ca, h3=h3, private_ca_quic=private_ca_quic),
    }


def public_browser_probe(root, url, *, h3):
    observations = {}
    for name, probe in (("chromium", chromium), ("firefox_esr", firefox)):
        try:
            observations[name] = probe(root, url, None, h3=h3)
        except Exception as error:
            # Preserve the other browser's evidence and record only diagnostic codes.
            codes = re.findall(r"\b(?:ERR|SEC_ERROR|SSL_ERROR|MOZILLA_PKIX_ERROR|NS_ERROR)_[A-Z0-9_]+\b",
                               str(error))
            logging.warning("Public-chain %s probe blocked (%s)", name, type(error).__name__)
            observations[name] = {
                "http3_status": "BLOCKED",
                "stage": "browser launch, navigation or protocol verification",
                "error_type": type(error).__name__,
                "navigation_errors": sorted(set(codes)),
            }
    return observations


def chromium_reject(root, url, ca, *, mismatch):
    location = urlsplit(url)
    with chromium_browser(root, ca, quic_origin=f"{location.hostname}:{location.port or 443}") as (browser, netlog):
        page = browser.new_page()
        try:
            page.goto(url, timeout=5000)
        except PlaywrightError as error:
            codes = re.findall(r"net::(ERR_[A-Z0-9_]+)", str(error))
        else:
            raise AssertionError("Chromium accepted an invalid identity")
    expected = "ERR_CERT_COMMON_NAME_INVALID" if mismatch else "ERR_CERT_AUTHORITY_INVALID"
    diagnostics = quic_diagnostics(netlog)
    assert expected in codes or (
        "ERR_QUIC_PROTOCOL_ERROR" in codes and diagnostics["quic_certificate_unknown_alert"]
    ), (codes, diagnostics)
    return {"refused": True, "navigation_errors": sorted(set(codes)), **diagnostics}


def firefox_reject(root, url, ca, *, mismatch):
    with firefox_browser(root, ca, private_ca_quic=True, quic_test_host=urlsplit(url).hostname) as (bidi, tab, _):
        try:
            bidi.call("browsingContext.navigate", context=tab, url=url, wait="complete")
        except BidiError as error:
            message = str(error)
        else:
            raise AssertionError("Firefox accepted an invalid identity")
    codes = re.findall(r"(?:SEC_ERROR|SSL_ERROR|MOZILLA_PKIX_ERROR|NS_ERROR)_[A-Z0-9_]+", message)
    expected = "SSL_ERROR_BAD_CERT_DOMAIN" if mismatch else "SEC_ERROR_UNKNOWN_ISSUER"
    assert expected in codes, message
    return {"refused": True, "navigation_error_codes": sorted(set(codes))}


def probe_private_ca_quic(root, url, ca, wrong_host):
    results = browser_probe(root / "trusted", url, ca, h3=True, private_ca_quic=True)
    assert all(browser["http3_status"] == "PASS" for browser in results.values()), results
    good = urlsplit(url)
    wrong = urlunsplit(good._replace(netloc=wrong_host))
    results["rejections"] = {
        "chromium": {
            "untrusted_issuer": chromium_reject(root / "chromium-untrusted", url, None, mismatch=False),
            "wrong_hostname": chromium_reject(root / "chromium-wrong-name", wrong, ca, mismatch=True),
        },
        "firefox_esr": {
            "untrusted_issuer": firefox_reject(root / "firefox-untrusted", url, None, mismatch=False),
            "wrong_hostname": firefox_reject(root / "firefox-wrong-name", wrong, ca, mismatch=True),
        },
    }
    return results
