"""Check the derived schedule, event and upload measurements against all pinned arms."""
import hashlib
import json
from pathlib import Path
from statistics import median

import pytest


@pytest.fixture
def profile(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import http3_delivery_profile
    return http3_delivery_profile


def test_mixed_and_read_delivery_summary(profile):
    raw = (profile.RESULTS / "delivery-profile.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "aa2648d684916ab91ba7d0e93a40553d903af1c3d9f77fa1a108a432ebddcc37"
    data = profile.summary()
    assert data == json.loads(raw) and data["release"] == "BLOCKED" and data["go_default"] is False
    mixed = data["mixed"]["arms"]
    assert len(mixed) == 6
    assert [round(r["median_first_event_ms"], 3) for r in mixed] == [
        64.712, 62.385, 66.242, 66.676, 62.988, 64.983,
    ]
    assert [round(r["median_upload_ms"], 3) for r in mixed] == [
        1158.114, 1015.569, 1793.108, 960.440, 1001.321, 1247.603,
    ]

    rows = data["reads"]["arms"]
    assert len(rows) == 24 and len({r["seed"] for r in rows}) == 12
    for name, expected in (
        ("schedule_to_enqueue_ms", (7, -0.064, -0.303, 0.186)),
        ("enqueue_to_issue_ms", (22, 1.843, -0.137, 99.929)),
        ("issue_to_app_ms", (24, 13.810, 7.067, 37.095)),
        ("app_to_complete_ms", (10, -0.398, -1.805, 5.737)),
        ("total_ms", (24, 17.146, 6.484, 136.165)),
    ):
        differences = [r["upload_session"][name] - r["other_sessions"][name] for r in rows]
        assert (sum(x > 0 for x in differences), round(median(differences), 3),
                round(min(differences), 3), round(max(differences), 3)) == expected
    for variant, first, before, total in (("fresh", 66.936, 13.810, 18.317), ("reuse", 66.925, 13.905, 14.848)):
        selected = [r for r in rows if r["path"] == variant]
        assert len(selected) == 12
        assert round(median(r["median_first_event_ms"] for r in selected), 3) == first
        for key, expected in (("issue_to_app_ms", before), ("total_ms", total)):
            assert round(median(r["upload_session"][key] - r["other_sessions"][key] for r in selected), 3) == expected


def test_phase_sums_preserve_the_full_scheduled_interval(profile):
    row = {"ingress_ms_from_issue": {"app": 4.0}, "complete_ms": 8.0, "issued_ms": 3.0,
           "scheduler_delay_ms": 1.0, "queue_ms": 2.0, "latency_ms": 8.0}
    assert profile.phases([row]) == {"schedule_to_enqueue_ms": 1, "enqueue_to_issue_ms": 2,
                                     "issue_to_app_ms": 4, "app_to_complete_ms": 1, "total_ms": 8}
    for changes in ({"ingress_ms_from_issue": {"app": 6.0}}, {"queue_ms": -1}, {"latency_ms": 7},
                    {"scheduler_delay_ms": float("nan")}, {"queue_ms": float("inf")}):
        with pytest.raises(ValueError):
            profile.phases([row, {**row, **changes}])
