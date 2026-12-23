"""Check the bench-only proxy and workload receipts without adding runtime dependencies."""
import importlib
from pathlib import Path


def test_proxy_keeps_the_pinned_engine_on_loopback_and_disables_early_data(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    module = importlib.import_module("benchmark_http3_proxy")
    config = module.caddy_config('192.0.2.2', 18443, 18700, tmp_path)
    server = config['apps']['http']['servers']['benchmark']
    assert server['listen'] == ['192.0.2.2:18443']
    assert server['protocols'] == ['h1', 'h2', 'h3']
    assert server['allow_0rtt'] is False
    assert config['admin']['disabled']
    edge_tls = config['apps']['tls']
    assert edge_tls['session_tickets']['disabled']
    reverse = server['routes'][0]['handle'][0]
    assert reverse['upstreams'] == [{'dial': '127.0.0.1:18700'}]
    assert reverse['transport']['versions'] == ['1.1']
