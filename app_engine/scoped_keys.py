"""Owner-issued, app and tool restricted MCP credentials."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import tempfile
from pathlib import Path

_APP = re.compile(r'^[a-z0-9][a-z0-9-]{0,62}$')
_TOOL = re.compile(r'^(?:apps_(?:list|open|read_state|write_state)|app__[a-z0-9-]+__[A-Za-z][A-Za-z0-9_]{0,47})$')


class ScopedKeys:
    def __init__(self, state_dir: Path):
        self.path = Path(state_dir) / '.assistant' / 'scoped-keys.json'
        self.records: dict[str, dict] = {}
        try:
            if self.path.is_symlink():
                return
            raw = self.path.read_bytes()
            if len(raw) > 65536:
                return
            data = json.loads(raw)
            if isinstance(data, dict):
                self.records = {k: v for k, v in data.items() if
                    isinstance(k, str) and isinstance(v, dict) and
                    isinstance(v.get('hash'), str) and len(v['hash']) == 64 and
                    isinstance(v.get('apps'), list) and isinstance(v.get('tools'), list)}
        except (OSError, ValueError, TypeError):
            pass

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix='.scoped-', dir=self.path.parent)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump(self.records, stream, sort_keys=True)
            Path(temporary).replace(self.path)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def create(self, name: str, apps: list[str], tools: list[str]) -> dict:
        if not isinstance(name, str) or not 1 <= len(name) <= 100 or any(ord(c) < 32 for c in name):
            raise ValueError('Invalid key name')
        if (not isinstance(apps, list) or not 1 <= len(apps) <= 32 or
            not all(isinstance(a, str) and _APP.fullmatch(a) for a in apps) or len(set(apps)) != len(apps)):
            raise ValueError('Specify one to 32 distinct app IDs')
        if (not isinstance(tools, list) or not 1 <= len(tools) <= 64 or
            not all(isinstance(t, str) and _TOOL.fullmatch(t) for t in tools) or len(set(tools)) != len(tools)):
            raise ValueError('Specify one to 64 distinct tool names')
        if any(t.startswith('app__') and t.split('__')[1] not in apps for t in tools):
            raise ValueError('Declared app tools must belong to an allowed app')
        if len(self.records) >= 64:
            raise ValueError('Scoped key limit reached')
        key_id = secrets.token_hex(8)
        key = 'ae_scoped_' + secrets.token_urlsafe(32)
        self.records[key_id] = {'name': name, 'hash': hashlib.sha256(key.encode()).hexdigest(),
                                'apps': apps, 'tools': tools}
        self._save()
        return {'id': key_id, 'key': key, 'name': name, 'apps': apps, 'tools': tools}

    def list(self) -> list[dict]:
        return [{'id': key_id, 'name': record['name'], 'apps': record['apps'], 'tools': record['tools']}
                for key_id, record in self.records.items()]

    def revoke(self, key_id: str) -> bool:
        if key_id not in self.records:
            return False
        del self.records[key_id]
        self._save()
        return True

    def match(self, bearer: str) -> dict | None:
        digest = hashlib.sha256(bearer.encode()).hexdigest()
        for record in self.records.values():
            if secrets.compare_digest(digest, record['hash']):
                return record
        return None
