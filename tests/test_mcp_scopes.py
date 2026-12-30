"""Scope data stays least-privilege across restarts, errors and rollback."""
import json
from pathlib import Path

import pytest

from app_engine.scoped_keys import ScopedKeys


def test_discovery_only_is_never_written_as_execution(tmp_path):
    records = ScopedKeys(tmp_path)
    grants = ['app__notes__search', 'apps_write_state']
    created = records.create('catalog', ['notes'], [], discover_tools=grants)
    grants.append('apps_open')
    created['tools'].append('apps_read_state')
    assert records.match(created['key'])['tools'] == []
    saved = json.loads(records.path.read_text())[created['id']]
    assert saved['tools'] == []  # read by the older executable
    assert saved['discover_tools'] == ['app__notes__search', 'apps_write_state']
    loaded = ScopedKeys(tmp_path)
    assert loaded.match(created['key']) == saved
    assert loaded.list() == [dict(id=created['id'], name='catalog', apps=['notes'],
                                 tools=[], discover_tools=saved['discover_tools'])]
    assert loaded.revoke(created['id'])
    assert ScopedKeys(tmp_path).match(created['key']) is None


def test_legacy_record_and_explicit_hidden_invocation_remain_distinct(tmp_path):
    records = ScopedKeys(tmp_path)
    original = records.create('original', ['notes'], ['apps_read_state'])
    hidden = records.create('known', ['notes'], ['apps_read_state'], discover_tools=[])
    assert 'discover_tools' not in original
    reloaded = ScopedKeys(tmp_path)
    assert 'discover_tools' not in reloaded.match(original['key'])
    assert reloaded.match(hidden['key'])['discover_tools'] == []
    assert reloaded.match(hidden['key'])['tools'] == ['apps_read_state']


@pytest.mark.parametrize('value', [None, 'apps_open', [None], ['not_a_tool'],
                                   ['apps_open', 'apps_open'], ['app__other__X'],
                                   ['app__notes__T%d' % i for i in range(65)]])
def test_invalid_scope_refused_on_issue_and_restart(tmp_path, value):
    records = ScopedKeys(tmp_path)
    with pytest.raises(ValueError):
        records.create('bad', ['notes'], ['apps_list'], discover_tools=value)
    valid = records.create('ok', ['notes'], ['apps_list'])
    saved = json.loads(records.path.read_text())
    saved[valid['id']]['discover_tools'] = value
    records.path.write_text(json.dumps(saved))
    assert ScopedKeys(tmp_path).match(valid['key']) is None


@pytest.mark.parametrize('kwargs', [{}, {'discover_tools': []}])
def test_empty_authority_is_invalid(tmp_path, kwargs):
    with pytest.raises(ValueError):
        ScopedKeys(tmp_path).create('empty', ['notes'], [], **kwargs)


def test_storage_failure_cannot_change_live_grants(tmp_path, monkeypatch):
    records = ScopedKeys(tmp_path)
    created = records.create('stable', ['notes'], ['apps_open'])
    old = records.list()

    def fail(*args):
        raise OSError('fixture write refused')
    monkeypatch.setattr(Path, 'replace', fail)
    with pytest.raises(OSError):
        records.create('new', ['notes'], ['apps_list'])
    assert records.list() == old
    with pytest.raises(OSError):
        records.revoke(created['id'])
    assert records.list() == old == ScopedKeys(tmp_path).list()


def test_size_limit_precedes_publication(tmp_path):
    records = ScopedKeys(tmp_path)
    tools = ['app__notes__' + 'q' * 40 + str(i) for i in range(64)]
    with pytest.raises(ValueError, match='size'):
        for i in range(30):
            records.create(str(i), ['notes'], tools)
    assert 0 < len(records.list()) < 30
    assert records.path.stat().st_size <= 65536
    assert sorted(records.list(), key=lambda r: r['id']) == ScopedKeys(tmp_path).list()
