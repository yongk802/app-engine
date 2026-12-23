"""Benchmark preflight and exact process-counter regressions."""
import argparse
import importlib

import pytest


@pytest.fixture
def scripts(monkeypatch):
    monkeypatch.syspath_prepend('scripts')
    return importlib.import_module('benchmark_asgi_waypoint'), importlib.import_module('benchmark_transport_capacity')


def test_control_receipt_declares_two_direct_arms(scripts):
    waypoint, _ = scripts
    args = argparse.Namespace(requests=250, blocks=4, managed_repetitions=1, control_only=True)
    manifest = waypoint.manifest(args)
    assert manifest['comparison'] == 'direct-repeatability'
    assert manifest['flag_values'] == {'direct': '0', 'repeat': '0'}
    assert [tuple(block['arms']) for block in manifest['schedule'][:2]] == [('direct', 'repeat'), ('repeat', 'direct')]


def test_linux_process_cpu_ticks_count_user_and_system_time(scripts):
    _, capacity = scripts
    fields = ['S', *map(str, range(4, 31))]
    fields[11] = '125'
    fields[12] = '75'
    fields[21] = '9'
    row = '42 (file reader (test)) ' + ' '.join(fields)
    assert capacity.linux_process_resources(row, ticks_per_second=100, page_size=4096) == (36, 2.0)
