"""Keep standalone HTTP access records free of request-specific identifiers."""
from __future__ import annotations

import copy
import logging

_METHODS = frozenset({'GET', 'HEAD', 'POST', 'PUT', 'DELETE', 'PATCH', 'OPTIONS'})
_FIXED = frozenset({'/', '/api/engine', '/api/mcp'})
_FAMILIES = ('/api/app-engine/', '/api/assistant/', '/api/app-state/', '/api/players/', '/apps/')


def route_family(path: str) -> str:
    clean = path.partition('?')[0]
    if clean in _FIXED:
        return clean
    for family in _FAMILIES:
        if clean.startswith(family):
            return family + '*'
    return '/other'


class AccessFilter(logging.Filter):
    """Produce only the five fields expected by Uvicorn's AccessFormatter."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not isinstance(record.args, tuple) or len(record.args) != 5:
            return False
        _, method, path, protocol, status = record.args
        if (not isinstance(method, str) or not isinstance(path, str) or protocol not in ('1.0', '1.1', '2', '3')
                or type(status) is not int or not 100 <= status <= 599):
            return False
        record.msg = '%s - "%s %s HTTP/%s" %d'
        record.args = ('-', method if method in _METHODS else 'OTHER', route_family(path), protocol, status)
        record.exc_info = record.exc_text = record.stack_info = None
        return True


def access_log_config() -> dict:
    from uvicorn.config import LOGGING_CONFIG

    config = copy.deepcopy(LOGGING_CONFIG)
    config.setdefault('filters', {})['safe_access'] = {'()': AccessFilter}
    config['loggers']['uvicorn.access'].setdefault('filters', []).append('safe_access')
    return config
