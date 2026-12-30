"""Only a complete live run of the exact pinned checks can generate a provider receipt."""
import json
from pathlib import Path

import pytest


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import verify_http3_provider_policy

    return verify_http3_provider_policy


@pytest.fixture
def results(provider):
    rows = []
    for package, checks in provider.CHECKS.items():
        rows.append({"Action": "pass", "Package": package})
        for name, subtests in checks.items():
            for suffix in ["", *(f"/fixture-{n}" for n in range(subtests))]:
                rows.append({"Action": "pass", "Package": package, "Test": name + suffix})
    gate = {"active": 0, "peak": 1, "refused": 0}
    counters = {"connections": gate, "exchanges": gate, "response_buffers_allocated": 1,
                "response_buffers_idle": 1, "arbitrary": "not-for-export"}
    for name, line in ((provider.SCOPE, "scope: tickets=0 requests=8 denials=3 effects=1"),
                       (provider.IDLE, "idle: remote=h3_no_error elapsed_ms=30001 reconnect=200")):
        for output in (line, "app-engine edge resources " + json.dumps(counters)):
            rows.append({"Action": "output", "Package": provider.APP, "Test": name, "Output": output + "\n"})
    return rows


def test_all_selected_checks_and_timed_cleanup_are_required(provider, results):
    receipt = provider.summarize(results)
    assert receipt["idle"]["elapsed_ms"] == 30001 and receipt["scope"]["effects"] == 1
    assert "not-for-export" not in json.dumps(receipt)
    for index in range(len(results)):
        with pytest.raises(ValueError):
            provider.summarize(results[:index] + results[index + 1:])


@pytest.mark.parametrize("row", [{"Action": "fail"}, {"Action": "skip"}, {"Action": "build-fail"}])
def test_nonpassing_or_duplicate_record_invalidates_replay(provider, results, row):
    for extra in (row, results[0], results[-1]):
        with pytest.raises(ValueError):
            provider.summarize(results + [extra])


@pytest.mark.parametrize("old,new", [
    ("tickets=0", "tickets=1"), ("effects=1", "effects=2"), ("h3_no_error", "local_timeout"),
    ("elapsed_ms=30001", "elapsed_ms=1000"), ('"active": 0', '"active": 1'),
    ('"response_buffers_idle": 1', '"response_buffers_idle": 0'),
])
def test_bad_policy_or_cleanup_evidence_cannot_pass(provider, results, old, new):
    for row in results:
        if "Output" in row:
            row["Output"] = row["Output"].replace(old, new)
    with pytest.raises(ValueError):
        provider.summarize(results)


def test_early_data_requires_real_provider_run_and_offer(provider, monkeypatch):
    module = {"Dir": "/synthetic"}
    name = "Test0RTTRejectedWhenDisabled"
    rows = [{"Action": "output", "Test": name, "Output": "Sent 4 0-RTT packets."},
            {"Test": name, "Action": "pass"}, {"Action": "pass"}]
    monkeypatch.setattr(provider, "go", lambda *args: "\n".join(map(json.dumps, rows)))
    assert provider.early_data(module, 1)["sent_packets"] == 4
    rows[0]["Output"] = "Sent 0 0-RTT packets."
    with pytest.raises(ValueError):
        provider.early_data(module, 1)
    rows[0]["Output"] = "Sent 4 0-RTT packets."
    rows[1]["Action"] = "skip"
    with pytest.raises(ValueError):
        provider.early_data(module, 1)
