"""Reconstruct a passing, strictly allowlisted Q-O01 receipt from explicit inputs."""
from __future__ import annotations

import json

import verify_transport_switch as switch


def between(value, maximum):
    if type(value) is not int or not 0 < value <= maximum:
        raise ValueError("invalid switch counter")
    return value


def response(protocol, advertisement):
    return {"status": 200, "http": protocol, "tls_verified": True, "advertisement": advertisement}


def expected(report, inputs):
    times = report["timeline_ns"]
    intervals = switch.check_times(times)
    modes = {}
    for name, closed in zip(switch.MODES, (2, 1, 2, 2, 3, 3), strict=True):
        observed = report["modes"][name]
        cell = modes[name] = {"status": "PASS", "checkpoint": "complete", "tcp_closed": closed,
                                  "groups_released": True, "managed_ledger_empty": True,
                                  "release_ns": between(observed["release_ns"], 10 * switch.SECOND)}
        if name == "occupied":
            cell["bind_failed_closed"] = True
            continue
        cell["active_exchanges"] = 0
        if name in ("default", "advertised", "rollback"):
            cell.update(approved_after_preview=True, browser_origin_verified=True, single_host_headers=True,
                        capability_checked=True, legacy_static=True, managed_child_released=True,
                        managed_echo=True, origin_denied=True, scoped_grant=True)
        if name in ("tcp_only", "hidden_h3", "advertised"):
            ad = "h3" if name == "advertised" else "none"
            cell.update(h1=response("1.1", ad), h2=response("2", ad), h3=response("3", ad))
        if name == "default":
            cell.update(advertisement="none", http="1.1", save_written=True, udp_available=True)
        elif name == "tcp_only":
            cell.update(h3={"exit": 28, "status": 0}, udp_attempts=between(observed["udp_attempts"], 65535))
        elif name == "advertised":
            cell.update(cached=response("3", "h3"), save_verified=True, advertisement_seconds=60, events=24,
                        events_at_probe=between(observed["events_at_probe"], 23), bytes_verified=197462,
                        release_ns=intervals["native_release_ns"], drain_ns=times["stopped"] - times["trigger"])
        elif name == "rollback":
            cell.update(after_clear=response("2", "clear"), after_clear_udp_attempts=0,
                        cached=response("2", "clear"), fresh=response("1.1", "clear"), fresh_udp_attempts=0,
                        grant_revoked=True, prior_udp_attempts=between(observed["prior_udp_attempts"], 65535),
                        same_authority=True, save_verified=True)
            if cell["release_ns"] > intervals["restored_release_ns"]:
                raise ValueError("inconsistent retirement")
    return dict(schema="app-engine.switch.v1", test_id="Q-O01", scope="staged-loopback-legacy",
                go_default=False, release="BLOCKED", status="PASS", stage="complete", inputs=inputs,
                modes=modes, timeline_ns=times, **intervals)


def require_match(report, inputs):
    try:
        passing = expected(report, inputs)
        if json.dumps(passing, sort_keys=True) != json.dumps(report, sort_keys=True):
            raise ValueError
    except (KeyError, TypeError, ValueError, switch.CheckFailed, RecursionError) as exc:
        raise ValueError("inconsistent switch evidence") from exc
