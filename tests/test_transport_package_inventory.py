"""Check version-level review logic without a network or executable files."""
from pathlib import Path

import pytest


@pytest.fixture
def inventory(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import verify_transport_package_inventory
    return verify_transport_package_inventory


def entry(fixed):
    return {"id": "GO-2000-0001", "modified": "2000-01-02T00:00:00Z", **({"fixed": fixed} if fixed else {})}


@pytest.mark.parametrize("version,fix,pending", [
    ("1.27.5", "1.27.5", False),
    ("1.27.5", "1.27.6-rc.2", True),
    ("v0.60.0", "0.58.1-0.20261009181718-2f1f834330b2", False),
    ("v0.6.0", "0.60.0", True),
    ("v0.6.0", None, True),
])
def test_release_pin_and_later_or_missing_fix(inventory, version, fix, pending):
    row = inventory.screen(version, [entry(fix)])
    assert row["review"] == (["GO-2000-0001"] if pending else [])
    assert row["entries"] == 1 and row["version"] == version


def test_no_entries_is_recorded_and_bad_inputs_are_rejected(inventory):
    assert inventory.screen("v0.6.0", [])["entries"] == 0
    for version, fixes in [("v1.27.5-rc.1", []), ("1.2.3", [entry("1.2")]),
                           ("1.2.3", [{**entry(None), "id": "invalid"}])]:
        with pytest.raises(ValueError):
            inventory.screen(version, fixes)


def test_multiple_fix_rows_for_one_go_advisory_are_preserved(inventory):
    rows = [entry("1.26.12"), entry("1.27.5"), entry("1.27.5")]
    for ordered in (rows, rows[::-1]):
        result = inventory.screen("1.27.4", ordered)
        assert (result["entries"], result["advisories"]) == (3, 1)
        assert result["review"] == ["GO-2000-0001"]
        assert inventory.screen("1.27.5", ordered)["review"] == []
        assert inventory.screen("1.27.5", ordered + [entry(None)])["review"] == ["GO-2000-0001"]


def test_python_audit_must_cover_exactly_the_installed_dependencies(inventory):
    installed = {"app-engine": {"version": "0.3.6"}, "anyio": {"version": "4.16.0"}}
    good = {"name": "anyio", "version": "4.16.0", "vulns": []}
    def review(rows):
        return inventory.python_audit(installed, {"dependencies": rows, "fixes": []})
    assert review([good]) == {"dependencies": 1, "review": []}
    for rows in ([], [good, good], [{**good, "version": "0.1.0"}], [{**good, "skip_reason": "offline"}]):
        with pytest.raises(ValueError):
            review(rows)
    changed = {**good, "vulns": [{"id": "PYSEC-2000-100"}]}
    assert review([changed])["review"] == ["PYSEC-2000-100"]


def test_linked_modules_must_be_complete_pinned_and_distinct(inventory):
    lock = inventory.linux.modules()
    lines = [f"dep {key} {' '.join(lock[key])}" for key in inventory.LINKED]
    assert set(inventory.dependencies(lines)) == inventory.LINKED
    for rows in (lines[1:], lines + lines[:1], lines + ["=> changed"],
                 lines[:-1] + [lines[-1] + "changed"], lines + ["dep unknown v1.1.1 h1:x"]):
        with pytest.raises(ValueError):
            inventory.dependencies(rows)
