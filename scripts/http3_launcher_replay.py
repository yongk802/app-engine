"""Authenticated Chromium smoke check inside the isolated TLS test image only."""
from __future__ import annotations

import base64
from contextlib import contextmanager, ExitStack
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory

ROLES = {"owner": ["browser-notes", "owner-only"], "player": ["browser-notes"]}
MODES = ("conventional", "advertised", "tcp_only")


def require(condition):
    if not condition:
        raise ValueError("launcher check failed")


def check_guest(host):
    require({name for _, name in socket.if_nameindex()} == {"lo"} and Path("/.dockerenv").is_file())
    require(Path.cwd() == Path("/repo") and os.statvfs("/repo").f_flag & os.ST_RDONLY)
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    require(len(host) <= 253 and re.fullmatch(rf"{label}(?:\.{label})+", host))
    for name in (host, "mcp.deployment.test"):
        require({a[4][0] for a in socket.getaddrinfo(name, 443)} == {"127.0.0.1"})


def wire(response, mode):
    require(mode in MODES and response["status"] == 200)
    require(not any(response.get(k) for k in ("fromDiskCache", "fromServiceWorker", "fromPrefetchCache")))
    details, protocol = response["securityDetails"], response["protocol"]
    group, tls = details.get("keyExchangeGroup"), details["protocol"]
    # Chromium labels HTTP/3 security details "QUIC", as in the identity-only probe.
    require(tls == ("QUIC" if protocol == "h3" else "TLS 1.3"))
    require(group in ("X25519MLKEM768", "X25519", "P-256"))
    if mode != "conventional":
        require(group == "X25519MLKEM768")
    advertise = mode == "advertised"
    alts = [v for k, v in response["headers"].items() if k.lower() == "alt-svc"]
    require(alts == (['h3=":443"; ma=60'] if advertise else []))
    require(protocol == "h2" or (protocol == "h3" and advertise))
    return {"protocol": protocol, "tls": tls, "group": group, "status": 200, "advertised": advertise}


def matched(rows, mode):
    return len(rows) == 2 and all(r["protocol"] == ("h3" if mode == "advertised" else "h2") for r in rows)


def catalog(rows, role, host):
    ids = sorted(item["id"] for item in rows)
    require(ids == ROLES[role])
    for item in rows:
        name = item["id"]
        prefix = f"https://{name}.{host}/apps/{name}/#atrium_state_token="
        require(item["url"].startswith(prefix) and len(item["url"]) > len(prefix))
    return ids


def sign_in(page, host, role, secret):
    owner = role == "owner"
    page.goto(f"https://{host}" + ("/admin" if owner else "/sign-in"))
    require(page.evaluate("async () => (await fetch('/api/apps')).status") == 401)
    if owner:
        page.get_by_placeholder("Admin secret").fill(secret)
    else:
        page.get_by_placeholder("Username", exact=True).fill("fixture-player")
        page.get_by_placeholder("Password", exact=True).fill(secret)
    page.get_by_role("button", name="Sign in", exact=True).click()
    page.locator("#applist > button").first.wait_for()
    cookies = [c for c in page.context.cookies() if c["name"] == "app_engine_session"]
    require(len(cookies) == 1 and cookies[0]["secure"] and cookies[0]["httpOnly"])
    require(cookies[0]["domain"] == "." + host)


def inspect_launcher(page, host, row, captures):
    mode, role = row["mode"], row["role"]
    session = page.context.new_cdp_session(page)
    try:
        session.send("Network.enable")
        session.send("Network.setCacheDisabled", {"cacheDisabled": True})
        observed = {}
        app_url = f"https://{host}/api/apps"

        def received(event):
            response = event["response"]
            if response["url"] in (app_url, address):
                observed[response["url"]] = response

        for attempt in range(12 if mode == "advertised" else 1):
            address = f"https://{host}/?launcher={mode}-{attempt}"
            observed.clear()
            if attempt == 0:
                session.on("Network.responseReceived", received)
            with page.expect_response(app_url) as result:
                page.goto(address)
            require(result.value.status == 200 and page.url == address)
            ids = catalog(result.value.json(), role, host)
            for name in ids:
                page.locator(f'#applist > button[data-app-id="{name}"]').wait_for()
            require(page.locator("#applist > button[data-app-id]").count() == len(ids))
            checks = [wire(observed[url], mode) for url in (address, app_url)]
            row["navigations"].append(dict(document=checks[0], catalog=checks[1]))
            if matched(checks, mode):
                break
            page.wait_for_timeout(350)
        else:
            raise ValueError("no matching protocol")
        row["visible_apps"] = len(ids)
        if mode == "advertised":
            # Only the synthetic app buttons. Keep PNGs in private scratch.
            png = page.locator("#applist").screenshot(animations="disabled")
            require(0 < len(png) <= 512 * 1024)
            captures[role] = base64.b64encode(png).decode("ascii")
            row["capture_sha256"] = hashlib.sha256(png).hexdigest()
    finally:
        session.detach()


def sign_out(page, host, role, row):
    path = "/admin" if role == "owner" else "/sign-in"
    target = "/admin/sign-out" if role == "owner" else "/sign-out"
    expected = f"https://{host}{path}"
    action = f"https://{host}{target}"
    navigation = row["sign_out_navigation"] = []

    def observe(response):
        # The original launcher submitted a form. The privacy-preserving
        # client submits via fetch, verifies its redirect and navigates.
        if len(navigation) < 5 and (response.url == action or response.request.is_navigation_request()):
            kind = "submit" if response.url == action else "login" if response.url == expected else "other"
            navigation.append([kind, response.status])

    page.on("response", observe)
    try:
        page.get_by_role("button", name="Sign out", exact=True).click()
        page.wait_for_url(expected)
        require(navigation == [["submit", 303], ["login", 200]])
    finally:
        page.remove_listener("response", observe)
        row["login_page"] = page.url == expected
        row["cookie_retained"] = any(c["name"] == "app_engine_session" for c in page.context.cookies())
    require(page.evaluate("async () => (await fetch('/api/apps')).status") == 401)
    require(not any(c["name"] == "app_engine_session" for c in page.context.cookies()))


