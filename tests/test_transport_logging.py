import copy
import logging

import pytest
from uvicorn.config import LOGGING_CONFIG
from uvicorn.logging import AccessFormatter

from app_engine.transport_logging import AccessFilter, access_log_config


@pytest.mark.parametrize('url,category', [
    ('/api/mcp?access_token=PRIVATE', '/api/mcp'), ('/api/mcp/PRIVATE', '/other'),
    ('/api/assistant/scoped-keys/PRIVATE', '/api/assistant/*'),
    ('/api/app-engine/sessions/PRIVATE/proxy/secret', '/api/app-engine/*'),
    ('/join/PRIVATE', '/other'), ('/api/engine?q=PRIVATE', '/api/engine'),
])
def test_access_log_only_has_finite_route_families(url, category):
    values = ('PRIVATE:48000', 'DELETE', url, '1.1', 204)
    record = logging.LogRecord('uvicorn.access', 20, 'file', 2, 'PRIVATE', values, None)
    assert AccessFilter().filter(record)
    assert record.args == ('-', 'DELETE', category, '1.1', 204)
    rendered = AccessFormatter(fmt='%(client_addr)s %(request_line)s %(status_code)s',
                               use_colors=False).format(record)
    assert 'PRIVATE' not in rendered and 'DELETE' in rendered and '204' in rendered


def test_default_uvicorn_configuration_unchanged():
    original = copy.deepcopy(LOGGING_CONFIG)
    configured = access_log_config()
    assert LOGGING_CONFIG == original
    assert 'safe_access' in configured['loggers']['uvicorn.access']['filters']
    assert configured['filters']['safe_access']['()'] is AccessFilter


def test_unknown_log_shapes_are_dropped():
    event = logging.LogRecord('uvicorn.access', 20, 'file', 2, 'PRIVATE', ('bad',), None)
    assert not AccessFilter().filter(event)
