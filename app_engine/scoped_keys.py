"""Owner-issued, app and tool restricted MCP credentials."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import tempfile
from pathlib import Path

_APP = re.compile(r'[a-z0-9][a-z0-9-]{0,62}')
_TOOL = re.compile(r'(?:apps_(?:list|open|read_state|write_state)|app__[a-z0-9-]+__[A-Za-z][A-Za-z0-9_]{0,47})')
_MAX_STORE = 65536
_INHERIT = object()


def _grant(name, apps, tools, discover_tools=_INHERIT):
    if not isinstance(name, str) or not 1 <= len(name) <= 100 or any(ord(c) < 32 for c in name):
        raise ValueError('Invalid key name')
    if (not isinstance(apps, list) or not 1 <= len(apps) <= 32 or
            not all(isinstance(a, str) and _APP.fullmatch(a) for a in apps) or len(set(apps)) != len(apps)):
        raise ValueError('Specify one to 32 distinct app IDs')
    grant = {'name': name, 'apps': apps.copy()}
    for field, values in (('tools', tools), ('discover_tools', discover_tools)):
        if field == 'discover_tools' and values is _INHERIT:
            continue  # Old explicit execution grants also permit discovery.
        if (not isinstance(values, list) or len(values) > 64 or
                not all(isinstance(t, str) and _TOOL.fullmatch(t) for t in values) or
                len(set(values)) != len(values)):
            raise ValueError(f'Specify up to 64 distinct tool names for {field}')
        if any(t.startswith('app__') and t.split('__')[1] not in apps for t in values):
            raise ValueError('Declared app tools must belong to an allowed app')
        grant[field] = values.copy()
    if not tools and not grant.get('discover_tools'):
        raise ValueError('Specify at least one tool to discover or execute')
    return grant


def _stored(key_id, value):
    if not re.fullmatch(r'[0-9a-f]{16}', key_id) or not isinstance(value, dict):
        return None
    verifier = value.get('hash')
    if not isinstance(verifier, str) or not re.fullmatch(r'[0-9a-f]{64}', verifier):
        return None
    if set(value) - {'name', 'hash', 'apps', 'tools', 'discover_tools'}:
        return None
    try:
        grant = _grant(value.get('name'), value.get('apps'), value.get('tools'),
                       value.get('discover_tools', _INHERIT))
    except ValueError:
        return None
    return {**grant, 'hash': verifier}


def _public(record):
    public = {'name': record['name'], 'apps': record['apps'].copy(), 'tools': record['tools'].copy()}
    if 'discover_tools' in record:
        public['discover_tools'] = record['discover_tools'].copy()
    return public


class ScopedKeys:
    def __init__(self, state_dir: Path):
        self.path = Path(state_dir) / '.assistant' / 'scoped-keys.json'
        self.records: dict[str, dict] = {}
        try:
            if self.path.is_symlink():
                return
            with self.path.open('rb') as stream:
                raw = stream.read(_MAX_STORE + 1)
            if len(raw) > _MAX_STORE:
                return
            data = json.loads(raw)
            if isinstance(data, dict) and len(data) <= 64:
                for key_id, value in data.items():
                    record = _stored(key_id, value)
                    if record is not None:
                        self.records[key_id] = record
        except (OSError, ValueError, TypeError, RecursionError):
            pass

    def _save(self, records):
        raw = json.dumps(records, sort_keys=True, separators=(',', ':')).encode()
        if len(raw) > _MAX_STORE:
            raise ValueError('Scoped key store size limit reached')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix='.scoped-', dir=self.path.parent)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
            Path(temporary).replace(self.path)
            self.records = records
        finally:
            Path(temporary).unlink(missing_ok=True)

    def create(self, name: str, apps: list[str], tools: list[str], *, discover_tools=_INHERIT) -> dict:
        grant = _grant(name, apps, tools, discover_tools)
        if len(self.records) >= 64:
            raise ValueError('Scoped key limit reached')
        key_id = secrets.token_hex(8)
        key = 'ae_scoped_' + secrets.token_urlsafe(32)
        record = {**grant, 'hash': hashlib.sha256(key.encode()).hexdigest()}
        self._save({**self.records, key_id: record})
        return {'id': key_id, 'key': key, **_public(record)}

    def list(self) -> list[dict]:
        return [{'id': key_id, **_public(record)}
                for key_id, record in self.records.items()]

    def revoke(self, key_id: str) -> bool:
        if key_id not in self.records:
            return False
        self._save({k: v for k, v in self.records.items() if k != key_id})
        return True

    def match(self, bearer: str) -> dict | None:
        digest = hashlib.sha256(bearer.encode()).hexdigest()
        for record in self.records.values():
            if secrets.compare_digest(digest, record['hash']):
                return record
        return None