@contextmanager
def server(argv, env=None):
    # No URL, account, secret, TLS log or raw subprocess error leaves the guest.
    child = subprocess.Popen(argv, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        yield child
        require(child.poll() is None)
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                status = child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
                raise
            require(status in (0, -15))


def seed(root):
    from app_engine.public_origin import Accounts

    for name in ROLES["owner"]:
        directory = root / "apps" / name
        directory.mkdir(parents=True)
        (directory / "index.html").write_text("<title>Lab fixture</title>")
        (directory / "app.json").write_text(json.dumps({
            "id": name, "label": name.replace("-", " ").title(), "icon": "N",
            "sandbox": "allow-scripts allow-same-origin allow-forms",
        }))
    accounts = Accounts.load(root / "state")
    _, code = accounts.create_player("fixture-player", ROLES["player"])
    password = secrets.token_urlsafe(24)
    _, token = accounts.redeem_invite(code, password)
    accounts.revoke_session(token)
    return {"owner": secrets.token_urlsafe(24), "player": password}


def exercise(report, root, host, browser, captures):
    import verify_http3_deployment_tls as lab

    identity, _ = lab.public_browser_identity(host, Path("/lab-cert"))
    state = root / "state"
    cert, bundle, _ = lab.provision(root, state, browser_cert=identity)
    credentials = seed(root)
    ports = [443, *lab.free_ports(3)]
    report.update(chain_verified=True, stage="start")
    with ExitStack() as contexts:
        pages, errors = {}, []
        for mode in MODES:
            report.update(stage="start", mode=mode)
            go = mode != "conventional"
            flags = dict(browser_host=host, combined=go, strict=go)
            env = lab.engine_env(root, state, ports, cert, bundle, Path("/edge"), **flags)
            env.update(APP_ENGINE_ADMIN_SECRET=credentials["owner"], APP_ENGINE_PUBLIC_APPS=",".join(ROLES["owner"]))
            if mode == "tcp_only":
                del env["APP_ENGINE_NATIVE_HTTP3"], env["APP_ENGINE_HTTP3_ADVERTISE"]
            config, _ = lab.write_nginx(root, ports, cert, bundle, **flags)
            python = "/opt/hybrid-python/bin/python" if go else sys.executable
            nginx = ["nginx", "-p", str(root), "-c", str(config), "-g", "daemon off;"]
            with server([python, "/repo/engine.py"], env) as engine, server(nginx):
                report["stage"] = "ready"
                lab.ready(host, cert[0], engine)
                if mode == "tcp_only":
                    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as check:
                        check.bind(("127.0.0.1", 443))
                    report["udp_free"] = True
                for role in ROLES:
                    row = dict(mode=mode, role=role, navigations=[], reused=mode == "tcp_only")
                    report["checks"].append(row)
                    if mode != "tcp_only":
                        context = browser.new_context()
                        contexts.callback(context.close)
                        page = pages[role] = context.new_page()
                        page.set_default_timeout(10000)
                        page.on("pageerror", lambda _: errors.append(True))
                        report["stage"] = "sign_in"
                        sign_in(page, host, role, credentials[role])
                        row["secure_cookie"] = True
                    report["stage"] = "launcher"
                    inspect_launcher(pages[role], host, row, captures)
                    if mode != "advertised":
                        report["stage"] = "sign_out"
                        sign_out(pages[role], host, role, row)
                        row["after_sign_out"] = 401
                    require(not errors)
                if mode != "advertised":
                    contexts.close()
                    pages.clear()
                report["stage"] = "shutdown"
    require(not errors)


def main():
    report = {"schema": "http3-launcher.v1", "status": "BLOCKED", "stage": "inputs", "checks": [],
              "go_default": False, "release": "BLOCKED"}
    captures = {}
    try:
        host, = sys.argv[1:]
        check_guest(host)
        sys.path[:0] = ["/repo/scripts", "/repo"]
        from playwright.sync_api import sync_playwright

        with TemporaryDirectory(dir="/tmp") as temp, sync_playwright() as pw:
            report["stage"] = "chromium"
            environment = {**os.environ, "HOME": temp}
            browser = pw.chromium.launch(executable_path="/usr/bin/chromium", env=environment,
                                         args=["--no-proxy-server"])
            try:
                require(re.fullmatch(r"[0-9]+(?:\.[0-9]+){3}", browser.version))
                report["browser"] = browser.version
                report["stage"] = "fixture"
                exercise(report, Path(temp), host, browser, captures)
            finally:
                browser.close()
        report.update(stage="finished", status="PASS")
    except Exception as exc:
        logging.error("Isolated launcher check stopped at %s", report["stage"])
        report["error_type"] = type(exc).__name__ if re.fullmatch(r"[A-Za-z]{1,50}", type(exc).__name__) else "Error"
        import traceback
        report["lines"] = [f.lineno for f in traceback.extract_tb(exc.__traceback__) if f.filename == __file__]
    print(json.dumps({"observations": report, "private_captures": captures}, sort_keys=True))
    return int(report["status"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
